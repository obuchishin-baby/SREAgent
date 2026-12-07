CREATE TABLE IF NOT EXISTS runs (
    run_id text PRIMARY KEY,
    idempotency_key text UNIQUE,
    request jsonb NOT NULL,
    config jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    execution_id text,
    lease_expires_at timestamptz,
    report jsonb,
    raw_candidate jsonb,
    stop_reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    finished_at timestamptz,
    CHECK ((status = 'running') = (lease_expires_at IS NOT NULL)),
    CHECK ((status IN ('completed', 'failed')) = (finished_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS runs_queued_idx ON runs (created_at, run_id)
    WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS runs_expiring_idx ON runs (lease_expires_at, run_id)
    WHERE status = 'running';

CREATE TABLE IF NOT EXISTS run_events (
    run_id text NOT NULL REFERENCES runs (run_id),
    seq bigint NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS run_evidence (
    run_id text NOT NULL,
    evidence_id text NOT NULL,
    event_seq bigint NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, evidence_id),
    FOREIGN KEY (run_id, event_seq) REFERENCES run_events (run_id, seq)
);
