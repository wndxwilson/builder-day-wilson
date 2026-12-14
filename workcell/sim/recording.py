"""Validate completed browser recordings and commit their synchronized artifacts."""
import gzip
import hashlib
import hmac
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryFile

from sim.store import Problem

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'web/assets'
HZ = 25
JOINTS = ('shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper')
MAX_FRAMES = HZ * 600
MAX_UPLOAD = 192 * 1024 * 1024
MAX_JPEG = 72 * 1024


def ticket(token, nonce):
    if not isinstance(nonce, str) or not re.fullmatch('[0-9a-f]{32}', nonce):
        raise Problem(400, 'Invalid recording identifier.')
    digest = hmac.digest(token.encode(), ('browser-v1:' + nonce).encode(), hashlib.sha256)
    return digest[:16].hex(), [(int(nonce[-4:-2], 16) % 41 - 30) / 1000,
                                (int(nonce[-2:], 16) % 61 - 25) / 1000]


def read_frame(source):
    header = source.readline(513)
    if not header:
        return None
    try:
        if not header.endswith(b'\n'):
            raise ValueError
        item = json.loads(header)
        size = item.pop('bytes')
        if type(size) is not int or not 0 < size <= MAX_JPEG:
            raise ValueError
        control = {}
        for name, low, high in [('forward', -1, 1), ('turn', -1, 1), ('lift', -1, 1), ('dy', -800, 800)]:
            v = item.get(name, 0)
            if type(v) not in (int, float) or not low <= v <= high:
                raise ValueError
            control[name] = v
        control['claw'] = item.get('claw')
        if control['claw'] not in (None, 'open', 'close'):
            raise ValueError
        jpeg = source.read(size)
        if len(jpeg) != size:
            raise ValueError
        return control, jpeg
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Problem(400, 'Invalid recording frame.') from None


def verify_and_save(store, user, episode, offset, source):
    store.log_transaction(episode, user['id'], 'recording_started')
    try:
        _verify_and_save(store, user, episode, offset, source)
    except Exception:
        try:
            store.log_transaction(episode, user['id'], 'recording_failed')
        except Exception:
            logging.exception('Could not log recording failure')
        raise


def _verify_and_save(store, user, episode, offset, source):
    controls = []
    while (frame := read_frame(source)) is not None:
        if len(controls) >= MAX_FRAMES:
            raise Problem(413, 'Recording exceeds ten minutes.')
        controls.append(frame[0])
    if not controls:
        raise Problem(400, 'Recording is empty.')
    with TemporaryFile() as rows:
        # The same WASM binary and controller make the verification independent of client-supplied poses.
        result = subprocess.run(['node', ROOT / 'scripts/replay.mjs', ASSETS / 'browser.xml', *map(str, offset)],
                                input=json.dumps(controls).encode(), stdout=rows, timeout=120)
        if result.returncode == 2:
            raise Problem(422, 'The recorded controls did not complete a placement.')
        result.check_returncode()
        rows.seek(0)
        header = dict(schema='brickshift.episode.v1', episode_id=episode, task='SO-101 place brick in bin',
                      operator=user['name'], engine='MuJoCo', hz=HZ, joints=JOINTS, angle_unit='rad',
                      length_unit='m', brick_quaternion='wxyz', grasp='proximity-assisted weld',
                      runtime='browser-wasm-v1', camera_verification='client-supplied, unverified', **json.loads(rows.readline()))
        from sim.media import RunMedia, decode_camera
        media = RunMedia()
        try:
            source.seek(0)
            before = header['initial']
            payload = BytesIO()
            with gzip.GzipFile(fileobj=payload, mode='wb', compresslevel=3, mtime=0) as output:
                output.write(json.dumps(header).encode()[:-1] + b',"steps":[')
                for index, raw in enumerate(rows):
                    row = json.loads(raw)
                    control, jpeg = read_frame(source)
                    media.append(index, decode_camera(jpeg), before, row['action'], control)
                    before = row['observation']
                    if index:
                        output.write(b',')
                    output.write(raw.rstrip())
                output.write(b'],"success":true}')
            media.finish()
            from sim.storage import upload_recording, delete_recording
            upload_recording(episode, payload.getvalue(), media,
                             lambda event, artifact: store.log_transaction(episode, user['id'], event, artifact))
            try:
                store.insert_episode(episode, user['id'], len(controls), payload.getvalue(), media)
            except Exception:
                try:
                    if not store.has_episode(user['id'], episode):
                        delete_recording(episode)
                except Exception:
                    logging.exception('Could not reconcile incomplete recording')
                raise
        finally:
            media.close()
