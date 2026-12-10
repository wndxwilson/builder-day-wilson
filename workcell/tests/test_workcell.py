from email.message import Message
import gzip
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import numpy as np

from sim.server import Handler, IDLE_SECONDS, Station
from sim.store import Store


class WebJourney(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'scores.sqlite'
        self.server = SimpleNamespace(station=Station(Store(self.path)), secure_cookie=False)

    def req(self, path, data=None, cookie='', expected=200):
        h=object.__new__(Handler)
        h.path,h.server=path,self.server
        h.command='GET' if data is None else 'POST'
        h.request_version='HTTP/1.1'
        h.requestline=h.command+' '+path
        h.headers=Message()
        h.headers['Cookie']=cookie
        raw=json.dumps(data).encode() if data is not None else b''
        h.headers['Content-Type']='application/json'
        h.headers['Content-Length']=str(len(raw))
        h.rfile,h.wfile=io.BytesIO(raw),io.BytesIO()
        h.log_request=lambda *args:None
        h.dispatch()
        head,body=h.wfile.getvalue().split(b'\r\n\r\n',1)
        self.assertEqual(int(head.split()[1]),expected,body[:250])
        if b'Content-Encoding: gzip' in head:body=gzip.decompress(body)
        result=json.loads(body) if b'Content-Type: application/json' in head else body
        cookie_line=next((l for l in head.splitlines() if l.startswith(b'Set-Cookie:')),b'')
        return result,cookie_line[12:].split(b';')[0].decode()

    def test_complete_competition_journey(self):
        self.assertIsNone(self.req('/api/dashboard')[0]['user'])
        self.req('/api/step',{},expected=401)
        model,_=self.req('/api/model')
        self.assertEqual(len(model['model']['meshes']),13)
        self.assertEqual(sum(g['name'].startswith('stud_') for g in model['model']['geoms']),6)
        for endpoint in ('/','/app.js','/view.js','/cover.jpg','/style.css','/three.module.min.js'):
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
        self.assertEqual(dash['leaders'][0]['handle'],run['user']['name'])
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
        self.assertEqual(Store(self.path).operator(cookie[5:]),run['user'])
        self.assertEqual(Store(self.path).standings()['total'],1)
        new,_=self.req('/api/run',{'restart':True},cookie)
        self.assertNotEqual(new['run'],rid)
        self.assertEqual(new['seq'],0)
        self.assertEqual(self.req('/api/dashboard',cookie=cookie)[0]['mine']['demos'],1)

    def test_wrist_motion_and_retry(self):
        run,cookie=self.req('/api/run',{})
        model=self.server.station.runs[self.server.station.store.operator(cookie[5:])['id']].world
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
        for invalid in ({'seq': -1}, {'seq': False}, {'seq': 0.0}, {'dy': 10**400}):
            with self.subTest(invalid=invalid):
                self.req('/api/step', {**frame, **invalid}, cookie, expected=400)
        result, _ = self.req('/api/step', frame, cookie)
        self.assertEqual(result['seq'], 1)

    def test_idle_expiry_applies_even_when_no_other_player_joins(self):
        run, cookie = self.req('/api/run', {})
        self.server.station.runs[run['user']['id']].last_seen -= IDLE_SECONDS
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
            self.assertEqual(resumed, {**ended, 'user': run['user']})
            fresh, _ = self.req('/api/run', {'run': run['run'], 'restart': True}, cookie)
            self.assertFalse(fresh['expired'])
            self.assertEqual(fresh['seq'], 0)
