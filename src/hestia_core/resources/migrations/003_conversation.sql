-- Only submitted exchanges. Bounded transcript and usage records expire separately.
CREATE TABLE turns (
    principal TEXT NOT NULL,
    request_id TEXT NOT NULL,
    received INTEGER NOT NULL,
    body TEXT NOT NULL CHECK(json_valid(body) AND json_extract(body,'$.request_id') IS request_id),
    PRIMARY KEY (principal, request_id),
    FOREIGN KEY (principal, request_id) REFERENCES commands(principal,request_id)
) STRICT;

CREATE TABLE model_attempts (
    principal TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    number INTEGER NOT NULL,
    body TEXT NOT NULL CHECK(json_valid(body) AND json_extract(body,'$.attempt_id') IS attempt_id
        AND json_extract(body,'$.request_id') IS request_id AND json_extract(body,'$.number') IS number),
    PRIMARY KEY (principal,attempt_id),
    UNIQUE (principal,request_id,number),
    FOREIGN KEY (principal,request_id) REFERENCES commands(principal,request_id)
) STRICT;
PRAGMA user_version = 3;
