"""Durable operator accounts, sessions, and successfully completed trajectories."""
from contextlib import contextmanager
import gzip
import hashlib
import io
import json
from pathlib import Path
import secrets
import sqlite3
import time
import zipfile


GUEST_SESSION_SECONDS = 365 * 24 * 60 * 60


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class Store:
    def __init__(self, path):
        self.pool = None
        if str(path).startswith(('postgresql://','postgres://')):
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            self.pool = ConnectionPool(str(path), min_size=1, max_size=5, timeout=10,
                                       kwargs={'row_factory': dict_row, 'options':'-c search_path=brickshift_web'})
            with self.pool.connection() as db:
                db.execute('CREATE SCHEMA IF NOT EXISTS brickshift_web')
                db.execute("""CREATE TABLE IF NOT EXISTS operators (
                    id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, salt BYTEA NOT NULL, digest BYTEA NOT NULL)""")
                db.execute('CREATE UNIQUE INDEX IF NOT EXISTS operators_lower_name ON operators(LOWER(name))')
                db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, operator BIGINT NOT NULL REFERENCES operators(id), expires BIGINT NOT NULL)""")
                db.execute("""CREATE TABLE IF NOT EXISTS episodes (
                    id TEXT PRIMARY KEY, operator BIGINT NOT NULL REFERENCES operators(id), created BIGINT NOT NULL,
                    frames INTEGER NOT NULL, payload BYTEA NOT NULL, ordinal BIGSERIAL NOT NULL)""")
                db.execute('CREATE INDEX IF NOT EXISTS episodes_operator ON episodes(operator)')
            return
        self.path = Path(path)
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
        with self.db() as db:
            self.query(db, 'INSERT INTO episodes(id,operator,created,frames,payload) VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                       (episode,user,int(time.time()),len(record['steps']),blob))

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

    def export(self, user=None, destination=None):
        """Export verified episodes only. The optional user filter is set by the server."""
        output = io.BytesIO() if destination is None else destination
        query = 'SELECT id, payload FROM episodes'
        args = ()
        if user is not None:
            query += ' WHERE operator=?'
            args = (user,)
        with self.db() as db, zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for row in self.query(db, query+' ORDER BY created,id',args):
                archive.writestr(row['id']+'.json',gzip.decompress(row['payload']))
        return output.getvalue() if destination is None else None
