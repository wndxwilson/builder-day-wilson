import io
import unittest

import av
import pyarrow.parquet as pq

from camera_fixture import jpeg
from sim.media import RunMedia, decode_camera


class RecordingFormats(unittest.TestCase):
    def test_video_and_parquet_have_the_same_pre_action_frames_across_batches(self):
        media = RunMedia()
        self.addCleanup(media.close)
        obs = {'joints': [0.] * 6, 'tip': [0.] * 3, 'brick': [0.] * 7, 'held': False, 'closed': False}
        cmd = dict(forward=0, turn=0, lift=0, dy=0, claw=None)
        images = [jpeg('red'), jpeg('blue')]
        for i in range(259):
            media.append(i, decode_camera(images[i % 2]), obs, [1.] * 6, cmd)
        media.finish()
        media.parquet.seek(0)
        rows = pq.read_table(media.parquet)
        self.assertEqual(rows['frame_index'].to_pylist(), list(range(259)))
        self.assertEqual(rows['timestamp'][-1].as_py(), 258/25)
        media.video.seek(0)
        with av.open(io.BytesIO(media.video.read())) as movie:
            count = 0
            for i, frame in enumerate(movie.decode(video=0)):
                r, _, b = frame.to_image().getpixel((20,20))
                self.assertEqual(r > b, i % 2 == 0)
                count += 1
            self.assertEqual(count, rows.num_rows)
