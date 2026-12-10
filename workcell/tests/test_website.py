"""Exercise the production application with the browser's REST and WebSocket contracts."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

from sim.asgi import create_app
from sim.store import Problem, configured_database
from camera_fixture import CAMERA

import av
import pyarrow.parquet as pq


class HostedGame(unittest.TestCase):
    @unittest.skipUnless(os.getenv('BRICKSHIFT_TEST_DATABASE'), 'Requires a disposable PostgreSQL test database')
    def test_round_trip(self):
        database = os.environ['BRICKSHIFT_TEST_DATABASE']
        with TestClient(create_app(database,secure_cookie=False)) as c:
            self.assertEqual(c.get('/healthz').json(),{'status':'ready'})
            page = c.get('/').text
            for asset in ('app.js','view.js','three.module.min.js','favicon.svg'):
                self.assertEqual(c.get('/'+asset).status_code,200)
            self.assertIn('touch-pad',page)
            self.assertNotIn('type="password"',page)
            before = c.get('/api/dashboard').json()['total']
            self.assertEqual(c.post('/api/run',json={},headers={'Origin':'https://other.invalid'}).status_code,403)
            with patch('sim.server.secrets.randbelow', side_effect=[30, 25]):
                run = c.post('/api/run',json={'restart':True}).json()
            self.assertIn('run',run)
            self.assertTrue(run['control_websocket'])
            seq=0
            with c.websocket_connect('/api/control',headers={'origin':'http://testserver'}) as socket:
                def tick(n, **command):
                    nonlocal seq
                    for _ in range(n):
                        socket.send_json(dict(run=run['run'],seq=seq,camera=CAMERA,**command))
                        value=socket.receive_json()
                        seq=value['seq']
                    return value
                tick(9,forward=1);tick(12,lift=-1);tick(6)
                self.assertTrue(tick(1,claw='close')['state']['held'])
                tick(17,lift=1);tick(6);tick(5,forward=-1);tick(15,turn=1);tick(7)
                tick(8,lift=-1);tick(7);tick(1,claw='open')
                store = c.app.state.station.store
                insert = store.insert_episode
                def lost_ack(*args):
                    insert(*args)
                    raise Problem(503, 'Connection lost after commit')

                def fail_after_video(episode_id, user, frames, blob, media):
                    with patch.object(media.parquet, 'read', side_effect=Problem(503, 'Storage unavailable')):
                        insert(episode_id, user, frames, blob, media)

                with patch.object(store, 'insert_episode', side_effect=fail_after_video):
                    for _ in range(40):
                        socket.send_json(dict(run=run['run'], seq=seq, camera=CAMERA, lift=1))
                        reply = socket.receive_json()
                        if reply.get('status') == 503:
                            break
                        seq = reply['seq']
                    else:
                        self.fail('Expected the completed placement to attempt a save')
                self.assertEqual(c.get('/api/dashboard').json()['total'], before)
                self.assertEqual(c.get('/api/episode/'+run['run']+'/mp4').status_code, 404)
                with patch.object(store, 'insert_episode', side_effect=lost_ack):
                    socket.send_json(dict(run=run['run'], seq=seq))
                    self.assertEqual(socket.receive_json()['status'], 503)
                self.assertTrue(tick(1,lift=1)['saved'])
                retained = c.app.state.station.runs[run['user']['id']]
                self.assertIsNone(retained.world)
                self.assertTrue(retained.payload.closed)
            reply=c.post('/api/step',json=dict(run=run['run'],seq=seq-1)).json()
            self.assertEqual(reply['seq'],seq)
            dashboard=c.get('/api/dashboard').json()
            self.assertEqual(dashboard['mine']['demos'],1)
            self.assertEqual(dashboard['total'],before+1)
            with zipfile.ZipFile(io.BytesIO(c.get('/api/dataset').content)) as archive:
                self.assertEqual(set(archive.namelist()), {run['run'] + ext for ext in ('.json', '.mp4', '.parquet')})
                record=json.loads(archive.read(run['run']+'.json'))
                self.assertEqual(len(record['steps']),seq)
            self.assertTrue(c.get('/api/episode/'+run['run']).json()['success'])
            episode_path = '/api/episode/' + run['run']
            table = pq.read_table(io.BytesIO(c.get(episode_path+'/parquet').content))
            self.assertEqual(table.num_rows, seq)
            self.assertEqual(table['frame_index'].to_pylist(), list(range(seq)))
            self.assertEqual(table['timestamp'][0].as_py(), 0)
            with av.open(io.BytesIO(c.get(episode_path+'/mp4').content)) as movie:
                self.assertEqual(len(list(movie.decode(video=0))), seq)
            session=c.cookies.get('bsid')
            c.cookies.clear()
            self.assertEqual(c.get('/api/episode/'+run['run']).status_code,401)
            other=c.post('/api/run',json={}).json()
            self.assertNotEqual(other['user']['name'],run['user']['name'])
            self.assertEqual(c.get('/api/episode/'+run['run']).status_code,404)
            for kind in ('mp4', 'parquet'):
                self.assertEqual(c.get(episode_path+'/'+kind).status_code, 404)
            c.cookies.clear()
            c.cookies.set('bsid',session)
            self.assertEqual(c.get('/api/dashboard').json()['mine']['demos'],1)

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
