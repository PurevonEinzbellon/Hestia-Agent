-- A single live version. A NULL body is a permanent, content-free deletion fence.
CREATE TABLE memory_items (
    principal TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 1 AND 2147483647),
    changed_at INTEGER NOT NULL,
    body TEXT CHECK (body IS NULL OR (
        json_valid(body)
        AND json_extract(body,'$.memory_id') IS memory_id
        AND json_extract(body,'$.revision') IS revision
        AND json_extract(body,'$.changed_at') IS changed_at
    )),
    PRIMARY KEY (principal, memory_id)
) STRICT;
CREATE INDEX memory_page ON memory_items(principal) WHERE body IS NOT NULL;
PRAGMA user_version = 5;
