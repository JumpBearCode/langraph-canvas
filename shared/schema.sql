-- What the App Service (control plane) and the Container Apps (runtime) agree on.
-- Safe to run again: every statement is IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS users (
    oid        text PRIMARY KEY,          -- Entra object id; the real identity
    alias      text NOT NULL UNIQUE,      -- url-safe handle used in /run/<alias>/<graph>
    name       text NOT NULL,
    upn        text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- One row per deployed DAG, pointing at its active version. The code itself is
-- in Blob Storage at blob_path; the runtime reads this row, then that blob.
CREATE TABLE IF NOT EXISTS graphs (
    owner_oid   text NOT NULL REFERENCES users (oid),
    name        text NOT NULL,            -- the DAG id from the canvas
    version     int  NOT NULL,
    blob_path   text NOT NULL,            -- dags/<oid>/<dag>/deployed/v0003/graph.py
    code_sha256 text NOT NULL,            -- of the blob; the runtime refuses a mismatch
    dag_sha256  text NOT NULL,
    deployed_at timestamptz NOT NULL DEFAULT now(),
    -- Cosmos _ts up to which transcripts have been handed to this graph.
    watermark   bigint NOT NULL,
    PRIMARY KEY (owner_oid, name)
);

CREATE TABLE IF NOT EXISTS schedules (
    id          bigserial PRIMARY KEY,
    owner_oid   text NOT NULL,
    graph_name  text NOT NULL,
    cron        text NOT NULL,            -- five fields: minute hour day month weekday
    timezone    text NOT NULL,            -- IANA name, e.g. America/New_York
    enabled     boolean NOT NULL DEFAULT true,
    next_run_at timestamptz NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_oid, graph_name) REFERENCES graphs (owner_oid, name) ON DELETE CASCADE
);

-- One row per batch run. This is what the Jobs page shows.
CREATE TABLE IF NOT EXISTS runs (
    id             bigserial PRIMARY KEY,
    owner_oid      text NOT NULL,
    graph_name     text NOT NULL,
    graph_version  int,                   -- filled when the run starts
    schedule_id    bigint REFERENCES schedules (id) ON DELETE SET NULL,
    trigger        text NOT NULL CHECK (trigger IN ('schedule', 'manual')),
    -- queued -> running -> succeeded | partial (some transcripts failed) | failed (the run itself broke)
    status         text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'partial', 'failed')),
    lookback_hours int,                   -- manual runs may re-read the last N hours
    queued_at      timestamptz NOT NULL DEFAULT now(),
    started_at     timestamptz,
    heartbeat_at   timestamptz,           -- refreshed while running; a stale one means the worker died
    finished_at    timestamptz,
    found          int NOT NULL DEFAULT 0,
    ok             int NOT NULL DEFAULT 0,
    failed         int NOT NULL DEFAULT 0,
    tokens_in      bigint NOT NULL DEFAULT 0,
    tokens_out     bigint NOT NULL DEFAULT 0,
    error          text,                  -- the run's error, or the first transcript error
    worker         text,                  -- Container Apps job execution that ran it
    FOREIGN KEY (owner_oid, graph_name) REFERENCES graphs (owner_oid, name) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS runs_recent ON runs (id DESC);
CREATE INDEX IF NOT EXISTS runs_open ON runs (status) WHERE status IN ('queued', 'running');

-- Transcripts a graph could not process. The next run tries them again.
CREATE TABLE IF NOT EXISTS failed_transcripts (
    owner_oid     text NOT NULL,
    graph_name    text NOT NULL,
    transcript_id text NOT NULL,
    attempts      int  NOT NULL DEFAULT 1,
    last_error    text NOT NULL,
    last_run_id   bigint,
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_oid, graph_name, transcript_id),
    FOREIGN KEY (owner_oid, graph_name) REFERENCES graphs (owner_oid, name) ON DELETE CASCADE
);
