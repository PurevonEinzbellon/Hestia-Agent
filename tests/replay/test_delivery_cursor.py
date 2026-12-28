"""D-03: transport progress is not permission to apply a body. Synthetic, offline only."""

import csv
import json
import sqlite3
from contextlib import closing
from itertools import product
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parents[2] / "docs/perception/fixtures"


def classify(data: dict[str, Any]) -> str:
    if not data["trusted"]:
        return "reject_peer"
    if data["gen"] != 2:
        return "reject_generation"
    prior = data["known"].get(str(data["n"]))
    if prior is not None:
        return "duplicate" if prior == data["body"] else "isolate"
    if data["policy"] != 4:
        return "reject_scope"
    if data["body"] not in ("awake", "health_sync", "sleep_end"):
        return "unknown_schema"
    if data["expired"]:
        return "expired"
    if data["n"] != 41:
        return "gap"
    if data["late"] or data["body"] == "sleep_end":
        return "history_only"
    return "hint_only" if data["body"] == "health_sync" else "state_only"


def test_original_scenarios_and_compound_refusals() -> None:
    data = json.loads((FIXTURES / "18C-接收与睡眠判定.json").read_bytes())
    assert len(data) == 12
    for case in data:
        assert classify(case["input"]) == case["result"] == case["expected"]
    base = data[0]["input"]
    for trusted, gen, policy, expired in product((False, True), (1, 2), (3, 4), (False, True)):
        row = base | dict(trusted=trusted, gen=gen, policy=policy, expired=expired, n=43, late=True)
        result = classify(row)
        if not trusted or gen != 2:
            assert result in ("reject_peer", "reject_generation")
        elif policy < 4:
            assert result == "reject_scope"
        else:
            assert result == ("expired" if expired else "gap")
    assert classify(base | dict(expired=True, known={"41": "other"})) == "isolate"


def test_every_original_direct_and_relay_permutation() -> None:
    with (FIXTURES / "18B-双路径乱序回放.csv").open() as stream:
        samples = list(csv.DictReader(stream))
    assert len({row["arrival"] for row in samples}) == len(samples) == 120
    for row in samples:
        seen: set[int] = set()
        applied = []
        trace = []
        cursor = 40
        for packet in row["arrival"].split():
            seen.add(int(packet[:-1]))
            while cursor + 1 in seen:
                cursor += 1
                applied.append(cursor)
            trace.append(str(cursor))
        assert trace == row["cursor"].split()
        assert applied == [41, 42, 43] and cursor == int(row["settled"])
        assert len(applied) == int(row["unique_effects"])


def receive(
    db: sqlite3.Connection,
    n: int,
    event: str,
    *,
    trusted: bool = True,
    generation: int = 2,
    known_format: bool = True,
    policy: int = 4,
    expired: bool = False,
    gap_proof: bool = False,
) -> str:
    """One trusted stream. Only opaque event identifiers and terminal codes survive."""
    if not trusted or generation != 2:
        return "untrusted"
    if not known_format or policy > 4:
        return "quarantined"
    previous = db.execute("SELECT id, result FROM terminal WHERE n=?", (n,)).fetchone()
    if previous:
        return previous[1] if previous[0] == event else "conflict"
    if gap_proof:
        result = "lost_range"
    elif policy < 4:
        result = "revoked"
    elif expired:
        result = "expired"
    else:
        return "requires_data_processing"
    with db:
        db.execute("INSERT INTO terminal VALUES(?,?,?)", (n, event, result))
        while db.execute(
            "UPDATE progress SET n=n+1 WHERE n+1 IN (SELECT n FROM terminal)"
        ).rowcount:
            pass
    return result


def test_staggered_online_revocation_resend_expired_gaps_and_restart(tmp_path: Path) -> None:
    path = tmp_path / "transport.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE outbox(peer TEXT, gen INTEGER, stream TEXT, n INTEGER, id TEXT);
            CREATE TABLE terminal(n INTEGER PRIMARY KEY, id TEXT UNIQUE, result TEXT);
            CREATE TABLE progress(n INTEGER);
            INSERT INTO progress VALUES(40);
            INSERT INTO outbox VALUES('phone',2,'control',1,'revoke-4');
        """)
        # Ordinary packets time out after 6h. Neither relay receipt nor a
        # mismatched terminal receipt can clear a pending control.
        for online_hour in (0, 7, 14):
            assert db.execute("SELECT id FROM outbox").fetchone() == ("revoke-4",)
            if online_hour:
                assert receive(db, 43, "e43", expired=True) == "expired"
        assert receive(db, 43, "changed", expired=True) == "conflict"
        assert receive(db, 42, "f42", trusted=False, expired=True) == "untrusted"
        assert receive(db, 42, "f42", generation=1, expired=True) == "untrusted"
        assert receive(db, 42, "f42", known_format=False, expired=True) == "quarantined"
        assert receive(db, 42, "f42", policy=5, expired=True) == "quarantined"
        assert db.execute("SELECT n FROM progress").fetchone() == (40,)
    with closing(sqlite3.connect(path)) as db:
        assert receive(db, 41, "e41", policy=3, expired=True) == "revoked"
        assert db.execute("SELECT n FROM progress").fetchone() == (41,)
        assert receive(db, 42, "gap42", gap_proof=True, trusted=False) == "untrusted"
        assert db.execute("SELECT n FROM progress").fetchone() == (41,)
        assert receive(db, 42, "gap42", gap_proof=True) == "lost_range"
        assert db.execute("SELECT n FROM progress").fetchone() == (43,)
        assert receive(db, 43, "e43") == "expired"
        assert db.execute("SELECT result FROM terminal ORDER BY n").fetchall() == [
            ("revoked",),
            ("lost_range",),
            ("expired",),
        ]
        ack = "DELETE FROM outbox WHERE peer=? AND gen=? AND stream=? AND n=? AND id=?"
        valid = ("phone", 2, "control", 1, "revoke-4")
        with db:
            for i, stale in enumerate(("other", 1, "body", 2, "prior")):
                assert db.execute(ack, (*valid[:i], stale, *valid[i + 1 :])).rowcount == 0
            assert db.execute(ack, valid).rowcount == 1
            assert db.execute(ack, valid).rowcount == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT n FROM progress").fetchone() == (43,)
        assert db.execute("SELECT * FROM outbox").fetchall() == []
        assert [row[1] for row in db.execute("PRAGMA table_info(terminal)")] == [
            "n",
            "id",
            "result",
        ]
