"""Exercise the production application with the browser's REST and WebSocket contracts."""
import io
import json
import os
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

try:
    from fastapi.testclient import TestClient
    from sim.asgi import create_app
except ModuleNotFoundError as exc:
    if exc.name not in ('fastapi','starlette','httpx'):
        raise
    TestClient = None


@unittest.skipIf(TestClient is None, 'Install requirements-web.txt to test the hosted website')
class HostedGame(unittest.TestCase):
    def test_hosted_accounts_survive_reopening_the_sqlite_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / 'state' / 'game.sqlite'
            credentials = {'handle': 'PlayerOne', 'password': 'local-test-player'}
            with patch.dict(os.environ, {'BRICKSHIFT_DB_PATH': str(database)}, clear=True):
                with TestClient(create_app(secure_cookie=False)) as first:
                    guest = first.post('/api/run', json={}).json()['user']
                    signup = first.post('/api/signup', json=credentials)
                    self.assertEqual(signup.status_code, 200)
                    self.assertEqual(signup.json()['id'], guest['id'])
                    self.assertEqual(first.post('/api/logout', json={}).status_code, 200)
                self.assertTrue(database.is_file())
                with TestClient(create_app(secure_cookie=False)) as reopened:
                    login = reopened.post('/api/login', json=credentials)
                    self.assertEqual(login.status_code, 200)
                    self.assertEqual(reopened.get('/api/dashboard').json()['user'], signup.json())

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / 'website.sqlite'
            with TestClient(create_app(database,secure_cookie=False)) as c:
                self.assertEqual(c.get('/healthz').json(),{'status':'ready'})
                page = c.get('/').text
                for asset in ('app.js','view.js','three.module.min.js','demo.mp4','cover.jpg'):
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
                            socket.send_json(dict(run=run['run'],seq=seq,**command))
                            value=socket.receive_json()
                            seq=value['seq']
                        return value
                    tick(9,forward=1);tick(12,lift=-1);tick(6)
                    self.assertTrue(tick(1,claw='close')['state']['held'])
                    tick(17,lift=1);tick(6);tick(5,forward=-1);tick(15,turn=1);tick(7)
                    tick(8,lift=-1);tick(7);tick(1,claw='open')
                    store = c.app.state.station.store
                    with patch.object(store, 'insert_episode', side_effect=sqlite3.OperationalError('Storage unavailable')):
                        for _ in range(40):
                            socket.send_json(dict(run=run['run'], seq=seq, lift=1))
                            reply = socket.receive_json()
                            if reply.get('status') == 503:
                                break
                            seq = reply['seq']
                        else:
                            self.fail('Expected the completed placement to attempt a save')
                    self.assertEqual(c.get('/api/dashboard').json()['total'], before)
                    self.assertTrue(tick(1,lift=1)['saved'])
                reply=c.post('/api/step',json=dict(run=run['run'],seq=seq-1)).json()
                self.assertEqual(reply['seq'],seq)
                dashboard=c.get('/api/dashboard').json()
                self.assertEqual(dashboard['mine']['demos'],1)
                self.assertEqual(dashboard['total'],before+1)
                with zipfile.ZipFile(io.BytesIO(c.get('/api/dataset').content)) as archive:
                    record=json.loads(archive.read(run['run']+'.json'))
                    self.assertEqual(len(record['steps']),seq)
                self.assertTrue(c.get('/api/episode/'+run['run']).json()['success'])
                session=c.cookies.get('bsid')
                c.cookies.clear()
                self.assertEqual(c.get('/api/episode/'+run['run']).status_code,401)
                other=c.post('/api/run',json={}).json()
                self.assertNotEqual(other['user']['name'],run['user']['name'])
                self.assertEqual(c.get('/api/episode/'+run['run']).status_code,404)
                c.cookies.clear()
                c.cookies.set('bsid',session)
                self.assertEqual(c.get('/api/dashboard').json()['mine']['demos'],1)
