CREATE TABLE athletes (
    athlete_id  integer PRIMARY KEY,
    name        text NOT NULL
);

CREATE TABLE sessions (
    device_id   text        NOT NULL,
    session_id  uuid        NOT NULL,
    athlete_id  integer     NOT NULL REFERENCES athletes,
    simulated   boolean     NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, session_id)
);

-- NULL heart_rate or motion_g means the sensor had no usable reading. Implausible
-- heart rates inside 0-300 are kept so the signal quality rules can judge them.
CREATE TABLE samples (
    device_id    text        NOT NULL,
    session_id   uuid        NOT NULL,
    seq          bigint      NOT NULL CHECK (seq >= 0),
    recorded_at  timestamptz NOT NULL,
    received_at  timestamptz NOT NULL DEFAULT now(),
    heart_rate   smallint    CHECK (heart_rate BETWEEN 0 AND 300),
    motion_g     real        CHECK (motion_g >= 0),
    PRIMARY KEY (device_id, session_id, seq),
    FOREIGN KEY (device_id, session_id) REFERENCES sessions
);
