"""Serve the workcell, step each operator's MuJoCo world, and save verified placements."""
import argparse
import gzip
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from threading import Lock
import time
from urllib.parse import urlsplit
import webbrowser

import mujoco

from sim.engine import HZ, JOINTS, Simulation
from sim.store import Store, Problem, GUEST_SESSION_SECONDS, configured_database

ROOT = Path(__file__).resolve().parents[1]
MAX_RUN_FRAMES = HZ * 600
IDLE_SECONDS = 30 * 60
STATIC = {'/': ('index.html','text/html'), '/style.css': ('style.css','text/css'),
          '/app.js': ('app.js','text/javascript'), '/view.js': ('view.js','text/javascript'),
          '/three.module.min.js': ('three.module.min.js','text/javascript'),
          '/cover.jpg': ('cover.jpg','image/jpeg'), '/demo.mp4': ('demo.mp4','video/mp4'),
          '/favicon.svg': ('favicon.svg','image/svg+xml')}


def encoded(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False).encode()


def observation(world):
    d = world.d
    return dict(joints=d.qpos[world.qindices].round(7).tolist(),
                tip=d.site_xpos[world.site].round(7).tolist(),
                brick=d.joint('brick_free').qpos.round(7).tolist(),
                held=world.held, closed=world.closed)


def motion_input(data):
    motion = {}
    for name, limit in (('forward', 1), ('turn', 1), ('lift', 1), ('dy', 800)):
        value = data.get(name, 0)
        if type(value) not in (int, float) or not -limit <= value <= limit:
            raise Problem(400, 'Invalid motion input.')
        motion[name] = value
    jaw = data.get('claw')
    if jaw not in (None, 'open', 'close'):
        raise Problem(400, 'Invalid gripper input.')
    motion['claw'] = jaw
    return motion


class Run:
    def __init__(self, handle, hz=HZ):
        self.hz = hz
        offset = ((secrets.randbelow(41) - 30) / 1000, (secrets.randbelow(61) - 25) / 1000)
        self.world = world = Simulation(offset)
        self.id = secrets.token_hex(16)
        self.lock = Lock()
        self.last_seen = time.monotonic()
        self.saved = False
        self.discarded = False
        self.record = dict(schema='brickshift.episode.v1', episode_id=self.id, task='SO-101 place brick in bin', operator=handle,
                           engine='MuJoCo', engine_version=mujoco.__version__, hz=self.hz,
                           joints=list(JOINTS), angle_unit='rad', length_unit='m',
                           brick_quaternion='wxyz', grasp='proximity-assisted weld',
                           bin_xyz=world.d.xpos[world.bin].tolist(), initial=observation(world), steps=[])
        self.seq = 0

    @property
    def frame_limit(self):
        return MAX_RUN_FRAMES if self.hz == HZ else self.hz * 600

    def response(self, state=None):
        return dict(run=self.id, seq=self.seq, elapsed=len(self.record['steps']) / self.hz,
                    state=self.world.state() if state is None else state, saved=self.saved,
                    expired=self.seq >= self.frame_limit and not self.world.won)

    def step(self, data, store, user):
        with self.lock:
            now = time.monotonic()
            if now - self.last_seen >= IDLE_SECONDS:
                raise Problem(409, 'This run expired after 30 idle minutes. Start a new recording.')
            if self.discarded:
                raise Problem(409, 'A different run is open. Resume to reconnect.')
            self.last_seen = now
            seq = data.get('seq')
            if type(seq) is not int or seq < 0:
                raise Problem(400, 'Send a non-negative integer frame number.')
            if self.saved or seq == self.seq - 1:
                return self.response()
            if seq != self.seq:
                raise Problem(409, 'This run changed. Resume to reconnect.')
            state = None
            if not self.world.won:
                if self.seq >= self.frame_limit:
                    raise Problem(409,'The ten-minute run has ended. Start a fresh recording.')
                motion = motion_input(data)
                state = self.world.step({**motion, 'dt': 1 / self.hz})
                self.record['steps'].append(dict(
                    t=round((seq + 1) / self.hz, 8), input=motion,
                    action=self.world.d.ctrl.round(7).tolist(), observation=observation(self.world),
                ))
            if self.world.won:
                self.record['success'] = True
                store.save(self.id,user,self.record)
                self.saved = True
            self.seq = len(self.record['steps'])
            return self.response(state)


