"""Install the pinned robot meshes and renderer for a fresh website checkout."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = 'https://raw.githubusercontent.com/TheRobotStudio/SO-ARM100/141aea7bcac2744d92998e30268c413202a56f96/Simulation/SO101/assets/'


def install(entry):
    name, digest = entry
    path = ROOT/name
    if path.is_file() and sha256(path.read_bytes()).hexdigest() == digest:
        return
    url = ('https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.min.js'
           if name.startswith('web/') else UPSTREAM+path.name)
    with urlopen(url,timeout=60) as response:
        data = response.read()
    if sha256(data).hexdigest() != digest:
        raise RuntimeError(f'Unexpected asset contents for {name}')
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data)


if __name__ == '__main__':
    entries = json.loads((ROOT/'scripts/assets.json').read_text())
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(install,entries.items()))
