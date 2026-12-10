# Brickshift on Supabase

This optional backend gives signed-in contributors private recording storage, explicit submissions, validation, and a public leaderboard. The host can run the existing SQLite game alongside it. Only verified 30 Hz runs with synchronized trajectory, front, and wrist files qualify for the contribution board. The existing 25 Hz SQLite scores remain in the game.

## Local setup

From the repository root, run `supabase start` with Docker running. First startup applies `supabase/migrations`. The local Studio, API, and database URLs are printed by the CLI. For the local API and Storage integration test, run the same commands as the [CI job](../.github/workflows/supabase-contributions.yml) against a fresh disposable stack.

## Hosted project

1. Choose the Brickshift Supabase project. Run `supabase login`, `supabase link --project-ref <ref>`, `supabase db push --dry-run`, then `supabase db push` from the repository root. This migration creates the profiles, runs, policies, functions, and two private buckets. It leaves existing SQLite records in place.
2. In Supabase Authentication → URL Configuration, set Site URL to the deployed workcell origin and add its exact `/contributions.html` URL to Redirect URLs. In Google Cloud create a Web OAuth client with `https://<ref>.supabase.co/auth/v1/callback` as an authorized redirect URI. Enable Google in Supabase Authentication → Providers and enter its client ID and secret. For local Google sign-in, configure the local Supabase callback in Google, set the two variables referenced in `config.toml`, enable that provider locally, and restart the local stack. [Google sign-in](https://supabase.com/docs/guides/auth/social-login/auth-google)
3. Set `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and the server-only `SUPABASE_SECRET_KEY` on the workcell host. Its **Controls and runs → Dataset contributions** link then opens Google sign-in, handle setup, the player's own submissions, and public standings. Only the URL and publishable key go to the browser. The server authenticates the contributor and checks that their browser session owns the completed run. [API keys](https://supabase.com/docs/guides/api/api-keys)
4. Build the renderer/validator from the repository root with `docker build -f supabase/worker/Dockerfile -t brickshift-worker .`. Set `SUPABASE_URL` and `SUPABASE_SECRET_KEY` in its deployment environment and run the image. The worker renders queued recordings and reviews newly staged files every ten seconds. A scheduler can run the image with `python supabase/worker/recordings.py process` for a single pass instead.

## Play and submit

A configured workcell records new attempts at 30 Hz. Complete a placement, open **Controls and runs → Dataset contributions**, sign in, save a unique handle, then click **Submit this recording**. The app uploads the verified numerical source to private storage before acknowledging the submission. The worker renders both cameras from the recorded pre-action poses, writes Parquet and MP4, validates the stored artifacts, and awards the point. Refresh the contributions page to see the outcome. The SQLite exporter includes local placements independently of contribution approval. For a 30 Hz local export, pass `--format lerobot --fps 30`.

## Recorder contract

The trusted simulator associates a run with a verified Supabase user ID and stable run UUID. A player must save a handle before the recorder stages their first run. On verified placement, generate the following three files from a common 30 Hz simulation clock. Keep identity fields out of the files.

| Staging artifact | Contract |
| --- | --- |
| `trajectory.parquet` | One row per control interval. Zero-based int64 `frame_index`, float32 `timestamp` in seconds, six float32 values each for `observation.state` and `action`. Pair each pre-action observation with that interval's commanded targets. |
| `front.mp4` and `handeye.mp4` | Fixed bench and wrist RGB views, 640 × 480, one decoded frame per trajectory row. Presentation times start at zero. |

The six joint channels are shoulder pan, shoulder lift, elbow flex, wrist flex, wrist roll and gripper, in radians. Keep the run's scene version and the assisted grasp setting with the dataset provenance.

```sh
python supabase/worker/recordings.py stage /path/to/verified-run \
  --owner "$CONTRIBUTOR_UUID" --run "$RUN_UUID" --scene "$SCENE_VERSION" --frames "$FRAME_COUNT"
```

The stage command validates the files, registers their SHA-256 hashes, then writes immutable objects under `brickshift-recordings/<user-uuid>/<run-uuid>/`. Retrying with identical files is safe. Files over 6 MiB use resumable Storage uploads. Mount a private persistent directory at `BRICKSHIFT_UPLOAD_CACHE` to keep upload offsets across worker container replacements. [Resumable uploads](https://supabase.com/docs/guides/storage/uploads/resumable-uploads) The included worker handles submissions from the game; a separate trusted recorder may use this command directly. Browser sign-in alone does not associate a legacy SQLite account or turn an old recording into a qualifying run.

For directly staged recordings, the player chooses **Submit run**. Submission checks ownership and complete uploads. The worker reads the stored bytes, verifies checksums, timestamps, dimensions and lengths, then accepts or rejects the run. Each accepted run earns one point. Equal counts share rank. The SQL function returns the top 50 plus the caller's own standing.

The separate private `brickshift-datasets` bucket is for completed LeRobot v3 export snapshots, including the writer-generated metadata, Parquet and MP4 shards. Staging files are per episode. A training release must be packed with the LeRobot writer and tested with its reader before publication. [LeRobot v3 format](https://huggingface.co/docs/lerobot/lerobot-dataset-v3)

## Permissions

| Actor | Access |
| --- | --- |
| Visitor | Call `brickshift_leaderboard` for public handles and aggregates. |
| Signed-in contributor | Create or rename own handle, see own run status, read own recording objects, and submit own ready runs. |
| Simulator and validation worker | Register authoritative placements, write recording objects, review pending submissions, and manage private exports. |

The SQL migration grants no client writes to recording objects or scores. Google OAuth credentials, worker scheduling, and access to a specific hosted project are deployment settings.
