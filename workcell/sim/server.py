"""Serve the workcell, step each operator's MuJoCo world, and save verified placements."""
import argparse
import gzip
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mujoco
from pathlib import Path
import secrets
from threading import Lock
import time
from urllib.parse import urlsplit
import webbrowser

from sim.engine import Simulation, ARM
from sim.store import Store, Problem, GUEST_SESSION_SECONDS

ROOT = Path(__file__).resolve().parents[1]
HZ = 25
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


class Run:
    def __init__(self, handle):
        self.world = world = Simulation()
        offset = ((secrets.randbelow(41) - 30) / 1000, (secrets.randbelow(61) - 25) / 1000)
        world.reset(offset)
        world.qindices = [*world.qa, world.m.joint('gripper').qposadr[0]]
        self.id = secrets.token_hex(16)
        self.lock = Lock()
        self.last_seen = time.monotonic()
        self.saved = False
        self.record = dict(schema='brickshift.episode.v1', episode_id=self.id, task='SO-101 place brick in bin', operator=handle,
                           engine='MuJoCo', engine_version=mujoco.__version__, hz=HZ,
                           joints=[*ARM,'gripper'], angle_unit='rad', length_unit='m',
                           brick_quaternion='wxyz', grasp='proximity-assisted weld',
                           bin_xyz=world.d.xpos[world.bin].tolist(), initial=observation(world), steps=[])
        self.seq = 0

    def response(self):
        return dict(run=self.id, seq=self.seq, elapsed=len(self.record['steps']) / HZ, state=self.world.state(), saved=self.saved)

    def step(self, data, store, user):
        with self.lock:
            self.last_seen = time.monotonic()
            if self.saved or data.get('seq') == self.seq - 1:
                return self.response()
            if type(data.get('seq')) is not int or data['seq'] != self.seq:
                raise Problem(409,'This run changed. Reload the workcell to reconnect.')
            if not self.world.won:
                if self.seq >= HZ*600:
                    raise Problem(409,'The ten-minute run has ended. Start a fresh recording.')
                motion = {}
                for name in ('forward','turn','lift','dy'):
                    val = data.get(name, 0)
                    limit = 800 if name == 'dy' else 1
                    if type(val) not in (int,float) or not math.isfinite(val) or abs(val)>limit:
                        raise Problem(400,'Invalid motion input.')
                    motion[name] = val
                jaw = data.get('claw')
                if jaw not in (None, 'open', 'close'):
                    raise Problem(400,'Invalid gripper input.')
                motion['claw'] = jaw
                self.world.step(dict(**motion,dt=1/HZ))
                self.record['steps'].append(dict(t=round((self.seq+1)/HZ,2), input=motion,
                    action=self.world.d.ctrl.round(7).tolist(), observation=observation(self.world)))
            if self.world.won:
                self.record['success'] = True
                store.save(self.id,user,self.record)
                self.saved = True
            self.seq = len(self.record['steps'])
            return self.response()


class Station:
    def __init__(self, store, capacity=12):
        self.capacity = capacity
        self.store = store
        preview = Simulation()
        self.preview = dict(model=preview.geometry(), state=preview.state())
        self.model = gzip.compress(encoded(self.preview), compresslevel=3)
        del self.preview
        self.runs = {}
        self.lock = Lock()

    def get_run(self, user, restart):
        guest_token = None
        with self.lock:
            self.runs = {uid:r for uid,r in self.runs.items() if time.monotonic()-r.last_seen < 1800}
            run = self.runs.get(user['id']) if user else None
            if restart or not run:
                if not run and len(self.runs) >= self.capacity:
                    completed = next((uid for uid, other in self.runs.items() if other.saved), None)
                    if completed is not None:
                        del self.runs[completed]
                if len(self.runs) >= self.capacity and not run:
                    raise Problem(503,'All workcells are occupied. Try again in a few minutes.')
                if user is None:
                    user, guest_token = self.store.create_guest()
                run = Run(user['name'])
                self.runs[user['id']] = run
            run.last_seen = time.monotonic()
            return run, user, guest_token

    def current(self, user, run_id):
        with self.lock:
            run = self.runs.get(user['id'])
        if not run or run.id != run_id:
            raise Problem(409,'A different run is open. Reload the workcell to reconnect.')
        return run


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
            run, user, guest_token = s.get_run(user,data.get('restart') is True)
            headers = []
            if guest_token:
                cookie = f'bsid={guest_token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={GUEST_SESSION_SECONDS}'
                if self.server.secure_cookie:
                    cookie += '; Secure'
                headers.append(('Set-Cookie',cookie))
            with run.lock:
                return self.reply(200,encoded(dict(user=user, **run.response())),headers=headers)
        if path=='/api/step':
            if not user:
                raise Problem(401,'Allow site cookies and start a new run to continue.')
            return self.reply(200,encoded(s.current(user,data.get('run')).step(data,s.store,user['id'])))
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
    parser.add_argument('--database',default=str(ROOT/'data/brickshift.sqlite'))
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
