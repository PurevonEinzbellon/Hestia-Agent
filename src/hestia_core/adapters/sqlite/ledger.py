"""SQL operations scoped to the writer's current transaction."""

import json
import sqlite3
from datetime import UTC, datetime

from hestia_core.application.ports import Entry
from hestia_core.domain.control import (
    Block,
    Command,
    Delivery,
    Intent,
    Key,
    Message,
    Session,
    timestamp,
)


class SqlLedger:
    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def is_revoked(self, session: Session) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM revoked WHERE principal=? AND session_id=?",
                (session.principal, session.session_id),
            ).fetchone()
            is not None
        )

    def revoke(self, session: Session) -> None:
        self._db.execute(
            "INSERT INTO revoked VALUES (?,?) ON CONFLICT DO NOTHING",
            (session.principal, session.session_id),
        )

    def entry(self, key: Key) -> Entry | None:
        row = self._db.execute(
            "SELECT digest, session_id, expires_at, receipts FROM commands "
            "WHERE principal=? AND request_id=?",
            (key.principal, key.request_id),
        ).fetchone()
        if not row:
            return None
        source = Session(
            key.principal, row["session_id"], datetime.fromisoformat(row["expires_at"])
        )
        return Entry(row["digest"], source, tuple(json.loads(row["receipts"])))

    def remember(self, session: Session, command: Command, now: datetime) -> None:
        self._db.execute(
            """INSERT INTO commands
               (principal, request_id, kind, digest, session_id, expires_at,
                occurred_at, original_offset, received_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                session.principal,
                command.request_id,
                command.kind,
                command.digest,
                session.session_id,
                session.expires_at.astimezone(UTC).isoformat(),
                timestamp(command.occurred_at),
                command.occurred_at.strftime("%z"),
                timestamp(now),
            ),
        )

    def save_receipts(self, key: Key, receipts: tuple[Message, ...]) -> None:
        self._db.execute(
            "UPDATE commands SET receipts=? WHERE principal=? AND request_id=?",
            (json.dumps(receipts), key.principal, key.request_id),
        )

    def blocks(self, key: Key) -> tuple[Block, ...]:
        rows = self._db.execute(
            "SELECT epoch, selected FROM controls WHERE principal=? AND target=? ORDER BY epoch",
            (key.principal, key.request_id),
        )
        return tuple(Block(*row) for row in rows)

    def restrict(self, key: Key, control_id: str, block: Block) -> None:
        self._db.execute(
            "INSERT INTO controls (principal, control_id, target, selected, epoch) VALUES (?,?,?,?,?)",
            (key.principal, control_id, key.request_id, block.selected, block.epoch),
        )
        self._db.execute(
            """UPDATE intents SET epoch=?, state=CASE WHEN state='pending' THEN 'cancelled' ELSE state END
               WHERE principal=? AND request_id=? AND (? IS NULL OR intent_id=?)""",
            (block.epoch, key.principal, key.request_id, block.selected, block.selected),
        )

    def add(self, key: Key, intent: Intent) -> None:
        self._db.execute(
            """INSERT INTO intents
               (principal, request_id, intent_id, state, epoch, task_id, instance_id, operation_id)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                key.principal,
                key.request_id,
                intent.intent_id,
                intent.state,
                intent.control_epoch,
                intent.task_id,
                intent.instance_id,
                intent.operation_id,
            ),
        )

    def snapshot(self, key: Key) -> tuple[Intent, ...]:
        rows = self._db.execute(
            "SELECT * FROM intents WHERE principal=? AND request_id=? ORDER BY rowid",
            (key.principal, key.request_id),
        )
        intents = []
        for row in rows:
            effect = row["completion"] or row["unknown_receipt"]
            delivery = None
            if row["attempt_id"]:
                delivery = Delivery(
                    key,
                    row["intent_id"],
                    row["instance_id"],
                    row["operation_id"],
                    row["attempt_id"],
                )
            intents.append(
                Intent(
                    row["intent_id"],
                    row["state"],
                    row["epoch"],
                    row["task_id"],
                    row["instance_id"],
                    row["operation_id"],
                    delivery,
                    json.loads(effect) if effect else None,
                )
            )
        return tuple(intents)

    def reserve(self, delivery: Delivery, receipt: Message) -> None:
        result = self._db.execute(
            """UPDATE intents SET state='submitted', attempt_id=?, unknown_receipt=?
               WHERE operation_id=? AND state='pending'""",
            (delivery.attempt_id, json.dumps(receipt), delivery.operation_id),
        )
        if result.rowcount != 1:
            raise RuntimeError("invalid_claim")

    def complete(self, delivery: Delivery, receipt: Message) -> None:
        result = self._db.execute(
            """UPDATE intents SET completion=?
               WHERE operation_id=? AND attempt_id=? AND completion IS NULL""",
            (json.dumps(receipt), delivery.operation_id, delivery.attempt_id),
        )
        if result.rowcount != 1:
            raise RuntimeError("invalid_receipt")
