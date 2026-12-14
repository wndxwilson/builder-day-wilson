"""Store run artifacts in a private Supabase Storage bucket."""
import gzip
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from dotenv import dotenv_values
from sim.store import ROOT, Problem

BUCKET = 'recordings'


def upload_recording(episode, payload, media, log=None):
    env = {**dotenv_values(ROOT / '.env', interpolate=False), **os.environ}
    url = (env.get('SUPABASE_URL') or '').rstrip('/')
    key = env.get('SUPABASE_SECRET_KEY') or ''
    if urlsplit(url).scheme != 'https' or not urlsplit(url).netloc or not key:
        raise Problem(503, 'Storage is not configured. Your recording is kept for retry.')
    headers = {'apikey': key, 'Authorization': 'Bearer ' + key}

    def request(method, path, data=None, content_type='application/json'):
        req = Request(url + '/storage/v1/' + path, data=data, method=method,
                      headers={**headers, 'Content-Type': content_type, 'x-upsert': 'true'})
        try:
            with urlopen(req, timeout=120) as response:
                return response.read()
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise Problem(503, 'Storage is temporarily unavailable. Retry saving.') from exc

    bucket = json.loads(request('GET', 'bucket/' + BUCKET))
    if bucket.get('public') is not False:
        raise Problem(503, 'Recording storage must be private.')
    for name, data, kind in (
        ('json', gzip.decompress(payload), 'application/json'),
        ('mp4', media.video, 'video/mp4'),
        ('parquet', media.parquet, 'application/vnd.apache.parquet'),
    ):
        if hasattr(data, 'read'):
            data.seek(0)
            data = data.read()
        if log:
            log('upload_started', name)
        try:
            request('POST', 'object/' + BUCKET + '/' + quote(episode, safe='') + '.' + name, data, kind)
        except Exception:
            if log:
                log('upload_failed', name)
            raise
        if log:
            log('upload_completed', name)
