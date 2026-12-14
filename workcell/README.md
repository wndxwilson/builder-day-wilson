# Brickshift

The hosted app needs `SUPABASE_DB_URL`, `SUPABASE_URL`, and `SUPABASE_SECRET_KEY`,
plus a private Supabase Storage bucket named `recordings`. The health check verifies
database and bucket access. Configure rate limiting at the hosting edge when running
multiple workers or instances; the built-in request limits apply per process.

For LeRobot export, install `requirements-export.txt` in a separate environment,
then run `python -m scripts.export OUTPUT --format lerobot` from this directory.
Raw ZIP export uses the regular requirements.

Set `BRICKSHIFT_TEST_DATABASE` to a disposable PostgreSQL database to run the full
test suite with `python -m unittest discover -s tests -v`. Do not use production.
To test real storage too, also set `BRICKSHIFT_TEST_STORAGE_URL` and
`BRICKSHIFT_TEST_STORAGE_KEY` for a disposable Supabase project with a private
`recordings` bucket. The test creates and deletes its own recording and account.

The server retries cleanup of incomplete recordings after one hour. A database
lock prevents cleanup from deleting recordings while another server saves them.
