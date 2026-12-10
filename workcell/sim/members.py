"""Optional named accounts for the hosted game. A guest may claim their existing scores."""
import hashlib
import re
import secrets
import sqlite3
import time

from sim.store import Problem


def session(store, handle, password, register, current_token):
    if not isinstance(handle,str) or not re.fullmatch(r'[A-Za-z0-9_-]{3,24}',handle) or handle.lower().startswith('guest-'):
        raise Problem(400,'Choose a 3–24 character name using letters, numbers, hyphens or underscores.')
    if not isinstance(password,str) or not 1 <= len(password) <= 128 or (register and len(password)<8):
        raise Problem(400,'Use a password of 8–128 characters for a new account.')
    current = store.operator(current_token) if current_token else None
    with store.db() as db:
        query = lambda sql, args: store.query(db,sql,args)
        row = query('SELECT * FROM operators WHERE LOWER(name)=LOWER(?)',(handle,)).fetchone()
        salt = secrets.token_bytes(16) if register or not row or not row['salt'] else bytes(row['salt'])
        digest = hashlib.scrypt(password.encode(),salt=salt,n=32768,r=8,p=1,maxmem=67108864)
        if register:
            if row:
                raise Problem(409,'That name is already taken.')
            if current:
                try:
                    changed = query('UPDATE operators SET name=?,salt=?,digest=? WHERE id=? AND digest=? RETURNING id',
                                    (handle,salt,digest,current['id'],b'')).fetchone()
                except Exception as exc:
                    if isinstance(exc,sqlite3.IntegrityError) or getattr(exc,'sqlstate',None)=='23505':
                        raise Problem(409,'That name is already taken.') from exc
                    raise
                if not changed:
                    raise Problem(409,'You already have a named account.')
            else:
                changed = query('INSERT INTO operators(name,salt,digest) VALUES(?,?,?) ON CONFLICT DO NOTHING RETURNING id',
                                (handle,salt,digest)).fetchone()
                if not changed:
                    raise Problem(409,'That name is already taken.')
            uid = changed['id']
        elif row and row['digest'] and secrets.compare_digest(digest,bytes(row['digest'])):
            uid = row['id']
        else:
            raise Problem(401,'The player name and password do not match.')
        token = secrets.token_urlsafe(32)
        if current_token:
            query('DELETE FROM sessions WHERE token=?',(store.key(current_token),))
        query('INSERT INTO sessions VALUES(?,?,?)',(store.key(token),uid,int(time.time())+604800))
        return token
