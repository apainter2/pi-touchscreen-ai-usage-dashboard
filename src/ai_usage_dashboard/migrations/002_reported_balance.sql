-- Keep a value reported by a collector apart from one entered by hand.

CREATE TABLE manual_value_new (
    provider       TEXT    NOT NULL,
    field          TEXT    NOT NULL,
    origin         TEXT    NOT NULL CHECK (origin IN ('manual', 'reported')),
    value          TEXT    NOT NULL,
    updated_at_ms  INTEGER NOT NULL,
    PRIMARY KEY (provider, field, origin)
);

INSERT INTO manual_value_new (provider, field, origin, value, updated_at_ms)
SELECT provider, field, 'manual', value, updated_at_ms FROM manual_value;

DROP TABLE manual_value;

ALTER TABLE manual_value_new RENAME TO manual_value;
