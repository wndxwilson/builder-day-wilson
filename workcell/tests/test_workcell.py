import io
import json
import os
import unittest
from unittest.mock import patch
import zipfile

import numpy as np

from fastapi.testclient import TestClient

from sim.asgi import create_app
from sim.server import IDLE_SECONDS
from camera_fixture import CAMERA


@unittest.skipUnless(os.getenv('BRICKSHIFT_TEST_DATABASE'), 'Requires a disposable PostgreSQL test database')
class WebJourney(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(create_app(os.environ['BRICKSHIFT_TEST_DATABASE'], secure_cookie=False)))
        self.station = self.client.app.state.station

    def req(self, path, data=None, cookie='', expected=200):
        self.client.cookies.clear()
        headers = {'Cookie': cookie} if cookie else {}
        if path == '/api/step' and data is not None:
            data = {'camera': CAMERA, **data}
        response = (self.client.get(path, headers=headers) if data is None else
                    self.client.post(path, json=data, headers=headers))
        self.assertEqual(response.status_code, expected, response.content[:250])
        result = response.json() if response.headers['content-type'].startswith('application/json') else response.content
        return result, response.headers.get('set-cookie', '').split(';')[0]

    def test_complete_competition_journey(self):
        self.assertIsNone(self.req('/api/dashboard')[0]['user'])
        self.req('/api/step',{},expected=401)
        model,_=self.req('/api/model')
        self.assertEqual(len(model['model']['meshes']),13)
        self.assertEqual(sum(g['name'].startswith('stud_') for g in model['model']['geoms']),6)
        for endpoint in ('/','/app.js','/view.js','/style.css','/three.module.min.js'):
            self.assertTrue(self.req(endpoint)[0])
        with patch('sim.server.secrets.randbelow',side_effect=[30, 25]):
            run,cookie=self.req('/api/run',{})
        self.assertTrue(cookie.startswith('bsid='))
        self.assertRegex(run['user']['name'],r'^Guest-[A-F0-9]{8}$')
        rid=run['run']; seq=0
        resumed,replacement=self.req('/api/run',{},cookie)
        self.assertEqual(resumed['run'],rid)
        self.assertEqual(replacement,'')
        other,second=self.req('/api/run',{})
        self.assertNotEqual(other['user'],run['user'])
        self.assertNotEqual(rid,other['run'])
        self.req('/api/step',{'run':rid,'seq':0},second,409)
        self.req('/api/step',{'run':rid,'seq':0,'dy':'oops'},cookie,400)
        def go(count, **command):
            nonlocal seq
            for _ in range(count):
                out,_=self.req('/api/step',dict(run=rid,seq=seq,**command),cookie)
                seq=out['seq']
            return out
        miss=go(1,claw='close')
        self.assertFalse(miss['state']['held'])
        go(1,claw='open')
        go(9,forward=1);go(12,lift=-1);go(6)
        self.assertTrue(go(1,claw='close')['state']['held'])
        go(17,lift=1);go(6);go(5,forward=-1);go(15,turn=1);go(7)
        go(8,lift=-1);go(7)
        self.assertFalse(go(1,claw='open')['saved'])
        # Move the now-open gripper clear while gravity seats the brick.
        result=go(40,lift=1)
        self.assertTrue(result['saved'])
        again,_=self.req('/api/step',{'run':rid,'seq':seq-1},cookie)
        self.assertEqual(again['seq'],seq)
        dash,_=self.req('/api/dashboard',cookie=cookie)
        self.assertEqual(dash['mine']['demos'],1)
        self.assertIn(run['user']['name'], [row['handle'] for row in dash['leaders']])
        self.assertEqual(dash['mine']['rank'],1)
        episode,_=self.req('/api/episode/'+rid,cookie=cookie)
        self.assertEqual(len(episode['steps']),seq)
        self.assertEqual(len(episode['steps'][0]['action']),6)
        self.assertEqual(len(episode['steps'][0]['observation']['joints']),6)
        self.assertEqual(episode['steps'][-1]['t'],seq/25)
        self.assertEqual(episode['hz'],25)
        self.req('/api/episode/'+rid,cookie=second,expected=404)
        archive,_=self.req('/api/dataset',cookie=cookie)
        with zipfile.ZipFile(io.BytesIO(archive)) as f:
            self.assertEqual(json.loads(f.read(rid+'.json')),episode)
        self.assertIsNone(self.req('/api/dashboard')[0]['user'])
        self.assertEqual(self.req('/api/dashboard',cookie=second)[0]['mine']['demos'],0)
        self.assertEqual(self.station.store.operator(cookie[5:]),run['user'])
        new,_=self.req('/api/run',{'restart':True},cookie)
        self.assertNotEqual(new['run'],rid)
        self.assertEqual(new['seq'],0)
        self.assertEqual(self.req('/api/dashboard',cookie=cookie)[0]['mine']['demos'],1)

    def test_wrist_motion_and_retry(self):
        run,cookie=self.req('/api/run',{})
        model=self.station.runs[self.station.store.operator(cookie[5:])['id']].world
        home=model.target.copy()
        self.req('/api/step',dict(run=run['run'],seq=0,dx=100),cookie)
        np.testing.assert_array_equal(model.target,home)
        cmd=dict(run=run['run'],seq=1,dy=-40)
        self.req('/api/step',cmd,cookie)
        tilted=model.target.copy()
        self.assertLess(tilted[3],home[3])
        np.testing.assert_array_equal(tilted[[0,1,2,4]],home[[0,1,2,4]])
        out,_=self.req('/api/step',cmd,cookie)
        self.assertEqual(out['seq'],2)
        np.testing.assert_array_equal(model.target,tilted)

    def test_stale_restart_preserves_the_newer_recording(self):
        original, cookie = self.req('/api/run', {})
        restart = {'restart': True, 'run': original['run']}
        current, _ = self.req('/api/run', restart, cookie)
        self.assertNotEqual(current['run'], original['run'])
        progress, _ = self.req('/api/step', {'run': current['run'], 'seq': 0, 'lift': 1}, cookie)
        late, _ = self.req('/api/run', restart, cookie)
        self.assertEqual((late['run'], late['seq']), (current['run'], 1))
        self.assertEqual(late['state'], progress['state'])
        self.req('/api/step', {'run': original['run'], 'seq': 0}, cookie, expected=409)

    def test_invalid_inputs_do_not_advance_the_recording(self):
        run, cookie = self.req('/api/run', {})
        frame = {'run': run['run'], 'seq': 0}
        for invalid in ({'camera': 'invalid image'}, {'seq': -1}, {'seq': False}, {'seq': 0.0}, {'dy': 10**400}):
            with self.subTest(invalid=invalid):
                self.req('/api/step', {**frame, **invalid}, cookie, expected=400)
        result, _ = self.req('/api/step', frame, cookie)
        self.assertEqual(result['seq'], 1)

    def test_idle_expiry_applies_even_when_no_other_player_joins(self):
        run, cookie = self.req('/api/run', {})
        self.station.runs[run['user']['id']].last_seen -= IDLE_SECONDS
        self.req('/api/step', {'run': run['run'], 'seq': 0}, cookie, expected=409)
        replacement, _ = self.req('/api/run', {}, cookie)
        self.assertNotEqual(replacement['run'], run['run'])
        self.assertEqual(replacement['user'], run['user'])

    def test_last_frame_marks_run_ended_until_explicit_restart(self):
        run, cookie = self.req('/api/run', {})
        with patch('sim.server.MAX_RUN_FRAMES', 1):
            ended, _ = self.req('/api/step', {'run': run['run'], 'seq': 0}, cookie)
            self.assertTrue(ended['expired'])
            resumed, _ = self.req('/api/run', {}, cookie)
            self.assertEqual(resumed, {**ended, 'user': run['user'], 'control_websocket': True})
            fresh, _ = self.req('/api/run', {'run': run['run'], 'restart': True}, cookie)
            self.assertFalse(fresh['expired'])
            self.assertEqual(fresh['seq'], 0)

    def test_expired_world_releases_capacity(self):
        self.station.capacity = 1
        original, cookie = self.req('/api/run', {})
        self.req('/api/run', {}, expected=503)
        with patch('sim.server.MAX_RUN_FRAMES', 1):
            self.req('/api/step', {'run': original['run'], 'seq': 0}, cookie)
        replacement, _ = self.req('/api/run', {})
        self.assertNotEqual(original['run'], replacement['run'])
