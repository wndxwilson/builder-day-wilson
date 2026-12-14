SELECT pg_advisory_xact_lock(16473821);

CREATE TABLE IF NOT EXISTS brickshift_web.transaction_log (
    id BIGSERIAL PRIMARY KEY,
    episode TEXT NOT NULL,
    operator BIGINT NOT NULL REFERENCES brickshift_web.operators (id),
    created TIMESTAMPTZ NOT NULL DEFAULT now(),
    event TEXT NOT NULL,
    artifact TEXT
);
CREATE INDEX IF NOT EXISTS transaction_log_episode ON brickshift_web.transaction_log (episode, id);

ALTER TABLE brickshift_web.transaction_log ENABLE ROW LEVEL SECURITY;
