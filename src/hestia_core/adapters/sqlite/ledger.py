"""SQL operations scoped to the writer's current transaction."""

import json
import sqlite3
from dataclasses import asdict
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
from hestia_core.domain.conversation import Attempt, Part, Turn, Usage
from hestia_core.domain.reminder import Notice, Reminder, Schedule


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

    def held(self) -> bool:
        return bool(self._db.execute("SELECT hold FROM service").fetchone()[0])

    def hold(self, value: bool) -> None:
        self._db.execute("UPDATE service SET hold=?", (value,))

    def put(self, principal: str, reminder: Reminder) -> None:
        self._db.execute(
            """INSERT INTO reminders VALUES(?,?,?,?)
            ON CONFLICT(principal,target) DO UPDATE SET body=excluded.body,wake=excluded.wake""",
            (principal, reminder.target, json.dumps(asdict(reminder)), reminder.wake),
        )

    @staticmethod
    def _read(row: sqlite3.Row) -> Reminder:
        fields = json.loads(row["body"])
        if fields["schedule"] is not None:
            fields["schedule"] = Schedule(**fields["schedule"])
        task = Reminder(**fields)
        if row["wake"] != task.wake:
            raise RuntimeError("incomplete_schedule")
        return task

    def reminder(self, key: Key) -> Reminder | None:
        row = self._db.execute(
            "SELECT * FROM reminders WHERE principal=? AND target=?",
            (key.principal, key.request_id),
        ).fetchone()
        return self._read(row) if row else None

    def soonest(self, principal: str) -> Reminder | None:
        row = self._db.execute(
            "SELECT * FROM reminders WHERE principal=? AND wake IS NOT NULL ORDER BY wake LIMIT 1",
            (principal,),
        ).fetchone()
        return self._read(row) if row else None

    def tasks(self, principal: str, offset: int) -> list[Reminder]:
        return [
            self._read(row)
            for row in self._db.execute(
                "SELECT * FROM reminders WHERE principal=? ORDER BY rowid DESC LIMIT 50 OFFSET ?",
                (principal, offset),
            )
        ]

    def record(self, principal: str, notice: Notice) -> None:
        self._db.execute(
            """INSERT INTO notices VALUES(:principal,:target,:stage,:operation,:attempt,
            :revision,:submitted,:result,:observed)""",
            dict(principal=principal, **asdict(notice)),
        )

    def notices(self, key: Key) -> list[Notice]:
        return [
            Notice(*row)
            for row in self._db.execute(
                """SELECT target,stage,operation,attempt,revision,submitted,result,observed
            FROM notices WHERE principal=? AND target=? ORDER BY rowid DESC LIMIT 12""",
                (key.principal, key.request_id),
            )
        ]

    def observe(self, principal: str, operation: str, result: str, at: int) -> bool:
        return (
            self._db.execute(
                """UPDATE notices SET result=?,observed=? WHERE principal=? AND operation=?
            AND (result='unknown' OR (result='system' AND ?='visible'))""",
                (result, at, principal, operation, result),
            ).rowcount
            == 1
        )

    def candidates(self, principal: str, text: str, target: str | None) -> list[Reminder]:
        # Never infer uniqueness from the single page presently visible in the UI.
        return [
            self._read(row)
            for row in self._db.execute(
                """SELECT * FROM reminders WHERE principal=? AND
               (target=? OR instr(?, json_extract(body,'$.title'))>0)""",
                (principal, target, text),
            )
        ]

    @staticmethod
    def _turn(body: str) -> Turn:
        fields = json.loads(body)
        fields["parts"] = tuple(Part(**p) for p in fields["parts"])
        return Turn(**fields)

    def turn(self, key: Key) -> Turn | None:
        row = self._db.execute(
            "SELECT body FROM turns WHERE principal=? AND request_id=?",
            (key.principal, key.request_id),
        ).fetchone()
        return self._turn(row[0]) if row else None

    def recent(self, principal: str) -> list[Turn]:
        return [
            self._turn(row[0])
            for row in self._db.execute(
                "SELECT body FROM turns WHERE principal=? ORDER BY rowid DESC LIMIT 50",
                (principal,),
            )
        ]

    def save_turn(self, principal: str, turn: Turn) -> None:
        self._db.execute(
            """INSERT INTO turns VALUES (?,?,?,?)
            ON CONFLICT(principal,request_id) DO UPDATE SET body=excluded.body""",
            (
                principal,
                turn.request_id,
                turn.received,
                json.dumps(asdict(turn), ensure_ascii=False),
            ),
        )

    def prune(self, principal: str, before: int) -> None:
        self._db.execute(
            """DELETE FROM turns WHERE principal=? AND
            (received<=? OR rowid NOT IN (SELECT rowid FROM turns WHERE principal=? ORDER BY rowid DESC LIMIT 50))""",
            (principal, before, principal),
        )

    @staticmethod
    def _attempt(body: str) -> Attempt:
        fields = json.loads(body)
        if fields["usage"] is not None:
            fields["usage"] = Usage(**fields["usage"])
        return Attempt(**fields)

    def attempt(self, key: Key) -> Attempt | None:
        row = self._db.execute(
            "SELECT body FROM model_attempts WHERE principal=? AND attempt_id=?",
            (key.principal, key.request_id),
        ).fetchone()
        return self._attempt(row[0]) if row else None

    def save_attempt(self, principal: str, attempt: Attempt) -> None:
        self._db.execute(
            """INSERT INTO model_attempts VALUES (?,?,?,?,?)
            ON CONFLICT(principal,attempt_id) DO UPDATE SET body=excluded.body""",
            (
                principal,
                attempt.attempt_id,
                attempt.request_id,
                attempt.number,
                json.dumps(asdict(attempt)),
            ),
        )

    def usage(self, principal: str, offset: int) -> list[Attempt]:
        return [
            self._attempt(row[0])
            for row in self._db.execute(
                "SELECT body FROM model_attempts WHERE principal=? ORDER BY rowid DESC LIMIT 30 OFFSET ?",
                (principal, offset),
            )
        ]
