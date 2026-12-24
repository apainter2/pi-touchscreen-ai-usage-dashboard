-- All times are UTC epoch milliseconds. An empty model means unknown.

CREATE TABLE usage_event (
    source          TEXT    NOT NULL,
    session_hash    TEXT    NOT NULL,
    counter_epoch   INTEGER NOT NULL,
    sequence        INTEGER NOT NULL,
    model           TEXT    NOT NULL,
    category        TEXT    NOT NULL,
    provider        TEXT    NOT NULL,
    tokens          INTEGER NOT NULL CHECK (tokens >= 0),
    cost_micro_usd  INTEGER CHECK (cost_micro_usd >= 0),
    uncounted       INTEGER NOT NULL CHECK (uncounted IN (0, 1)),
    observed_at_ms  INTEGER NOT NULL,
    ingested_at_ms  INTEGER NOT NULL,
    PRIMARY KEY (source, session_hash, counter_epoch, sequence, model, category)
);

CREATE INDEX usage_event_time ON usage_event (observed_at_ms);

CREATE TABLE counter_checkpoint (
    source          TEXT    NOT NULL,
    session_hash    TEXT    NOT NULL,
    model           TEXT    NOT NULL,
    category        TEXT    NOT NULL,
    provider        TEXT    NOT NULL,
    epoch_ms        INTEGER,
    generation      INTEGER NOT NULL,
    sequence        INTEGER NOT NULL,
    value           INTEGER NOT NULL CHECK (value >= 0),
    cost_micro_usd  INTEGER CHECK (cost_micro_usd >= 0),
    observed_at_ms  INTEGER NOT NULL,
    PRIMARY KEY (source, session_hash, model, category)
);

CREATE TABLE quota_observation (
    source          TEXT    NOT NULL,
    provider        TEXT    NOT NULL,
    limit_id        TEXT    NOT NULL,
    observed_at_ms  INTEGER NOT NULL,
    percent_used    REAL    NOT NULL CHECK (percent_used BETWEEN 0 AND 100),
    window_seconds  INTEGER,
    resets_at_ms    INTEGER,
    plan            TEXT,
    ingested_at_ms  INTEGER NOT NULL,
    PRIMARY KEY (source, provider, limit_id, observed_at_ms)
);

CREATE TABLE gateway_request (
    gateway_id        TEXT    NOT NULL,
    scope_type        TEXT    NOT NULL,
    scope_id          TEXT    NOT NULL,
    request_id        TEXT    NOT NULL,
    observed_at_ms    INTEGER NOT NULL,
    model             TEXT    NOT NULL,
    prompt_tokens     INTEGER CHECK (prompt_tokens >= 0),
    completion_tokens INTEGER CHECK (completion_tokens >= 0),
    total_tokens      INTEGER CHECK (total_tokens >= 0),
    spend_usd         TEXT,
    ingested_at_ms    INTEGER NOT NULL,
    PRIMARY KEY (gateway_id, scope_type, scope_id, request_id)
);

CREATE INDEX gateway_request_time ON gateway_request (observed_at_ms);

CREATE TABLE coverage (
    source             TEXT    NOT NULL,
    start_ms           INTEGER NOT NULL,
    provider           TEXT    NOT NULL,
    last_heartbeat_ms  INTEGER NOT NULL CHECK (last_heartbeat_ms >= start_ms),
    PRIMARY KEY (source, start_ms)
);

CREATE TABLE manual_value (
    provider       TEXT    NOT NULL,
    field          TEXT    NOT NULL,
    value          TEXT    NOT NULL,
    updated_at_ms  INTEGER NOT NULL,
    PRIMARY KEY (provider, field)
);

CREATE TABLE setting (
    name           TEXT    NOT NULL PRIMARY KEY,
    value          TEXT    NOT NULL,
    updated_at_ms  INTEGER NOT NULL
);
