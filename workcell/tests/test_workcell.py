import gzip
import io
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

import av
import pyarrow.parquet as pq

from camera_fixture import CAMERA
from scripts.tutorial import STEPS
from sim.recording import ASSETS, ROOT, read_frame, ticket, verify_and_save
from sim.store import Problem


def controls():
    # Stop on the exact control on which the browser registers the settled brick.
    return [cmd for n, cmd, _ in STEPS for _ in range(n)][:117]


def packet(cmd, image=CAMERA):
    return json.dumps({**cmd, 'bytes':len(image)}).encode() + b'\n' + image


class BrowserRecording(unittest.TestCase):
    def test_wasm_placement_and_aligned_exports(self):
        captured = {}
        def insert(episode, user, frames, payload, media):
            media.video.seek(0)
            media.parquet.seek(0)
            with av.open(io.BytesIO(media.video.read())) as movie:
                captured['video_frames'] = sum(1 for _ in movie.decode(video=0))
            captured.update(frames=frames, record=json.loads(gzip.decompress(payload)),
                            table=pq.read_table(media.parquet))
        store = Mock()
        store.insert_episode.side_effect = insert
        with patch('sim.storage.upload_recording') as upload:
            verify_and_save(store, {'id':1,'name':'guest'}, 'test', [0,0],
                            io.BytesIO(b''.join(map(packet, controls()))))
            upload.assert_called_once()
        self.assertEqual(captured['video_frames'], captured['frames'])
        record, rows = captured['record'], captured['table']
        self.assertTrue(record['success'])
        self.assertEqual(record['camera_verification'], 'client-supplied, unverified')
        self.assertEqual(rows.schema.metadata[b'camera_verification'], b'client-supplied, unverified')
        self.assertEqual(record['hz'], 25)
        self.assertEqual(record['engine_version'], '3.17.0')
        self.assertEqual(rows['frame_index'].to_pylist(), list(range(117)))
        self.assertEqual(rows['timestamp'][-1].as_py(), 116/25)
        self.assertEqual(record['steps'][-1]['t'], 117/25)
        self.assertTrue(any(s['observation']['held'] for s in record['steps']))
        self.assertFalse(record['steps'][-1]['observation']['held'])
        for i, step in enumerate(record['steps']):
            prior = record['steps'][i-1]['observation'] if i else record['initial']
            for a, b in zip(prior['joints'], rows['observation.state'][i].as_py()):
                self.assertAlmostEqual(a,b,places=5)
            self.assertEqual(len(step['action']), 6)

    def test_rejects_miss_early_release_and_controls_after_victory(self):
        for cmds in ([{'claw':'close'}], controls()[:-1], controls()+[{}]):
            with self.subTest(frames=len(cmds)), self.assertRaises(Problem) as error:
                verify_and_save(Mock(), {'id':1,'name':'test'}, 'test', [0,0],
                                io.BytesIO(b''.join(map(packet, cmds))))
            self.assertEqual(error.exception.status,422)

    def test_failed_database_save_cleans_only_unsaved_uploads(self):
        for saved in (False, True):
            store = Mock()
            store.has_episode.return_value = saved
            store.insert_episode.side_effect = Problem(503, 'Database unavailable')
            with patch('sim.storage.upload_recording'), patch('sim.storage.delete_recording') as delete:
                with self.assertRaises(Problem):
                    verify_and_save(store, {'id':1, 'name':'test'}, 'test', [0,0],
                                    io.BytesIO(b''.join(map(packet, controls()))))
                self.assertEqual(delete.call_count, 0 if saved else 1)

    def test_parser_bounds_and_session_scoped_tickets(self):
        for data in (b'null\n', b'x'*520, packet({'dy':1000}), packet({'lift':True}),
                     packet({'claw':8}), packet({})[:-1]):
            with self.assertRaises(Problem):
                read_frame(io.BytesIO(data))
        nonce = '0'*32
        self.assertEqual(ticket('a',nonce),ticket('a',nonce))
        self.assertNotEqual(ticket('a',nonce),ticket('b',nonce))

    def test_worker_restarts_and_replays_deterministically(self):
        subprocess.run(['node', ROOT/'tests/worker_test.mjs', ASSETS/'browser.xml'],
                       input=json.dumps(controls()).encode(), check=True)
