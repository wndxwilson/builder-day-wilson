"""Stage server-verified SO-101 runs and validate pending Supabase submissions."""
import argparse
import hashlib
import math
import logging
import time
import os
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

import av
import pyarrow as pa
import pyarrow.parquet as pq
import requests


FILES = ("trajectory.parquet", "front.mp4", "handeye.mp4")
BUCKET = "brickshift-recordings"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def validate(folder, frames, fps):
    """Validate a single run's staging files, before packing shared LeRobot v3 shards."""
    trajectory = pq.ParquetFile(folder / FILES[0])
    if trajectory.metadata.num_rows != frames or frames < 1 or fps != 30:
        raise ValueError("Unexpected trajectory length or sampling rate.")
    schema = trajectory.schema_arrow
    for name in ("frame_index", "timestamp", "observation.state", "action"):
        if name not in schema.names:
            raise ValueError(f"Missing trajectory column: {name}.")
    if schema.field("frame_index").type != pa.int64() or schema.field("timestamp").type != pa.float32():
        raise ValueError("Invalid frame index or timestamp datatype.")
    for name in ("observation.state", "action"):
        field = schema.field(name).type
        if not (pa.types.is_list(field) or pa.types.is_fixed_size_list(field)) or field.value_type != pa.float32():
            raise ValueError(f"{name} must contain float32 joint vectors.")
    index = 0
    for batch in trajectory.iter_batches(batch_size=1024, columns=["frame_index", "timestamp", "observation.state", "action"]):
        for row in batch.to_pylist():
            t = row["timestamp"]
            if row["frame_index"] != index or t is None or not math.isclose(t, index / fps, rel_tol=0, abs_tol=0.0001):
                raise ValueError("Frame index or timestamp is out of sequence.")
            for name in ("observation.state", "action"):
                vector = row[name]
                if vector is None or len(vector) != 6 or any(v is None or not math.isfinite(v) for v in vector):
                    raise ValueError(f"Invalid joint vector in {name}.")
            index += 1
    for name in FILES[1:]:
        count = 0
        with av.open(str(folder / name)) as video:
            if "mp4" not in video.format.name.split(",") or len(video.streams.video) != 1:
                raise ValueError(f"{name} must contain one MP4 video stream.")
            for frame in video.decode(video=0):
                if (frame.width, frame.height) != (640, 480) or frame.time is None:
                    raise ValueError(f"Invalid camera frame in {name}.")
                if abs(frame.time - count / fps) > 0.001:
                    raise ValueError(f"Camera clock mismatch in {name}.")
                count += 1
        if count != frames:
            raise ValueError(f"Camera frame count mismatch in {name}.")


class Backend:
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        parsed = urlsplit(self.url)
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")):
            raise ValueError("Set SUPABASE_URL to the project's HTTPS origin or local Supabase.")
        self.http = requests.Session()
        self.http.headers["apikey"] = key
        if key.count(".") == 2:  # Legacy service-role JWT. New secret keys use only apikey.
            self.http.headers["Authorization"] = f"Bearer {key}"

    def rpc(self, name, params):
        response = self.http.post(self.url + "/rest/v1/rpc/brickshift_" + name, json=params, timeout=30)
        response.raise_for_status()

    def object_url(self, owner, run, name, *, read=False):
        prefix = "authenticated/" if read else ""
        return f"{self.url}/storage/v1/object/{prefix}{BUCKET}/{UUID(str(owner))}/{UUID(str(run))}/{quote(name)}"

    def stage(self, folder, owner, run, scene, frames):
        from resumable import CHUNK, upload
        validate(folder, frames, 30)
        hashes = {name: digest(folder / name) for name in FILES}
        self.rpc("register_run", {"p_id": run, "p_user_id": owner, "p_frames": frames,
                                  "p_fps": 30, "p_scene_version": scene, "p_sha256": hashes})
        for name in FILES:
            mime = "video/mp4" if name.endswith(".mp4") else "application/octet-stream"
            if (folder / name).stat().st_size > CHUNK:
                upload(self, folder/name, owner, run, name, mime, hashes[name])
                continue
            with (folder / name).open("rb") as data:
                result = self.http.post(self.object_url(owner, run, name), data=data,
                                        headers={"Content-Type": mime, "x-upsert": "false"}, timeout=180)
            if result.ok:
                continue
            # The same run may be restaged after a partial upload. Verify any existing object.
            if result.status_code in (400, 409) and str(result.json().get("statusCode")) in ("400", "409"):
                if self.object_digest(owner, run, name) == hashes[name]:
                    continue
            result.raise_for_status()

    def object_digest(self, owner, run, name, output=None):
        checksum = hashlib.sha256()
        with self.http.get(self.object_url(owner, run, name, read=True), stream=True, timeout=180) as response:
            response.raise_for_status()
            for block in response.iter_content(chunk_size=1024 * 1024):
                checksum.update(block)
                if output is not None:
                    output.write(block)
        return checksum.hexdigest()

    def review(self):
        response = self.http.get(self.url + "/rest/v1/brickshift_runs", params={
            "status": "eq.pending", "select": "id,user_id,frames,fps,artifact_sha256",
            "order": "submitted_at.asc,id.asc", "limit": "50",
        }, timeout=30)
        response.raise_for_status()
        for row in response.json():
            reason = None
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                try:
                    for name in FILES:
                        with (folder / name).open("wb") as output:
                            checksum = self.object_digest(row["user_id"], row["id"], name, output)
                        if checksum != row["artifact_sha256"][name]:
                            raise ValueError("Recording checksum mismatch.")
                    validate(folder, row["frames"], row["fps"])
                except (ValueError, av.error.InvalidDataError, pa.ArrowInvalid) as exc:
                    reason = str(exc)[:500] or "Invalid recording."
            # Transport or filesystem errors propagate, leaving the submission pending for retry.
            self.rpc("review_run", {"p_id": row["id"], "p_accepted": reason is None, "p_reason": reason})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    stage = commands.add_parser("stage", help="Run on the trusted recorder after a verified placement.")
    stage.add_argument("folder", type=Path)
    stage.add_argument("--owner", required=True)
    stage.add_argument("--run", required=True)
    stage.add_argument("--scene", required=True)
    stage.add_argument("--frames", type=int, required=True)
    commands.add_parser("review", help="Process up to 50 pending submissions.")
    commands.add_parser("process", help="Render queued simulator submissions and validate staged artifacts.")
    commands.add_parser("serve", help="Continuously process the Supabase queue.")
    args = parser.parse_args()
    backend = Backend(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    if args.command == "stage":
        backend.stage(args.folder, str(UUID(args.owner)), str(UUID(args.run)), args.scene, args.frames)
    else:
        if args.command == "review":
            backend.review()
            return
        from prepare import prepare
        if args.command == "process":
            prepare(backend)
            backend.review()
            return
        while True:
            try:
                prepare(backend)
                backend.review()
            except (requests.RequestException, OSError) as exc:
                logging.warning("Worker will retry after %s", type(exc).__name__)
            time.sleep(10)


if __name__ == "__main__":
    main()
