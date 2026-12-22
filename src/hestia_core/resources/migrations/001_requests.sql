-- Only synthetic identifiers, normalized times, payload fingerprints and bounded receipts.
CREATE TABLE commands (
    principal TEXT NOT NULL,
    request_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    digest TEXT NOT NULL,
    session_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    original_offset TEXT NOT NULL,
    received_at TEXT NOT NULL,
    receipts TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(receipts)),
    PRIMARY KEY (principal, request_id)
) STRICT;

CREATE TABLE controls (
    principal TEXT NOT NULL,
    control_id TEXT NOT NULL,
    target TEXT NOT NULL,
    selected TEXT,
    epoch INTEGER NOT NULL CHECK (epoch BETWEEN 2 AND 2147483647),
    PRIMARY KEY (principal, control_id),
    UNIQUE (principal, target, epoch),
    FOREIGN KEY (principal, control_id) REFERENCES commands(principal, request_id)
    -- Deliberately no target FK: a valid restriction may arrive before creation.
) STRICT;

CREATE TABLE revoked (
    principal TEXT NOT NULL,
    session_id TEXT NOT NULL,
    PRIMARY KEY (principal, session_id)
) STRICT;

-- A pending row is the durable local outbox. A blocked row has no task or effect.
CREATE TABLE intents (
    principal TEXT NOT NULL,
    request_id TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('blocked', 'pending', 'cancelled', 'submitted')),
    epoch INTEGER NOT NULL CHECK (epoch BETWEEN 1 AND 2147483647),
    task_id TEXT UNIQUE,
    instance_id TEXT UNIQUE,
    operation_id TEXT UNIQUE,
    attempt_id TEXT UNIQUE,
    unknown_receipt TEXT CHECK (unknown_receipt IS NULL OR json_valid(unknown_receipt)),
    completion TEXT CHECK (completion IS NULL OR json_valid(completion)),
    PRIMARY KEY (principal, request_id, intent_id),
    FOREIGN KEY (principal, request_id) REFERENCES commands(principal, request_id),
    CHECK ((state = 'blocked') = (task_id IS NULL)),
    CHECK ((state = 'blocked') = (operation_id IS NULL)),
    CHECK ((state = 'blocked') = (instance_id IS NULL)),
    CHECK ((state = 'submitted') = (attempt_id IS NOT NULL)),
    CHECK ((state = 'submitted') = (unknown_receipt IS NOT NULL)),
    CHECK (completion IS NULL OR state = 'submitted')
) STRICT;

PRAGMA user_version = 1;
