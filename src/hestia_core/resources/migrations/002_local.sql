-- The schedule row is also the recoverable queue. No ephemeral subscription is authoritative.
CREATE TABLE reminders (
    principal TEXT NOT NULL,
    target TEXT NOT NULL,
    body TEXT NOT NULL CHECK(json_valid(body) AND json_extract(body,'$.target') IS target),
    wake INTEGER,
    PRIMARY KEY (principal, target),
    FOREIGN KEY (principal, target) REFERENCES commands(principal, request_id)
) STRICT;
CREATE INDEX next_due ON reminders(principal, wake) WHERE wake IS NOT NULL;

CREATE TABLE notices (
    principal TEXT NOT NULL,
    target TEXT NOT NULL,
    stage TEXT NOT NULL,
    operation TEXT PRIMARY KEY,
    attempt TEXT UNIQUE NOT NULL,
    revision INTEGER NOT NULL,
    submitted INTEGER NOT NULL,
    result TEXT NOT NULL CHECK(result IN ('unknown','system','visible','failed','denied','unavailable','expired')),
    observed INTEGER,
    UNIQUE(principal, target, stage),
    FOREIGN KEY (principal, target) REFERENCES reminders(principal, target)
) STRICT;

CREATE TABLE service (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    hold INTEGER NOT NULL CHECK(hold IN (0,1)),
    checkpoint TEXT NOT NULL
) STRICT;
INSERT INTO service VALUES(1,0,lower(hex(randomblob(16))));
PRAGMA user_version = 2;
