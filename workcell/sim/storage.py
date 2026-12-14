"""Store run artifacts in a private Supabase Storage bucket."""
import gzip
import json
import logging
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from dotenv import dotenv_values
from sim.store import ROOT, Problem

BUCKET = 'recordings'


def request(method, path, data=None, content_type='application/json', timeout=120):
    env = {**dotenv_values(ROOT / '.env', interpolate=False), **os.environ}
    url = (env.get('SUPABASE_URL') or '').rstrip('/')
    key = env.get('SUPABASE_SECRET_KEY') or ''
    if urlsplit(url).scheme != 'https' or not urlsplit(url).netloc or not key:
        raise Problem(503, 'Storage is not configured. Your recording is kept for retry.')
    req = Request(url + '/storage/v1/' + path, data=data, method=method,
                  headers={'apikey': key, 'Authorization': 'Bearer ' + key,
                           'Content-Type': content_type, 'x-upsert': 'true'})
    try:
        with urlopen(req, timeout=timeout) as response:
            return response.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise Problem(503, 'Storage is temporarily unavailable. Retry saving.') from exc


def check_storage():
    try:
        bucket = json.loads(request('GET', 'bucket/' + BUCKET, timeout=5))
    except (ValueError, TypeError):
        raise Problem(503, 'Recording storage returned an invalid response.') from None
    if not isinstance(bucket, dict) or bucket.get('public') is not False:
        raise Problem(503, 'Recording storage must be private.')


def delete_recording(episode):
    names = [episode + '.' + kind for kind in ('json', 'mp4', 'parquet')]
    request('DELETE', 'object/' + BUCKET, json.dumps({'prefixes': names}).encode())


def cleanup_recordings(store):
    for row in store.stale_recordings():
        episode, user = row['episode'], row['operator']
        try:
            with store.episode_guard(episode):
                if store.needs_cleanup(episode):
                    delete_recording(episode)
                    store.log_transaction(episode, user, 'cleanup_completed')
        except Exception:
            logging.exception('Could not clean incomplete recording')


def upload_recording(episode, payload, media, log=None):
    check_storage()
    for name, data, kind in (
        ('json', gzip.decompress(payload), 'application/json'),
        ('mp4', media.video, 'video/mp4'),
        ('parquet', media.parquet, 'application/vnd.apache.parquet'),
    ):
        try:
            if hasattr(data, 'read'):
                data.seek(0)
                data = data.read()
            if log:
                log('upload_started', name)
            request('POST', 'object/' + BUCKET + '/' + quote(episode, safe='') + '.' + name, data, kind)
            if log:
                log('upload_completed', name)
        except Exception:
            try:
                delete_recording(episode)
            except Exception:
                logging.exception('Could not remove incomplete recording')
            if log:
                log('upload_failed', name)
            raise
