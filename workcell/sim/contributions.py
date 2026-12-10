"""Queue the signed-in player's verified local episode for the Supabase renderer."""
import gzip
import hashlib
import json
import os
from uuid import UUID

import requests

from sim.store import Problem


SCENE_VERSION = "brickshift-so101-v1"


def queue_recording(store, local_user, run_id, bearer):
    try:
        run = UUID(run_id)
    except (ValueError, TypeError, AttributeError):
        raise Problem(400, "Invalid run ID.")
    url = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_PUBLISHABLE_KEY"]
    secret = os.environ["SUPABASE_SECRET_KEY"]
    if not bearer.startswith("Bearer "):
        raise Problem(401, "Sign in with Google to submit.")
    try:
        member = requests.get(url + "/auth/v1/user", headers={"apikey":key,"Authorization":bearer}, timeout=10)
        if member.status_code in (401,403):
            raise Problem(401, "Sign in again to submit.")
        member.raise_for_status()
        owner = str(UUID(member.json()["id"]))
        raw = json.loads(store.download(local_user, run.hex))
        if raw.get("success") is not True or raw.get("episode_id") != run.hex or raw.get("hz") != 30:
            raise Problem(422, "Only successful 30 Hz runs qualify. Start a new run on this host.")
        raw.pop("operator", None)
        payload = gzip.compress(json.dumps(raw, separators=(",",":"),allow_nan=False).encode(), mtime=0)
        checksum = hashlib.sha256(payload).hexdigest()
        with requests.Session() as service:
            service.headers["apikey"] = secret
            if secret.count(".") == 2:
                service.headers["Authorization"] = "Bearer " + secret
            params = {"id":"eq."+str(run), "select":"user_id,source_sha256"}
            target = url + "/rest/v1/brickshift_captures"
            existing = service.get(target, params=params, timeout=10)
            existing.raise_for_status()
            if existing.json():
                if existing.json()[0]["user_id"] != owner:
                    raise Problem(409, "This run already belongs to another contributor.")
                return {"id":str(run),"queued":True}
            profile = service.get(url+"/rest/v1/brickshift_profiles",params={"user_id":"eq."+owner,"select":"user_id"},timeout=10)
            profile.raise_for_status()
            if not profile.json():
                raise Problem(409, "Save your public handle before submitting.")
            obj = f"{url}/storage/v1/object/brickshift-datasets/sources/{run}/{checksum}.json.gz"
            upload = service.post(obj, data=payload, headers={"Content-Type":"application/gzip","x-upsert":"false"}, timeout=90)
            if not upload.ok and not (upload.status_code in (400,409) and str(upload.json().get("statusCode"))=="409"):
                upload.raise_for_status()
            record = {"id":str(run),"user_id":owner,"frames":len(raw["steps"]),"source_sha256":checksum,"scene_version":SCENE_VERSION}
            result = service.post(target,json=record,timeout=15)
            if result.status_code == 409:
                current = service.get(target,params=params,timeout=10)
                current.raise_for_status()
                if not current.json() or current.json()[0]["user_id"] != owner:
                    raise Problem(409, "This run already belongs to another contributor.")
            else:
                result.raise_for_status()
        return {"id":str(run),"queued":True}
    except requests.RequestException as exc:
        raise Problem(503, "Submission service unavailable. Retry this run.") from exc
