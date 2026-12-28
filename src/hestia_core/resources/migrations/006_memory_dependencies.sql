CREATE TABLE memory_dependencies (
    principal TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 1 AND 2147483647),
    source_id TEXT,
    source_revision INTEGER CHECK (source_revision IS NULL OR source_revision > 0),
    active INTEGER NOT NULL CHECK (active IN (0,1)),
    CHECK ((active=1 AND source_id IS NOT NULL AND source_revision IS NOT NULL)
        OR (active=0 AND source_id IS NULL AND source_revision IS NULL)),
    PRIMARY KEY (principal,memory_id),
    FOREIGN KEY (principal,memory_id) REFERENCES memory_items(principal,memory_id)
) STRICT;

CREATE INDEX active_memory_dependencies ON memory_dependencies(principal,source_id)
    WHERE active=1;

CREATE TABLE memory_source_fences (
    principal TEXT NOT NULL,
    source_id TEXT NOT NULL,
    blocked_at INTEGER NOT NULL,
    PRIMARY KEY (principal,source_id)
) STRICT;

CREATE TABLE memory_revision_fences (
    principal TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 2 AND 2147483647),
    deleted INTEGER NOT NULL CHECK (deleted IN (0,1)),
    changed_at INTEGER NOT NULL,
    PRIMARY KEY (principal,memory_id),
    FOREIGN KEY (principal,memory_id) REFERENCES memory_items(principal,memory_id)
) STRICT;

CREATE TABLE memory_capture_settings (
    principal TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
    changed_at INTEGER NOT NULL
) STRICT;

INSERT INTO memory_dependencies(principal,memory_id,revision,source_id,source_revision,active)
SELECT principal,memory_id,revision,json_extract(body,'$.fact_source'),1,1
FROM memory_items WHERE body IS NOT NULL;

-- A v5 tombstone still has a revision. Publish it in the first manifest,
-- before any reopen, without reconstructing the erased source.
INSERT INTO memory_dependencies(principal,memory_id,revision,source_id,source_revision,active)
SELECT principal,memory_id,revision,NULL,NULL,0 FROM memory_items WHERE body IS NULL;

INSERT INTO memory_revision_fences(principal,memory_id,revision,deleted,changed_at)
SELECT principal,memory_id,revision,1,changed_at FROM memory_items WHERE body IS NULL;

PRAGMA user_version = 6;
