"""Supabase PostgreSQL stores anonymous participants and verified run transactions."""
from contextlib import contextmanager
import gzip
import hashlib
import io
from itertools import groupby
import os
from pathlib import Path
import secrets
import shutil
import time
import zipfile

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / 'supabase/migrations'
GUEST_SESSION_SECONDS = 365 * 24 * 60 * 60
CHUNK_BYTES = 256 * 1024
FORMATS = {'mp4': 'video/mp4', 'parquet': 'application/vnd.apache.parquet'}


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def configured_database():
    env = {**dotenv_values(ROOT / '.env', interpolate=False), **os.environ}
    uri = env.get('SUPABASE_DB_URL') or env.get('DATABASE_URL') or ''
    if not uri.startswith(('postgresql://', 'postgres://')):
        raise ValueError('Set SUPABASE_DB_URL to your PostgreSQL pooler URI in .env or the server environment.')
    return uri


class Store:
    def __init__(self, uri, *, initialize=True):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

        self.storage_errors = (psycopg.OperationalError, PoolTimeout, TooManyRequests)
        try:
            options = conninfo_to_dict(uri)
            options.setdefault('sslmode', 'require')
            options.update(row_factory=dict_row, prepare_threshold=None, connect_timeout=5)
            if initialize:
                # Check credentials before pool workers start retrying a bad password.
                with psycopg.connect(**options) as db:
                    for migration in sorted(MIGRATIONS.glob('*_brickshift_*.sql')):
                        db.execute(migration.read_text())
            self.pool = ConnectionPool(kwargs=options, min_size=0, max_size=3, max_waiting=12,
                                       timeout=5, reconnect_timeout=5, open=True)
        except psycopg.Error:
            raise RuntimeError('PostgreSQL setup failed. Check the pooler URI, password, TLS and schema permissions.') from None

    @contextmanager
    def db(self):
        try:
            with self.pool.connection() as db:
                db.execute('SET LOCAL search_path TO brickshift_web, pg_catalog')
                yield db
        except self.storage_errors as exc:
            raise Problem(503, 'Recording storage is temporarily unavailable. Resume to retry.') from exc

    def close(self):
        self.pool.close()

    def create_guest(self):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db() as db:
            while True:
                name = 'Guest-' + secrets.token_hex(4).upper()
                row = db.execute('''INSERT INTO operators(name,salt,digest) VALUES(%s,%s,%s)
                                    ON CONFLICT DO NOTHING RETURNING id''', (name, b'', b'')).fetchone()
                if row:
                    break
            db.execute('DELETE FROM sessions WHERE expires <= %s', (now,))
            db.execute('INSERT INTO sessions(token,operator,expires) VALUES(%s,%s,%s)',
                       (self.key(token), row['id'], now + GUEST_SESSION_SECONDS))
        return {'id': row['id'], 'name': name}, token

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def operator(self, token):
        with self.db() as db:
            row = db.execute('''SELECT o.id, o.name FROM sessions s JOIN operators o ON s.operator=o.id
                                WHERE s.token=%s AND s.expires>%s''', (self.key(token), int(time.time()))).fetchone()
            return row

    def has_episode(self, user, episode):
        with self.db() as db:
            return db.execute('SELECT 1 FROM episodes WHERE operator=%s AND id=%s',
                              (user, episode)).fetchone() is not None

    def log_transaction(self, episode, user, event, artifact=None):
        with self.db() as db:
            db.execute('INSERT INTO transaction_log(episode,operator,event,artifact) VALUES(%s,%s,%s,%s)',
                       (episode, user, event, artifact))

    @contextmanager
    def episode_guard(self, episode):
        with self.db() as db:
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (episode,))
            yield

    def stale_recordings(self):
        with self.db() as db:
            return db.execute('''SELECT episode, operator FROM (
                    SELECT DISTINCT ON (episode) episode, operator, event, created
                    FROM transaction_log ORDER BY episode, id DESC
                ) latest WHERE event <> 'cleanup_completed'
                  AND created < now() - interval '1 hour'
                  AND NOT EXISTS (SELECT 1 FROM episodes WHERE id=latest.episode)
                ORDER BY created LIMIT 10''').fetchall()

    def needs_cleanup(self, episode):
        with self.db() as db:
            return db.execute('''SELECT 1 FROM transaction_log t
                WHERE t.id=(SELECT max(id) FROM transaction_log WHERE episode=%s)
                  AND t.event <> 'cleanup_completed' AND t.created < now() - interval '1 hour'
                  AND NOT EXISTS (SELECT 1 FROM episodes WHERE id=t.episode)''', (episode,)).fetchone() is not None

    def insert_episode(self, episode, user, frames, blob, media):
        with self.db() as db:
            row = db.execute('''INSERT INTO episodes(id,operator,created,frames,payload) VALUES(%s,%s,%s,%s,%s)
                                ON CONFLICT(id) DO NOTHING RETURNING id''',
                             (episode, user, int(time.time()), frames, blob)).fetchone()
            if row is None:
                return
            db.execute("INSERT INTO transaction_log(episode,operator,event) VALUES(%s,%s,'recording_saved')",
                       (episode, user))
            for kind, stream in [('mp4', media.video), ('parquet', media.parquet)]:
                stream.seek(0)
                for index, chunk in enumerate(iter(lambda: stream.read(CHUNK_BYTES), b'')):
                    db.execute('''INSERT INTO episode_files(episode,format,part,payload)
                                  VALUES(%s,%s,%s,%s)''', (episode, kind, index, chunk))

    def standings(self, user=None):
        with self.db() as db:
            rows = db.execute('''WITH counts AS (
                    SELECT o.name handle,o.id,COUNT(e.id) demos,COALESCE(SUM(e.frames),0) frames
                    FROM operators o LEFT JOIN episodes e ON e.operator=o.id GROUP BY o.id
                ), ranked AS (
                    SELECT *,RANK() OVER(ORDER BY demos DESC) rank,
                           ROW_NUMBER() OVER(ORDER BY demos DESC,LOWER(handle)) position,
                           SUM(demos) OVER() total FROM counts
                ) SELECT * FROM ranked WHERE (demos>0 AND position<=50) OR id=%s ORDER BY position''',
                              (user,)).fetchall()
            latest = db.execute('''SELECT e.id, EXISTS (SELECT 1 FROM episode_files f WHERE f.episode=e.id) AS media
                                   FROM episodes e WHERE e.operator=%s ORDER BY created DESC,ordinal DESC LIMIT 1''', (user,)).fetchone() if user else None
            leaders, mine, total = [], None, 0
            for row in rows:
                position, total = row.pop('position'), int(row.pop('total'))
                if row['demos'] and position <= 50:
                    leaders.append(row)
                if row['id'] == user:
                    mine = row
            return dict(leaders=leaders, mine=mine, total=total, latest=latest['id'] if latest else None, latest_media=bool(latest and latest['media']))

    def download(self, user, episode):
        with self.db() as db:
            row = db.execute('SELECT payload FROM episodes WHERE operator=%s AND id=%s', (user, episode)).fetchone()
            if not row:
                raise Problem(404, 'Recording unavailable.')
            return row['payload']

    def copy_artifact(self, user, episode, kind, destination):
        with self.db() as db, db.cursor(name='artifact_parts') as rows:
            rows.itersize = 1
            rows.execute('''SELECT f.payload FROM episode_files f JOIN episodes e ON e.id=f.episode
                            WHERE e.operator=%s AND e.id=%s AND f.format=%s ORDER BY f.part''', (user, episode, kind))
            for row in rows:
                destination.write(row['payload'])
        if destination.tell() == 0:
            raise Problem(404, 'Recording artifact unavailable.')

    @contextmanager
    def _episode_rows(self, db, user):
        query = 'SELECT id, payload FROM episodes'
        args = ()
        if user is not None:
            query += ' WHERE operator=%s'
            args = (user,)
        with db.cursor(name='export_episodes') as rows:
            rows.itersize = 1
            rows.execute(query + ' ORDER BY created,id', args)
            yield rows

    def recordings(self, user=None):
        with self.db() as db, self._episode_rows(db, user) as rows:
            yield from rows

    def export(self, destination, user=None):
        with self.db() as db, self._episode_rows(db, user) as rows, zipfile.ZipFile(destination, 'w') as archive:
            for row in rows:
                episode = row['id']
                entry = zipfile.ZipInfo(episode + '.json')
                entry.compress_type = zipfile.ZIP_DEFLATED
                with gzip.GzipFile(fileobj=io.BytesIO(row['payload'])) as src, archive.open(entry, 'w') as dst:
                    shutil.copyfileobj(src, dst, length=64 * 1024)
                with db.cursor(name='export_parts') as parts:
                    parts.itersize = 1
                    parts.execute('SELECT format,payload FROM episode_files WHERE episode=%s ORDER BY format,part',
                                  (episode,))
                    for kind, chunks in groupby(parts, key=lambda part: part['format']):
                        with archive.open(f'{episode}.{kind}', 'w') as dst:
                            for chunk in chunks:
                                dst.write(chunk['payload'])
