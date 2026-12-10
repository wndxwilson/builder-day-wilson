"""Rebuild synchronized RGB views on the worker from verified pre-action MuJoCo states."""
from contextlib import ExitStack, closing
import gzip
import hashlib
import json
import math
import tempfile
from pathlib import Path

import av
import pyarrow as pa
import pyarrow.parquet as pq

from scripts.lerobot_export import CAMERAS, EpisodeRenderer, vector
from sim.engine import JOINTS


def render(record, folder):
    if (record.get("success") is not True or record.get("hz") != 30 or tuple(record.get("joints", ())) != JOINTS
            or record.get("schema") != "brickshift.episode.v1" or record.get("angle_unit") != "rad"):
        raise ValueError("Unsupported source recording.")
    schema = pa.schema([("frame_index",pa.int64()),("timestamp",pa.float32()),
                        ("observation.state",pa.list_(pa.float32(),6)),("action",pa.list_(pa.float32(),6))])
    with ExitStack() as ctx:
        renderer = ctx.enter_context(closing(EpisodeRenderer()))
        tracks = {}
        for feature, name in zip(CAMERAS, ("front.mp4","handeye.mp4"), strict=True):
            mux = ctx.enter_context(av.open(str(folder/name),"w"))
            track = mux.add_stream("libx264",rate=30)
            track.width, track.height, track.pix_fmt = 640,480,"yuv420p"
            tracks[feature] = (mux,track)
        parquet = ctx.enter_context(pq.ParquetWriter(folder/"trajectory.parquet",schema))
        observation = record["initial"]
        rows = []
        for i, step in enumerate(record["steps"]):
            if not math.isclose(step["t"],(i+1)/30,rel_tol=0,abs_tol=1e-6):
                raise ValueError("Source clock is inconsistent.")
            state = vector(observation["joints"],6)
            for feature, image in renderer.images(state,observation).items():
                mux, track = tracks[feature]
                frame = av.VideoFrame.from_ndarray(image,format="rgb24")
                for packet in track.encode(frame):
                    mux.mux(packet)
            rows.append({"frame_index":i,"timestamp":i/30,"observation.state":state.tolist(),
                         "action":vector(step["action"],6).tolist()})
            if len(rows) >= 512:
                parquet.write_table(pa.Table.from_pylist(rows,schema=schema))
                rows.clear()
            observation = step["observation"]
        if rows:
            parquet.write_table(pa.Table.from_pylist(rows,schema=schema))
        for mux,track in tracks.values():
            for packet in track.encode():
                mux.mux(packet)


def prepare(backend):
    result = backend.http.get(backend.url+"/rest/v1/brickshift_captures",
                              params={"finished_at":"is.null","order":"created_at.asc,id.asc","limit":"10"},timeout=30)
    result.raise_for_status()
    for job in result.json():
        name = f"sources/{job['id']}/{job['source_sha256']}.json.gz"
        response = backend.http.get(backend.url+"/storage/v1/object/authenticated/brickshift-datasets/"+name,timeout=90)
        response.raise_for_status()
        reason = None
        try:
            if hashlib.sha256(response.content).hexdigest() != job["source_sha256"]:
                raise ValueError("Source checksum mismatch.")
            record = json.loads(gzip.decompress(response.content))
            if (record["episode_id"] != job["id"].replace("-","") or job["frames"] != len(record["steps"])
                    or job["scene_version"] != "brickshift-so101-v1"):
                raise ValueError("Source metadata mismatch.")
            with tempfile.TemporaryDirectory() as work:
                render(record,Path(work))
                backend.stage(Path(work),job["user_id"],job["id"],job["scene_version"],job["frames"])
        except (ValueError, KeyError, gzip.BadGzipFile) as exc:
            reason = str(exc)[:500] or "Invalid source recording."
        backend.rpc("finish_capture",{"p_id":job["id"],"p_error":reason})
