# Brickshift website

[Deploy the website on Render](https://render.com/deploy?repo=https://github.com/wndxwilson/builder-day-wilson)

The blueprint at the repository root provisions a Singapore web service and a private PostgreSQL database. Review and approve it in your own Render workspace. When deployment completes, open the HTTPS address shown for **brickshift-playroom**. Every visitor uses the same leaderboard. The blueprint selects free instances. Render's free database currently expires after 30 days, so export the event data or move to a longer-lived database before expiry.

## How it runs

FastAPI serves the playroom, leaderboard, account endpoints and WebSocket at the same origin. Three.js draws the robot. Native MuJoCo runs on the host and verifies the placement. Operators have independent worlds. WebSocket controls fall back to the idempotent HTTP step endpoint. Both transports record exactly the accepted actions. Players can use a keyboard and mouse or the on-screen touch controls.

The service keeps in-progress worlds in one Uvicorn process. Three active worlds are enabled on the free instance. Completed episodes, scores and accounts persist in PostgreSQL when the web process restarts. Recordings contain 25 Hz numerical trajectories. Signing in does not transfer accounts from a separate local installation.

## Database and host settings

The blueprint supplies DATABASE_URL through Render's private database connection. Another PostgreSQL host, including Supabase, can supply this variable instead. The role needs permission to create the dedicated brickshift_web schema, tables, and indexes. Keep the database connection string in server environment variables. The schema is intended for the application server only. Account login uses secure, HTTP-only cookies over HTTPS.

For another container host, build the Dockerfile in this directory and supply DATABASE_URL and PORT. Send both HTTPS and WebSocket upgrades through the same reverse proxy. Keep one worker per instance. The health path is /healthz.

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
