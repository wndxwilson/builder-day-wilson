"""Exercise the browser recording API, retry semantics and private downloads."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

from sim.asgi import create_app
from sim.store import Problem, configured_database



class HostedGame(unittest.TestCase):
    @unittest.skipUnless(os.getenv('BRICKSHIFT_TEST_DATABASE'), 'Requires a disposable PostgreSQL test database')
    @patch('sim.storage.upload_recording')
    def test_round_trip(self, upload):
        from test_workcell import controls, packet
        database = os.environ['BRICKSHIFT_TEST_DATABASE']
        nonce = 'a'*28 + '1e19'
        with TestClient(create_app(database,secure_cookie=False)) as c:
            self.assertEqual(c.get('/healthz').json(), {'status':'ready'})
            self.assertEqual(c.get('/vendor/mujoco.wasm').content[:4], b'\0asm')
            for path in ('/','/api/model','/api/physics','/api/tutorial','/simulation.mjs','/physics-worker.mjs'):
                self.assertEqual(c.get(path).status_code, 200)
            self.assertIn('touch-pad', c.get('/').text)
            self.assertEqual(c.post('/api/run', json={'nonce':nonce},
                                    headers={'Origin':'https://elsewhere.invalid'}).status_code,403)
            run = c.post('/api/run',json={'nonce':nonce}).json()
            self.assertFalse(run['saved'])
            self.assertEqual(run, c.post('/api/run',json={'nonce':nonce}).json())
            path = '/api/finish/'+nonce
            source = b''.join(map(packet,controls()))
            headers = {'Content-Type':'application/octet-stream'}
            def finish():
                return c.post(path,content=source,headers=headers)
            store = c.app.state.store
            self.assertEqual(c.post(path,content=b'bad',headers=headers).status_code,400)
            self.assertEqual(c.post(path,content=packet({}),headers=headers).status_code,422)
            insert = store.insert_episode
            def lost_ack(*args):
                insert(*args)
                raise Problem(503,'Lost acknowledgement')
            def fail(episode, user, frames, payload, media):
                with patch.object(media.parquet, 'read', side_effect=Problem(503,'Storage unavailable')):
                    insert(episode, user, frames, payload, media)
            with patch.object(store, 'insert_episode', side_effect=fail):
                self.assertEqual(finish().status_code,503)
            self.assertEqual(c.get('/api/dashboard').json()['mine']['demos'],0)
            with patch.object(store, 'insert_episode', side_effect=lost_ack):
                self.assertEqual(finish().status_code,503)
            self.assertEqual(finish().json(), {'run':run['run'], 'saved':True})
            self.assertTrue(c.post('/api/run',json={'nonce':nonce}).json()['saved'])
            self.assertEqual(c.get('/api/dashboard').json()['mine']['demos'],1)
            with zipfile.ZipFile(io.BytesIO(c.get('/api/dataset').content)) as z:
                self.assertEqual(set(z.namelist()), {run['run']+ext for ext in ('.json','.mp4','.parquet')})
            episode = '/api/episode/' + run['run']
            self.assertTrue(c.get(episode).json()['success'])
            self.assertEqual(c.get(episode+'/parquet').status_code,200)
            self.assertEqual(c.get(episode+'/mp4').status_code,200)
            c.cookies.clear()
            self.assertEqual(finish().status_code,401)
            other = c.post('/api/run',json={'nonce':nonce}).json()
            self.assertNotEqual(other['run'], run['run'])
            for suffix in ('','/mp4','/parquet'):
                self.assertEqual(c.get(episode+suffix).status_code,404)

    def test_render_requires_a_postgres_uri(self):
        with tempfile.TemporaryDirectory() as tmp, patch('sim.store.ROOT', Path(tmp)), patch.dict(os.environ, {'RENDER': 'true'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'SUPABASE_DB_URL'):
                configured_database()
            os.environ['SUPABASE_DB_URL'] = 'https://demo.supabase.co'
            with self.assertRaisesRegex(ValueError, 'PostgreSQL'):
                configured_database()
            os.environ['SUPABASE_DB_URL'] = 'postgresql://user@pool.example/test'
            self.assertEqual(configured_database(), os.environ['SUPABASE_DB_URL'])

    def test_local_env_loads_the_pooler_uri_and_respects_process_overrides(self):
        with tempfile.TemporaryDirectory() as tmp, patch('sim.store.ROOT', Path(tmp)), patch.dict(os.environ, {}, clear=True):
            uri = 'postgresql://postgres.test:local%23test@db.invalid:5432/postgres'
            (Path(tmp) / '.env').write_text('SUPABASE_DB_URL=' + uri)
            self.assertEqual(configured_database(), uri)
            os.environ['SUPABASE_DB_URL'] = 'postgresql://override.invalid/test'
            self.assertEqual(configured_database(), os.environ['SUPABASE_DB_URL'])
