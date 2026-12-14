"""Exercise the browser recording API, retry semantics and private downloads."""
import io
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import MagicMock, Mock, patch
import zipfile

from fastapi.testclient import TestClient

from sim.asgi import create_app
from sim.store import Problem, configured_database



class HostedGame(unittest.TestCase):
    def test_rate_limit_and_storage_health(self):
        store = MagicMock()
        with patch('sim.asgi.Store', return_value=store), patch('sim.asgi.check_storage') as storage:
            with TestClient(create_app('unused', secure_cookie=False)) as client:
                self.assertEqual(client.get('/healthz').status_code, 200)
                storage.side_effect = Problem(503, 'Storage unavailable')
                self.assertEqual(client.get('/healthz').status_code, 503)
                for _ in range(20):
                    self.assertEqual(client.post('/api/run', json={'nonce':'0'*32},
                                                 headers={'Origin':'https://elsewhere.invalid'}).status_code, 403)
                self.assertEqual(client.post('/api/run', json={'nonce':'0'*32}).status_code, 429)

    def test_busy_save_rejected_before_reading_body(self):
        store = MagicMock()
        store.operator.return_value = {'id': 1, 'name': 'guest'}
        store.has_episode.return_value = False
        with patch('sim.asgi.Store', return_value=store):
            with TestClient(create_app('unused', secure_cookie=False)) as client:
                client.cookies.set('bsid', 'token')
                client.portal.call(client.app.state.finishing.acquire)
                with patch('sim.asgi.TemporaryFile') as temporary:
                    response = client.post('/api/finish/' + '0'*32, content=b'x',
                                           headers={'Content-Type':'application/octet-stream'})
                    self.assertEqual(response.status_code, 503)
                    temporary.assert_not_called()
                client.portal.call(client.app.state.finishing.release)

    def test_save_rechecks_after_upload(self):
        store = MagicMock()
        store.operator.return_value = {'id': 1, 'name': 'guest'}
        store.has_episode.side_effect = [False, True]
        with patch('sim.asgi.Store', return_value=store), patch('sim.asgi.verify_and_save') as verify:
            with TestClient(create_app('unused', secure_cookie=False)) as client:
                client.cookies.set('bsid', 'token')
                response = client.post('/api/finish/' + '0'*32, content=b'x',
                                       headers={'Content-Type':'application/octet-stream'})
                self.assertTrue(response.json()['saved'])
                verify.assert_not_called()

    def test_upload_capacity_rejected_before_reading_body(self):
        store = MagicMock()
        store.operator.return_value = {'id': 1, 'name': 'guest'}
        store.has_episode.return_value = False
        with patch('sim.asgi.Store', return_value=store):
            with TestClient(create_app('unused', secure_cookie=False)) as client:
                client.cookies.set('bsid', 'token')
                client.app.state.uploading = 2
                with patch('sim.asgi.TemporaryFile') as temporary:
                    response = client.post('/api/finish/' + '0'*32, content=b'x',
                                           headers={'Content-Type':'application/octet-stream'})
                    self.assertEqual(response.status_code, 503)
                    temporary.assert_not_called()

    def test_public_dashboard_is_cached_and_limited(self):
        store = MagicMock()
        store.standings.return_value = {'leaders': [], 'mine': None, 'total': 0, 'latest': None, 'latest_media': False}
        with patch('sim.asgi.Store', return_value=store):
            with TestClient(create_app('unused', secure_cookie=False)) as client:
                for _ in range(120):
                    self.assertEqual(client.get('/api/dashboard').status_code, 200)
                self.assertEqual(client.get('/api/dashboard').status_code, 429)
                store.standings.assert_called_once_with()

    @unittest.skipUnless(os.getenv('BRICKSHIFT_TEST_DATABASE'), 'Requires a disposable PostgreSQL test database')
    def test_cleanup_checks_saved_and_stale_rows_in_postgres(self):
        from sim.storage import cleanup_recordings
        from sim.store import Store
        store = Store(os.environ['BRICKSHIFT_TEST_DATABASE'])
        user, _ = store.create_guest()
        stale, saved = uuid.uuid4().hex, uuid.uuid4().hex
        try:
            for episode in (stale, saved):
                store.log_transaction(episode, user['id'], 'recording_started')
            with store.db() as db:
                db.execute("UPDATE transaction_log SET created=now()-interval '2 hours' WHERE operator=%s", (user['id'],))
                db.execute('INSERT INTO episodes(id,operator,created,frames,payload) VALUES(%s,%s,0,1,%s)',
                           (saved, user['id'], b'payload'))
            self.assertTrue(store.needs_cleanup(stale))
            self.assertFalse(store.needs_cleanup(saved))
            with patch.object(store, 'stale_recordings', return_value=[{'episode': stale, 'operator': user['id']},
                                                                     {'episode': saved, 'operator': user['id']}]), \
                 patch('sim.storage.delete_recording') as delete:
                cleanup_recordings(store)
                delete.assert_called_once_with(stale)
            self.assertFalse(store.needs_cleanup(stale))
        finally:
            with store.db() as db:
                db.execute('DELETE FROM transaction_log WHERE operator=%s', (user['id'],))
                db.execute('DELETE FROM episodes WHERE operator=%s', (user['id'],))
                db.execute('DELETE FROM sessions WHERE operator=%s', (user['id'],))
                db.execute('DELETE FROM operators WHERE id=%s', (user['id'],))
            store.close()

    @unittest.skipUnless(all(os.getenv(key) for key in ('BRICKSHIFT_TEST_DATABASE', 'BRICKSHIFT_TEST_STORAGE_URL', 'BRICKSHIFT_TEST_STORAGE_KEY')),
                         'Requires disposable PostgreSQL and private Supabase Storage')
    def test_real_database_and_storage(self):
        from sim.storage import delete_recording, request
        from test_workcell import controls, packet
        env = {'SUPABASE_URL': os.environ['BRICKSHIFT_TEST_STORAGE_URL'],
               'SUPABASE_SECRET_KEY': os.environ['BRICKSHIFT_TEST_STORAGE_KEY']}
        nonce = uuid.uuid4().hex[:28] + '1e19'
        with patch.dict(os.environ, env):
            with TestClient(create_app(os.environ['BRICKSHIFT_TEST_DATABASE'], secure_cookie=False)) as client:
                run = client.post('/api/run', json={'nonce': nonce}).json()['run']
                store = client.app.state.store
                user = store.operator(client.cookies['bsid'])['id']
                try:
                    source = b''.join(map(packet, controls()))
                    def finish():
                        return client.post('/api/finish/' + nonce, content=source,
                                           headers={'Content-Type':'application/octet-stream'})
                    with patch.object(store, 'insert_episode', side_effect=Problem(503, 'test failure')):
                        self.assertEqual(finish().status_code, 503)
                    with self.assertRaises(Problem):
                        request('GET', 'object/authenticated/recordings/' + run + '.mp4')
                    response = finish()
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(client.get('/api/episode/' + run).json()['success'])
                    self.assertTrue(request('GET', 'object/authenticated/recordings/' + run + '.mp4'))
                    self.assertTrue(request('GET', 'object/authenticated/recordings/' + run + '.parquet'))
                finally:
                    try:
                        delete_recording(run)
                    finally:
                        with store.db() as db:
                            db.execute('DELETE FROM transaction_log WHERE operator=%s', (user,))
                            db.execute('DELETE FROM episodes WHERE operator=%s', (user,))
                            db.execute('DELETE FROM sessions WHERE operator=%s', (user,))
                            db.execute('DELETE FROM operators WHERE id=%s', (user,))

    @unittest.skipUnless(os.getenv('BRICKSHIFT_TEST_DATABASE'), 'Requires a disposable PostgreSQL test database')
    @patch('sim.asgi.check_storage')
    @patch('sim.storage.upload_recording')
    def test_round_trip(self, upload, storage):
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
