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
