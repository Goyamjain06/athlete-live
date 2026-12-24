-- Where the rules stopped after the last sample. Saved with the samples in one
-- transaction, so a restart or a retry can never leave the two out of step.
ALTER TABLE sessions ADD COLUMN rule_state jsonb;

-- ended_at is NULL while the alert is open. The key makes a second copy of the
-- same alert impossible.
CREATE TABLE alerts (
    device_id   text        NOT NULL,
    session_id  uuid        NOT NULL,
    start_seq   bigint      NOT NULL,
    started_at  timestamptz NOT NULL,
    ended_at    timestamptz,
    PRIMARY KEY (device_id, session_id, start_seq),
    FOREIGN KEY (device_id, session_id) REFERENCES sessions
);