class Station:
    def __init__(self, store, capacity=12):
        self.capacity = capacity
        self.hz = HZ
        self.store = store
        preview = Simulation()
        self.model = gzip.compress(encoded(dict(model=preview.geometry(), state=preview.state())), compresslevel=3)
        self.runs = {}
        self.lock = Lock()

    def get_run(self, user, restart, expected_run=None):
        guest_token = None
        with self.lock:
            now = time.monotonic()
            self.runs = {uid: r for uid, r in self.runs.items() if now - r.last_seen < IDLE_SECONDS}
            run = self.runs.get(user['id']) if user else None
            if not run or (restart and expected_run in (None, run.id)):
                if not run and len(self.runs) >= self.capacity:
                    completed = next((uid for uid, other in self.runs.items() if other.saved), None)
                    if completed is None:
                        raise Problem(503, 'All workcells are occupied. Try again in a few minutes.')
                    del self.runs[completed]
                if user is None:
                    user, guest_token = self.store.create_guest()
                replacement = Run(user['name'], self.hz)
                if run:
                    with run.lock:
                        run.discarded = True
                run = replacement
                self.runs[user['id']] = run
            run.last_seen = time.monotonic()
            return run, user, guest_token

    def current(self, user, run_id):
        with self.lock:
            run = self.runs.get(user['id'])
        if not run or run.id != run_id:
            raise Problem(409, 'A different run is open. Resume to reconnect.')
        return run

    def step(self, user, payload):
        run = self.current(user, payload.get('run'))
        return run.step(payload, self.store, user['id'])


class Handler(BaseHTTPRequestHandler):
    def reply(self,status,body,kind='application/json',headers=()):
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store' if kind=='application/json' else 'no-cache')
        self.send_header('X-Content-Type-Options','nosniff')
        for key,value in headers:
            self.send_header(key,value)
        self.end_headers()
        self.wfile.write(body)

    def handle_api(self):
        path = urlsplit(self.path).path
        s = self.server.station
        jar = SimpleCookie()
        jar.load(self.headers.get('Cookie',''))
        token = jar['bsid'].value if 'bsid' in jar else ''
        if self.command == 'GET':
            if path in STATIC:
                file,kind = STATIC[path]
                return self.reply(200,(ROOT/'web'/file).read_bytes(),kind)
            if path == '/api/tutorial':
                return self.reply(200,(ROOT/'web/tutorial.json.gz').read_bytes(),headers=[('Content-Encoding','gzip')])
            if path == '/api/model':
                return self.reply(200,s.model,headers=[('Content-Encoding','gzip')])
            user = s.store.operator(token)
            uid = user['id'] if user else None
            if path=='/api/dashboard':
                return self.reply(200,encoded(dict(user=user,**s.store.standings(uid))))
            if path=='/api/dataset' and uid:
                return self.reply(200,s.store.export(uid),'application/zip',
                                  [('Content-Disposition','attachment; filename="brickshift-demos.zip"')])
            if path.startswith('/api/episode/') and uid:
                eid = path.split('/')[-1]
                blob = s.store.download(uid,eid)
                return self.reply(200,blob,headers=[('Content-Disposition',f'attachment; filename="brickshift-{eid}.json"')])
            raise Problem(404,'Page unavailable.')
        origin = self.headers.get('Origin')
        if origin and urlsplit(origin).netloc != self.headers.get('Host'):
            raise Problem(403,'Open the workcell on its own website.')
        n = int(self.headers.get('Content-Length','0'))
        if not 0<n<=4096 or self.headers.get_content_type()!='application/json':
            raise Problem(400,'Invalid request.')
        data = json.loads(self.rfile.read(n))
        if not isinstance(data,dict):
            raise Problem(400,'Invalid request.')
        user = s.store.operator(token) if token else None
        if path=='/api/run':
            run, user, guest_token = s.get_run(user, data.get('restart') is True, data.get('run'))
            headers = []
            if guest_token:
                cookie = f'bsid={guest_token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={GUEST_SESSION_SECONDS}'
                if self.server.secure_cookie:
                    cookie += '; Secure'
                headers.append(('Set-Cookie',cookie))
            with run.lock:
                snapshot = dict(user=user, **run.response())
            return self.reply(200, encoded(snapshot), headers=headers)
        if path=='/api/step':
            if not user:
                raise Problem(401,'Allow site cookies and start a new run to continue.')
            return self.reply(200, encoded(s.step(user, data)))
        raise Problem(404,'Page unavailable.')

    def dispatch(self):
        try:
            self.handle_api()
        except Problem as exc:
            self.reply(exc.status,encoded({'error':str(exc)}))
        except (ValueError,UnicodeError):
            self.reply(400,b'{"error":"Invalid request."}')
        except (BrokenPipeError,ConnectionResetError):
            pass

    do_GET = do_POST = dispatch

    def log_request(self,code='-',size='-'):
        if isinstance(code,int) and code>=400:
            super().log_request(code,size)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',default=8040,type=int)
    parser.add_argument('--database',default=configured_database())
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--secure-cookie',action='store_true')
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host,args.port),Handler) as server:
        server.station = Station(Store(args.database))
        server.secure_cookie = args.secure_cookie
        url = f'http://{args.host}:{server.server_port}/'
        print(f'Brickshift is ready at {url}',flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=='__main__':
    main()
