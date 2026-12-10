SELECT pg_advisory_xact_lock(16473821);

CREATE SCHEMA IF NOT EXISTS brickshift_web;
REVOKE ALL ON SCHEMA brickshift_web FROM PUBLIC;

CREATE TABLE IF NOT EXISTS brickshift_web.operators (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    salt BYTEA NOT NULL,
    digest BYTEA NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS operators_lower_name ON brickshift_web.operators (lower(name));

CREATE TABLE IF NOT EXISTS brickshift_web.sessions (
    token TEXT PRIMARY KEY,
    operator BIGINT NOT NULL REFERENCES brickshift_web.operators (id),
    expires BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS brickshift_web.episodes (
    id TEXT PRIMARY KEY,
    operator BIGINT NOT NULL REFERENCES brickshift_web.operators (id),
    created BIGINT NOT NULL,
    frames INTEGER NOT NULL,
    payload BYTEA NOT NULL,
    ordinal BIGSERIAL NOT NULL
);
CREATE INDEX IF NOT EXISTS episodes_operator ON brickshift_web.episodes (operator);
