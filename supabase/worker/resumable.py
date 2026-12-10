"""Resume large immutable Storage objects using Supabase's six-MiB TUS chunks."""
import base64
import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


CHUNK = 6 * 1024 * 1024


def upload(backend, path, owner, run, name, mime, checksum):
    # A worker may render in a fresh temporary folder on retry. Key the checkpoint by content.
    cache = Path(os.getenv("BRICKSHIFT_UPLOAD_CACHE", Path(tempfile.gettempdir()) / "brickshift-tus"))
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    obj = f"{owner}/{run}/{name}"
    fingerprint = hashlib.sha256((backend.url+"|"+obj+"|"+checksum).encode()).hexdigest()
    checkpoint = cache / fingerprint
    url = backend.url + "/storage/v1/upload/resumable"
    headers = {"Tus-Resumable":"1.0.0"}
    size = path.stat().st_size
    # The final PATCH may have committed even if the response was lost.
    existing = backend.http.head(backend.object_url(owner,run,name,read=True), timeout=30)
    if existing.ok and backend.object_digest(owner,run,name) == checksum:
        checkpoint.unlink(missing_ok=True)
        return
    offset = 0
    upload_url = None
    if checkpoint.exists():
        upload_url = url + "/" + checkpoint.read_text().strip()
        head = backend.http.head(upload_url, headers=headers, timeout=30, allow_redirects=False)
        if head.status_code in (404,410):
            checkpoint.unlink(missing_ok=True)
            upload_url = None
        else:
            head.raise_for_status()
            offset = int(head.headers["Upload-Offset"])
    if upload_url is None:
        metadata = {"bucketName":"brickshift-recordings","objectName":obj,"contentType":mime}
        encoded = ",".join(k+" "+base64.b64encode(v.encode()).decode() for k,v in metadata.items())
        created = backend.http.post(url,headers={**headers,"Upload-Length":str(size),"Upload-Metadata":encoded},
                                    timeout=30,allow_redirects=False)
        created.raise_for_status()
        location = urlsplit(created.headers["Location"])
        marker = "/upload/resumable/"
        if marker not in location.path:
            raise ValueError("Storage returned an invalid TUS location.")
        resource = location.path.split(marker,1)[1] + ("?"+location.query if location.query else "")
        # Reuse the configured Storage origin when carrying the server credential.
        upload_url = url + "/" + resource
        with tempfile.NamedTemporaryFile(dir=cache,mode="w",delete=False) as temp:
            temp.write(resource)
        os.replace(temp.name,checkpoint)
    if not 0 <= offset <= size:
        raise ValueError("Storage returned an invalid TUS offset.")
    with path.open("rb") as source:
        source.seek(offset)
        while offset < size:
            chunk = source.read(CHUNK)
            reply = backend.http.patch(upload_url,headers={**headers,"Content-Type":"application/offset+octet-stream",
                                       "Upload-Offset":str(offset)},data=chunk,timeout=180,allow_redirects=False)
            reply.raise_for_status()
            offset += len(chunk)
            if int(reply.headers["Upload-Offset"]) != offset:
                raise RuntimeError("Unexpected TUS offset after upload.")
    checkpoint.unlink(missing_ok=True)
