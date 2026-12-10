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
DEFAULT_DATABASE = Path(__file__).resolve().parents[1] / 'data' / 'brickshift.sqlite'


def configured_database():
    return Path(os.getenv('BRICKSHIFT_DB_PATH') or DEFAULT_DATABASE)


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class Store:
    def __init__(self, path, *, initialize=True):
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
        with closing(sqlite3.connect(self.path, timeout=8)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                yield connection

    def create_guest(self):
        """Assign a public handle and a separate, private browser session."""
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db() as db:
            while True:
                name = 'Guest-' + secrets.token_hex(4).upper()
                row = db.execute("""INSERT INTO operators(name,salt,digest) VALUES(?,?,?)
                                        ON CONFLICT DO NOTHING RETURNING id""",
                                 (name, b'', b'')).fetchone()
                if row:
                    break
            db.execute('DELETE FROM sessions WHERE expires <= ?', (now,))
            db.execute('INSERT INTO sessions VALUES(?,?,?)',
                       (self.key(token), row['id'], now + GUEST_SESSION_SECONDS))
        return {'id': row['id'], 'name': name}, token

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def operator(self, token):
        with self.db() as db:
            row = db.execute("""SELECT o.id, o.name FROM sessions s JOIN operators o ON s.operator=o.id
                                WHERE s.token=? AND s.expires>?""", (self.key(token), int(time.time()))).fetchone()
            return dict(row) if row else None

    def save(self, episode, user, record):
        blob = gzip.compress(json.dumps(record, separators=(',', ':'),allow_nan=False).encode(), compresslevel=3)
        try:
            self.insert_episode(episode, user, len(record['steps']), blob)
        except sqlite3.OperationalError as exc:
            raise Problem(503, 'Recording storage is temporarily unavailable. Resume to retry saving.') from exc

    def insert_episode(self, episode, user, frames, blob):
        with self.db() as db:
            db.execute('INSERT INTO episodes(id,operator,created,frames,payload) VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                       (episode,user,int(time.time()),frames,blob))

    def standings(self, user=None):
        with self.db() as db:
            rows = db.execute("""WITH counts AS (
                SELECT o.name handle, o.id, COUNT(e.id) demos, COALESCE(SUM(e.frames),0) frames
                FROM operators o LEFT JOIN episodes e ON e.operator=o.id GROUP BY o.id)
                SELECT *, RANK() OVER(ORDER BY demos DESC) rank FROM counts
                ORDER BY demos DESC, LOWER(handle)""").fetchall()
            board = [dict(row) for row in rows if row['demos'] > 0]
            me = next((dict(row) for row in rows if row['id']==user), None)
            latest = db.execute('SELECT id FROM episodes WHERE operator=? ORDER BY created DESC,rowid DESC LIMIT 1',(user,)).fetchone()
            return dict(leaders=board[:50], mine=me, total=sum(r['demos'] for r in board),
                        latest=latest['id'] if latest else None)

    def download(self, user, episode):
        with self.db() as db:
            row = db.execute('SELECT payload FROM episodes WHERE operator=? AND id=?', (user, episode)).fetchone()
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
            yield from db.execute(query, args)

    def export(self, user=None, destination=None):
        """Export verified episodes only. The optional user filter is set by the server."""
        output = io.BytesIO() if destination is None else destination
        with closing(self.recordings(user)) as rows, zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for row in rows:
                archive.writestr(row['id']+'.json',gzip.decompress(row['payload']))
        return output.getvalue() if destination is None else None
