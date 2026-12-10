# Brickshift website

[Deploy the website on Render](https://render.com/deploy?repo=https://github.com/wndxwilson/builder-day-wilson)

The blueprint creates one free Docker web service in Singapore and uses your existing Supabase PostgreSQL database. In Supabase, open **Connect → Session pooler**, copy the URI for port 5432, substitute the URL-encoded database password for the placeholder, and add `sslmode=require` to the query string. Open the Render deployment link above and enter this URI in the secret field `SUPABASE_DB_URL`. For an existing service, set the secret under **Environment** before syncing the blueprint.

Once the service is live, open its HTTPS address and check that `/healthz` returns `{"status":"ready"}`. At the command portal, choose `/play` to start a guest run. A successful placement adds one recording to **My demos** and one point to the shared leaderboard.

## How it runs

FastAPI serves the playroom, leaderboard, account endpoints and WebSocket at the same origin. Three.js draws the robot. Native MuJoCo runs on the host and verifies the placement. Operators have independent worlds. WebSocket controls fall back to the idempotent HTTP step endpoint. Both transports record exactly the accepted actions. Players can use a keyboard and mouse or the on-screen touch controls.

The service keeps in-progress worlds in one Uvicorn process. Three active worlds are enabled on the free instance. Completed episodes, scores and accounts persist in PostgreSQL when the web process restarts. Recordings contain 25 Hz numerical trajectories. Signing in does not transfer accounts from a separate local installation.

## Database and host settings

The service and exporter read `SUPABASE_DB_URL`, with `DATABASE_URL` as a fallback. Use a database role that owns or can initialize the `brickshift_web` schema. At startup the service applies [the idempotent migration](supabase/migrations/20261210120000_brickshift_pipeline.sql). Keep the schema outside Supabase's exposed Data API schemas. The browser uses the existing Brickshift session cookie.

Changing the connection starts the app against the tables in the new database. Export the existing database first if it contains competition runs. Changing the connection does not copy scores, sessions or episodes.

For another container host, build the Dockerfile in this directory and supply DATABASE_URL and PORT. Send both HTTPS and WebSocket upgrades through the same reverse proxy. Keep one worker per instance. The health path is /healthz.

## Export verified runs

A run earns one point after the server verifies the placement and commits the episode. The export reads those same rows. Export on a trusted workstation or worker with the hosted database URI in its environment, or pass `--database` with an existing SQLite file.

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

For a PostgreSQL test, point BRICKSHIFT_TEST_DATABASE at an isolated test database. The suite creates test players and records there. CI runs the same pick, carry, release, score and export sequence on PostgreSQL.

For a local web preview, run:

```sh
DATABASE_URL=./data/website.sqlite COOKIE_SECURE=false uvicorn sim.asgi:app --port 8040
```

Open http://localhost:8040. The SQLite option is for single-machine testing. The hosted blueprint uses PostgreSQL.

The project bundles the robot model license in sim/model/LICENSE and the Three.js license in web/THREE-LICENSE.
