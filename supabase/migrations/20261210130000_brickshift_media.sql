CREATE TABLE IF NOT EXISTS brickshift_web.episode_files (
    episode TEXT NOT NULL REFERENCES brickshift_web.episodes (id) ON DELETE CASCADE,
    format TEXT NOT NULL CHECK (format IN ('mp4', 'parquet')),
    part INTEGER NOT NULL CHECK (part >= 0),
    payload BYTEA NOT NULL,
    PRIMARY KEY (episode, format, part)
);
