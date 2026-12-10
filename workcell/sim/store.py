"""Durable operator accounts, sessions, and successfully completed trajectories."""
from contextlib import closing, contextmanager
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import zipfile


GUEST_SESSION_SECONDS = 365 * 24 * 60 * 60
POSTGRES_SCHEMES = ('postgresql://', 'postgres://')
SCHEMA = Path(__file__).resolve().parents[1] / 'supabase/migrations/20261210120000_brickshift_pipeline.sql'


def configured_database():
    return os.getenv('SUPABASE_DB_URL') or os.getenv('DATABASE_URL')


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class Store:
    def __init__(self, path, *, initialize=True):
        self.pool = None
        if str(path).startswith(POSTGRES_SCHEMES):
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            def configure(connection):
                connection.execute('SET search_path TO brickshift_web')
                connection.commit()

            self.pool = ConnectionPool(str(path), min_size=1, max_size=5, timeout=10,
                                       kwargs={'row_factory': dict_row}, configure=configure)
            if initialize:
                try:
                    with self.pool.connection() as db:
                        db.execute(SCHEMA.read_text(encoding='utf-8'))
                except Exception:
                    self.pool.close()
                    raise
            return
        self.path = Path(path)
        if not initialize:
            if not self.path.is_file():
                raise FileNotFoundError(self.path)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS operators (
                    id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, salt BLOB, digest BLOB);
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, operator INTEGER NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS episodes (
                    id TEXT PRIMARY KEY, operator INTEGER NOT NULL, created INTEGER NOT NULL,
                    frames INTEGER NOT NULL, payload BLOB NOT NULL);
                CREATE INDEX IF NOT EXISTS episodes_operator ON episodes(operator);
            """)

    @contextmanager
    def db(self):
        if self.pool is not None:
            with self.pool.connection() as connection:
                yield connection
            return
        connection = sqlite3.connect(self.path, timeout=8)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def query(self, db, sql, params=()):
        if self.pool is not None:
            sql = sql.replace('?', '%s')
        return db.execute(sql, params)

    def close(self):
        if self.pool is not None:
            self.pool.close()

    def create_guest(self):
        """Assign a public handle and a separate, private browser session."""
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db() as db:
            while True:
                name = 'Guest-' + secrets.token_hex(4).upper()
                row = self.query(db, """INSERT INTO operators(name,salt,digest) VALUES(?,?,?)
                                        ON CONFLICT DO NOTHING RETURNING id""",
                                 (name, b'', b'')).fetchone()
                if row:
                    break
            self.query(db, 'DELETE FROM sessions WHERE expires <= ?', (now,))
            self.query(db, 'INSERT INTO sessions VALUES(?,?,?)',
                       (self.key(token), row['id'], now + GUEST_SESSION_SECONDS))
        return {'id': row['id'], 'name': name}, token

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def operator(self, token):
        with self.db() as db:
            row = self.query(db, """SELECT o.id, o.name FROM sessions s JOIN operators o ON s.operator=o.id
                                WHERE s.token=? AND s.expires>?""", (self.key(token), int(time.time()))).fetchone()
            return dict(row) if row else None

    def save(self, episode, user, record):
        blob = gzip.compress(json.dumps(record, separators=(',', ':'),allow_nan=False).encode(), compresslevel=3)
        if self.pool is None:
            self.insert_episode(episode, user, len(record['steps']), blob)
            return
        from psycopg import OperationalError
        try:
            self.insert_episode(episode, user, len(record['steps']), blob)
        except OperationalError as exc:
            raise Problem(503, 'Recording storage is temporarily unavailable. Resume to retry saving.') from exc

    def insert_episode(self, episode, user, frames, blob):
        with self.db() as db:
            self.query(db, 'INSERT INTO episodes(id,operator,created,frames,payload) VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                       (episode,user,int(time.time()),frames,blob))

    def standings(self, user=None):
        with self.db() as db:
            rows = self.query(db, """WITH counts AS (
                SELECT o.name handle, o.id, COUNT(e.id) demos, COALESCE(SUM(e.frames),0) frames
                FROM operators o LEFT JOIN episodes e ON e.operator=o.id GROUP BY o.id)
                SELECT *, RANK() OVER(ORDER BY demos DESC) rank FROM counts
                ORDER BY demos DESC, LOWER(handle)""").fetchall()
            board = [dict(row) for row in rows if row['demos'] > 0]
            me = next((dict(row) for row in rows if row['id']==user), None)
            order = 'ordinal' if self.pool is not None else 'rowid'
            latest = self.query(db, f'SELECT id FROM episodes WHERE operator=? ORDER BY created DESC,{order} DESC LIMIT 1',(user,)).fetchone()
            return dict(leaders=board[:50], mine=me, total=sum(r['demos'] for r in board),
                        latest=latest['id'] if latest else None)

    def download(self, user, episode):
        with self.db() as db:
            row = self.query(db, 'SELECT payload FROM episodes WHERE operator=? AND id=?', (user, episode)).fetchone()
            if not row:
                raise Problem(404,'Recording unavailable.')
            return gzip.decompress(row['payload'])

    def recordings(self, user=None):
        """Yield verified recordings in a stable order, without loading all payloads at once."""
        query = 'SELECT id, payload FROM episodes'
        args = ()
        if user is not None:
            query += ' WHERE operator=?'
            args = (user,)
        query += ' ORDER BY created,id'
        with self.db() as db:
            if self.pool is not None:
                with db.cursor(name='brickshift_recordings') as cursor:
                    cursor.itersize = 16
                    cursor.execute(query.replace('?', '%s'), args)
                    yield from cursor
            else:
                yield from self.query(db, query, args)

    def export(self, user=None, destination=None):
        """Export verified episodes only. The optional user filter is set by the server."""
        output = io.BytesIO() if destination is None else destination
        with closing(self.recordings(user)) as rows, zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for row in rows:
                archive.writestr(row['id']+'.json',gzip.decompress(row['payload']))
        return output.getvalue() if destination is None else None
