-- M2: this profile now requires an independent restore witness. Older
-- single-head writers must reject it even though the table layout is unchanged.
PRAGMA user_version = 4;
