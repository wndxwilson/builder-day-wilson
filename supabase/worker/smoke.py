"""Integration check against a disposable local Supabase stack (never a hosted project)."""
import os
import tempfile
from pathlib import Path
from uuid import uuid4

import av
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import requests

from recordings import Backend, digest, validate, FILES


URL = "http://127.0.0.1:54321"
ANON = os.environ["ANON_KEY"]
ADMIN = os.environ["SERVICE_ROLE_KEY"]


def call(method, path, key=ANON, token=None, **kwargs):
    return requests.request(method, URL + path, headers={
        "apikey": key, "Authorization": "Bearer " + (token or key),
    }, timeout=15, **kwargs)


def rpc(name, params=None, token=None, key=ANON):
    return call("POST", "/rest/v1/rpc/brickshift_" + name, key, token, json=params or {})


def player(handle):
    email, password = str(uuid4()) + "@example.test", str(uuid4())
    call("POST", "/auth/v1/admin/users", ADMIN, json={
        "email": email, "password": password, "email_confirm": True,
    }).raise_for_status()
    auth = call("POST", "/auth/v1/token?grant_type=password", json={"email": email, "password": password})
    auth.raise_for_status()
    session = auth.json()
    token = session["access_token"]
    call("POST", "/rest/v1/brickshift_profiles", token=token, json={"handle": handle}).raise_for_status()
    return session["user"]["id"], token


def fixtures(folder):
    vectors = pa.array([[0.0] * 6] * 3, type=pa.list_(pa.float32(), 6))
    pq.write_table(pa.table({
        "frame_index": pa.array(range(3), type=pa.int64()),
        "timestamp": pa.array([i / 30 for i in range(3)], type=pa.float32()),
        "observation.state": vectors, "action": vectors,
    }), folder / FILES[0])
    for name in FILES[1:]:
        with av.open(str(folder / name), "w") as video:
            stream = video.add_stream("mpeg4", rate=30)
            stream.width, stream.height = 640, 480
            stream.pix_fmt = "yuv420p"
            for i in range(3):
                frame = av.VideoFrame.from_ndarray(np.full((480, 640, 3), i, dtype=np.uint8), format="rgb24")
                for packet in stream.encode(frame):
                    video.mux(packet)
            for packet in stream.encode():
                video.mux(packet)


def main():
    backend = Backend(URL, ADMIN)
    owner, token = player("Pilot_" + uuid4().hex[:8])
    peer, peer_token = player("Pilot_" + uuid4().hex[:8])
    run = str(uuid4())
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        fixtures(folder)
        validate(folder, 3, 30)
        from resumable import CHUNK, upload
        from unittest.mock import patch
        large = folder / "resumable-test.mp4"
        large.write_bytes(os.urandom(CHUNK + 1024))
        checksum = digest(large)
        probe = str(uuid4())
        original = backend.http.patch
        def interrupt(url, **kwargs):
            if kwargs["headers"]["Upload-Offset"] != "0":
                raise requests.ConnectionError("Simulated interrupted transfer")
            return original(url, **kwargs)
        with patch.object(backend.http,"patch",side_effect=interrupt):
            try:
                upload(backend,large,owner,probe,"front.mp4","video/mp4",checksum)
            except requests.ConnectionError:
                pass
            else:
                raise AssertionError("Expected interrupted transfer")
        upload(backend,large,owner,probe,"front.mp4","video/mp4",checksum)
        assert backend.object_digest(owner,probe,"front.mp4") == checksum
        params = {"p_id":run, "p_user_id":owner, "p_frames":3, "p_fps":30, "p_scene_version":"ci",
                  "p_sha256":{name:digest(folder / name) for name in FILES}}
        assert 400 <= rpc("register_run", params, token=token).status_code < 500
        rpc("register_run", params, key=ADMIN).raise_for_status()
        assert 400 <= rpc("submit_run", {"p_id":run}, token=token).status_code < 500
        backend.stage(folder, owner, run, "ci", 3)
        backend.stage(folder, owner, run, "ci", 3)
        obj = f"/storage/v1/object/authenticated/brickshift-recordings/{owner}/{run}/front.mp4"
        assert call("GET", obj, token=token).ok
        assert 400 <= call("GET", obj, token=peer_token).status_code < 500
        assert 400 <= call("GET", obj).status_code < 500
        assert 400 <= rpc("submit_run", {"p_id":run}, token=peer_token).status_code < 500
        assert rpc("submit_run", {"p_id":run}, token=token).json() == "pending"
        assert 400 <= rpc("review_run", {"p_id":run, "p_accepted":True}, token=token).status_code < 500
        assert rpc("leaderboard", token=token).json()["mine"]["demos"] == 0
        backend.review()
        assert rpc("submit_run", {"p_id":run}, token=token).json() == "accepted"
        assert rpc("review_run", {"p_id":run, "p_accepted":True}, key=ADMIN).json() == "accepted"
        # Another owner has an equal score; both share rank one.
        second = str(uuid4())
        backend.stage(folder, peer, second, "ci", 3)
        rpc("submit_run", {"p_id": second}, token=peer_token).raise_for_status()
        backend.review()
        board = rpc("leaderboard").json()
        assert board["total"] == 2 and board["mine"] is None
        assert [r["rank"] for r in board["leaders"]] == [1, 1]
        assert all(set(row) == {"rank", "handle", "demos", "minutes"} for row in board["leaders"])
        # Corrupt a worker-staged artifact before validation. No additional point may be awarded.
        third = str(uuid4())
        backend.stage(folder, owner, third, "ci", 3)
        backend.http.put(backend.object_url(owner, third, "handeye.mp4"), data=b"broken",
                         headers={"Content-Type":"video/mp4"}, timeout=15).raise_for_status()
        rpc("submit_run", {"p_id":third}, token=token).raise_for_status()
        backend.review()
        assert rpc("submit_run", {"p_id":third}, token=token).json() == "rejected"
        assert rpc("leaderboard").json()["total"] == 2
    from sim.contributions import queue_recording
    from sim.server import Run
    from sim.store import Store, Problem
    from prepare import prepare
    with tempfile.TemporaryDirectory() as tmp:
        local = Store(Path(tmp) / "game.sqlite")
        guest, _ = local.create_guest()
        game = Run("LocalPilot", hz=30)
        for i in range(3):
            game.step({"seq":i}, local, guest["id"])
        # The game physics tests cover the win condition. This fixture exercises its saved shape.
        game.record["success"] = True
        local.save(game.id,guest["id"],game.record)
        os.environ.update(SUPABASE_URL=URL,SUPABASE_PUBLISHABLE_KEY=ANON,SUPABASE_SECRET_KEY=ADMIN)
        try:
            queue_recording(local,guest["id"]+1,game.id,"Bearer "+token)
        except Problem as error:
            assert error.status == 404
        else:
            raise AssertionError("A different browser session could submit the recording.")
        receipt = queue_recording(local,guest["id"],game.id,"Bearer "+token)
        assert receipt == queue_recording(local,guest["id"],game.id,"Bearer "+token)
        prepare(backend)
        backend.review()
        assert rpc("leaderboard",token=token).json()["mine"]["demos"] == 2
    print("Verified auth, private media, validation, owner isolation, retry safety, and shared ranks.")


if __name__ == "__main__":
    main()
