"""Write the pre-action camera frame and training row for each accepted control."""
import base64
from binascii import Error as Base64Error
from io import BytesIO
from tempfile import TemporaryFile

import av
from PIL import Image, UnidentifiedImageError
import pyarrow as pa
import pyarrow.parquet as pq

from sim.engine import HZ, JOINTS
from sim.store import Problem


WIDTH, HEIGHT = 320, 180
JOINT_VECTOR = pa.list_(pa.float32(), len(JOINTS))
SCHEMA = pa.schema([
    ('frame_index', pa.int32()), ('timestamp', pa.float64()),
    ('observation.state', JOINT_VECTOR), ('action', JOINT_VECTOR),
    ('tip_xyz', pa.list_(pa.float32(), 3)), ('brick_xyz_wxyz', pa.list_(pa.float32(), 7)),
    ('held', pa.bool_()), ('closed', pa.bool_()), ('forward', pa.float32()),
    ('turn', pa.float32()), ('lift', pa.float32()), ('dy', pa.float32()), ('claw', pa.string()),
], metadata={b'joints': ','.join(JOINTS).encode(), b'hz': str(HZ).encode(),
             b'angle_unit': b'rad', b'length_unit': b'm', b'camera': b'browser_workcell'})


def camera_frame(value):
    if not isinstance(value, str) or not 0 < len(value) <= 96 * 1024:
        raise Problem(400, 'Reload the playroom to send a camera frame with each control.')
    try:
        raw = base64.b64decode(value, validate=True)
        with Image.open(BytesIO(raw), formats=['JPEG']) as image:
            if image.size != (WIDTH, HEIGHT):
                raise ValueError
            return av.VideoFrame.from_image(image.convert('RGB'))
    except (Base64Error, OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        raise Problem(400, 'Invalid camera frame. Reload the playroom to reconnect.') from None


class RunMedia:
    def __init__(self):
        self.video = TemporaryFile()
        self.parquet = TemporaryFile()
        self.movie = av.open(self.video, 'w', format='mp4')
        self.stream = self.movie.add_stream('libx264', rate=HZ)
        self.stream.width, self.stream.height = WIDTH, HEIGHT
        self.stream.pix_fmt = 'yuv420p'
        self.stream.thread_count = 1
        self.stream.options = {'preset': 'ultrafast', 'crf': '26', 'maxrate': '512k', 'bufsize': '1M'}
        self.table = pq.ParquetWriter(self.parquet, SCHEMA, compression='zstd')
        self.rows = []

    def append(self, index, frame, obs, action, motion):
        frame.pts = index
        for packet in self.stream.encode(frame):
            self.movie.mux(packet)
        self.rows.append({'frame_index': index, 'timestamp': index / HZ,
                          'observation.state': obs['joints'], 'action': action,
                          'tip_xyz': obs['tip'], 'brick_xyz_wxyz': obs['brick'],
                          'held': obs['held'], 'closed': obs['closed'], **motion})
        if len(self.rows) == 256:
            self.flush_rows()

    def flush_rows(self):
        if self.rows:
            self.table.write_table(pa.Table.from_pylist(self.rows, schema=SCHEMA))
            self.rows.clear()

    def finish(self):
        for packet in self.stream.encode():
            self.movie.mux(packet)
        self.movie.close()
        self.flush_rows()
        self.table.close()

    def close(self):
        self.movie.close()
        self.table.close()
        self.video.close()
        self.parquet.close()
