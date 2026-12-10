# Brickshift website

[Deploy the website on Render](https://render.com/deploy?repo=https://github.com/wndxwilson/builder-day-wilson)

The blueprint creates one free Docker web service in Singapore. Brickshift creates its SQLite database on first start. The free instance uses temporary storage. Accounts, scores and recordings reset when Render restarts, redeploys or spins down the service. For a competition that needs records to survive those events, mount a persistent disk and set `BRICKSHIFT_DB_PATH` to a file on that disk. [Render storage limits](https://render.com/docs/free#local-files-lost-on-redeploy)

Once the service is live, open its HTTPS address and check that `/healthz` returns `{"status":"ready"}`. Press **Start** on the simulator to begin a guest run. A successful placement adds one recording to your demos and one point to the shared leaderboard.

## How it runs

FastAPI serves the playroom, leaderboard, account endpoints and WebSocket at the same origin. Three.js draws the robot. Native MuJoCo runs on the host and verifies the placement. Operators have independent worlds. WebSocket controls fall back to the idempotent HTTP step endpoint. Both transports record exactly the accepted actions. Players can use a keyboard and mouse or the on-screen touch controls.

The service keeps in-progress worlds in one Uvicorn process. The free instance allows three active worlds. Recordings contain 25 Hz numerical trajectories.

## Database and host settings

The service, desktop launcher and exporter share the same default SQLite file, `data/brickshift.sqlite`. The Docker image uses `/app/data/brickshift.sqlite`. A new file starts an empty leaderboard. Records in a previous external database stay there.

For another container host, mount a writable volume at `/app/data` for UID 10001. Send HTTPS and WebSocket upgrades through the same reverse proxy. Keep one worker per instance and use `/healthz` for readiness.

## Export verified runs

A run earns one point after the server verifies the placement and commits the episode. Players can download their demos from **Controls**. For a competition-wide export, run the exporter on the host or pass `--database` with a SQLite backup.

```sh
python -m scripts.export brickshift-raw.zip
python -m pip install 'lerobot==0.4.4'
python -m scripts.export brickshift-lerobot --format lerobot
```

The LeRobot v3 dataset contains six joint positions and matching position commands at 25 Hz of simulation time. The first observation comes from the initial state and each later observation comes from the preceding step. The front and wrist videos reconstruct both views from the recorded poses on the export machine. For headless Linux, configure a MuJoCo OpenGL backend such as `MUJOCO_GL=egl`. Use `--state-only` if a rendering context is unavailable. The export stays local and excludes player handles and authentication data. Keep the raw backup private because it includes the public handles of contributors.

## Test

Install Python 3.12, then run the following commands from the workcell directory. Fresh checkouts download the pinned, checksum-verified SO-101 meshes and Three.js library.

```sh
python -m pip install -r requirements-web.txt httpx
python scripts/fetch_assets.py
python -m scripts.tutorial
python -m unittest discover -s tests -v
```

The tests and CI exercise pick, carry, release, score and export with temporary SQLite files.

For a local web preview, run:

```sh
COOKIE_SECURE=false uvicorn sim.asgi:app --port 8040
```

Open http://localhost:8040.

The project bundles the robot model license in sim/model/LICENSE and the Three.js license in web/THREE-LICENSE.
