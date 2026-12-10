"""Serve the workcell, step each operator's MuJoCo world, and save verified placements."""
import argparse
import gzip
from io import BytesIO
import json
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Lock
import time
import webbrowser

import mujoco

from sim.engine import COMPILED, HZ, JOINTS, Simulation
from sim.media import RunMedia, camera_frame
from sim.store import Problem

ROOT = Path(__file__).resolve().parents[1]
MAX_RUN_FRAMES = HZ * 600
IDLE_SECONDS = 30 * 60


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
    def __init__(self, handle, world=None):
        offset = ((secrets.randbelow(41) - 30) / 1000, (secrets.randbelow(61) - 25) / 1000)
        if world is None:
            world = Simulation(offset)
        else:
            world.reset(offset)
        self.media = None
        self.world = world
        self.final_state = None
        self.expired = False
        self.id = secrets.token_hex(16)
        self.lock = Lock()
        self.last_seen = time.monotonic()
        self.saved = False
        self.discarded = False
        header = dict(schema='brickshift.episode.v1', episode_id=self.id, task='SO-101 place brick in bin', operator=handle,
                           engine='MuJoCo', engine_version=mujoco.__version__, hz=HZ,
                           joints=list(JOINTS), angle_unit='rad', length_unit='m',
                           brick_quaternion='wxyz', grasp='proximity-assisted weld',
                           bin_xyz=world.d.xpos[world.bin].tolist(), initial=observation(world))
        self.payload = BytesIO()
        self.writer = gzip.GzipFile(fileobj=self.payload, mode='wb', compresslevel=3, mtime=0)
        self.writer.write(encoded(header)[:-1] + b',"steps":[')
        self.seq = 0

    def response(self, state=None):
        if self.discarded:
            raise Problem(409, 'A different run is open. Resume to reconnect.')
        return dict(run=self.id, seq=self.seq, elapsed=self.seq / HZ,
                    state=state or self.final_state or self.world.state(), saved=self.saved,
                    expired=self.expired)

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
            if self.saved:
                return self.response()
            if self.final_state and self.final_state['won'] and seq in (self.seq - 1, self.seq):
                return self.save(store, user)
            if seq == self.seq - 1:
                return self.response()
            if seq != self.seq:
                raise Problem(409, 'This run changed. Resume to reconnect.')
            if self.seq >= MAX_RUN_FRAMES:
                raise Problem(409, 'The ten-minute run has ended. Start a fresh recording.')
            motion = motion_input(data)
            frame = camera_frame(data.get('camera'))
            before = observation(self.world)
            if self.media is None:
                self.media = RunMedia()
            state = self.world.step({**motion, 'dt': 1 / HZ})
            sample = dict(t=round((seq + 1) / HZ, 2), input=motion,
                          action=self.world.d.ctrl.round(7).tolist(), observation=observation(self.world))
            try:
                self.media.append(seq, frame, before, sample['action'], motion)
                if state['won']:
                    self.media.finish()
            except (OSError, ValueError) as exc:
                self.discarded = True
                self.close()
                raise Problem(503, 'Could not record this frame. Start a fresh run.') from exc
            if self.seq:
                self.writer.write(b',')
            self.writer.write(encoded(sample))
            self.seq += 1
            if state['won'] or self.seq >= MAX_RUN_FRAMES:
                self.expired = not state['won']
                self.final_state = state
                self.world = None
                self.writer.write(b'],"success":true}' if state['won'] else b']}')
                self.writer.close()
                if state['won']:
                    return self.save(store, user)
                self.close()
            return self.response(state)

    def save(self, store, user):
        store.insert_episode(self.id, user, self.seq, self.payload.getvalue(), self.media)
        self.saved = True
        self.close()
        return self.response()

    def close(self):
        self.writer.close()
        self.payload.close()
        if self.media is not None:
            self.media.close()
            self.media = None
        self.world = None


class Station:
    def __init__(self, store, capacity=3):
        self.capacity = capacity
        self.store = store
        outputs = [COMPILED / name for name in ('scene.mjb', 'model.json.gz', 'tutorial.json.gz')]
        sources = [ROOT / 'scripts/tutorial.py', ROOT / 'sim/engine.py', ROOT / 'sim/scene.xml',
                   ROOT / 'sim/model/so101_new_calib.xml', *(ROOT / 'sim/model/assets').glob('*.stl')]
        if (not all(path.is_file() for path in outputs)
                or min(path.stat().st_mtime for path in outputs) < max(path.stat().st_mtime for path in sources)):
            subprocess.run([sys.executable, '-m', 'scripts.tutorial'], cwd=ROOT, check=True)
        self.runs = {}
        self.lock = Lock()

    def get_run(self, user, restart, expected_run=None):
        guest_token = None
        with self.lock:
            now = time.monotonic()
            for uid, idle in list(self.runs.items()):
                if now - idle.last_seen >= IDLE_SECONDS:
                    with idle.lock:
                        if now - idle.last_seen >= IDLE_SECONDS:
                            idle.discarded = True
                            idle.close()
                            del self.runs[uid]
            run = self.runs.get(user['id']) if user else None
            if not run or run.discarded or (restart and expected_run in (None, run.id)):
                if not run and len(self.runs) >= self.capacity:
                    completed = next((uid for uid, other in self.runs.items() if other.saved or other.expired), None)
                    if completed is None:
                        raise Problem(503, 'All workcells are occupied. Try again in a few minutes.')
                    del self.runs[completed]
                if user is None:
                    user, guest_token = self.store.create_guest()
                if run:
                    with run.lock:
                        replacement = Run(user['name'], run.world)
                        run.discarded = True
                        run.close()
                        run = replacement
                else:
                    run = Run(user['name'])
                self.runs[user['id']] = run
            run.last_seen = time.monotonic()
            return run, user, guest_token

    def close(self):
        with self.lock:
            for run in self.runs.values():
                with run.lock:
                    run.close()
            self.runs.clear()

    def current(self, user, run_id):
        with self.lock:
            run = self.runs.get(user['id'])
        if not run or run.id != run_id:
            raise Problem(409, 'A different run is open. Resume to reconnect.')
        return run

    def step(self, user, payload):
        run = self.current(user, payload.get('run'))
        return run.step(payload, self.store, user['id'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',default=8040,type=int)
    parser.add_argument('--database')
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--secure-cookie',action='store_true')
    args = parser.parse_args()
    import uvicorn
    from sim.asgi import create_app
    config = uvicorn.Config(create_app(args.database, secure_cookie=args.secure_cookie),
                            host=args.host, port=args.port, ws_max_size=131072, access_log=False)
    with config.bind_socket() as sock:
        sock.listen()
        if args.open:
            webbrowser.open(f'http://{args.host}:{sock.getsockname()[1]}/')
        uvicorn.Server(config).run(sockets=[sock])


if __name__=='__main__':
    main()
