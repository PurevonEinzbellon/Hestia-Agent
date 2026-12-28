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
from hestia_core.domain.handoff import Handoff
from hestia_core.domain.memory import Memory, fact_key
from hestia_core.domain.reminder import Notice, Reminder, Schedule


class SqlLedger:
    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self.memory_revocations_changed = False

    def memory(self, key: Key) -> Memory | None:
        row = self._db.execute(
            "SELECT body FROM memory_items WHERE principal=? AND memory_id=? AND body IS NOT NULL",
            (key.principal, key.request_id),
        ).fetchone()
        return Memory(**json.loads(row[0])) if row else None

    def memories(self, principal: str, offset: int, limit: int) -> list[Memory]:
        return [
            Memory(**json.loads(row[0]))
            for row in self._db.execute(
                """SELECT body FROM memory_items WHERE principal=? AND body IS NOT NULL
                   ORDER BY rowid DESC LIMIT ? OFFSET ?""",
                (principal, limit, offset),
            )
        ]

    def matching_memory(self, principal: str, fact: str, *, unique: bool = True) -> Memory | None:
        key = fact_key(fact)
        match = None
        for saved, memory_id in self._db.execute(
            """SELECT json_extract(body,'$.fact'), memory_id FROM memory_items
               WHERE principal=? AND body IS NOT NULL ORDER BY rowid DESC""",
            (principal,),
        ):
            if fact_key(saved) == key:
                if match is not None:
                    # Pre-fix profiles may contain both an explicit and an
                    # automatic record. Never choose a write target by rowid.
                    raise ValueError("duplicate_memory")
                match = self.memory(Key(principal, memory_id))
                if not unique:
                    break
        return match

    def memory_capture_enabled(self, principal: str) -> bool:
        row = self._db.execute(
            "SELECT enabled FROM memory_capture_settings WHERE principal=?", (principal,)
        ).fetchone()
        return bool(row[0]) if row else True

    def set_memory_capture_enabled(self, principal: str, enabled: bool, now: int) -> None:
        self._db.execute(
            """INSERT INTO memory_capture_settings VALUES(?,?,?)
               ON CONFLICT(principal) DO UPDATE SET enabled=excluded.enabled,changed_at=excluded.changed_at""",
            (principal, int(enabled), now),
        )

    def put_derived_memory(
        self, principal: str, item: Memory, source_id: str, source_revision: int
    ) -> None:
        if (
            source_revision != 1
            or item.fact_source != source_id
            or self.entry(Key(principal, source_id)) is None
            or self._db.execute(
                "SELECT 1 FROM memory_source_fences WHERE principal=? AND source_id=?",
                (principal, source_id),
            ).fetchone()
        ):
            raise ValueError("stale_revision")
        self.put_memory(principal, item)

    def put_memory(self, principal: str, item: Memory) -> None:
        body = json.dumps(asdict(item), ensure_ascii=False)
        if item.revision == 1:
            if self._db.execute(
                "SELECT 1 FROM memory_source_fences WHERE principal=? AND source_id=?",
                (principal, item.fact_source),
            ).fetchone():
                raise ValueError("stale_revision")
            self._db.execute(
                "INSERT INTO memory_items VALUES (?,?,?,?,?)",
                (principal, item.memory_id, 1, item.changed_at, body),
            )
            self._db.execute(
                "INSERT INTO memory_dependencies VALUES (?,?,?,?,?,1)",
                (principal, item.memory_id, item.revision, item.fact_source, 1),
            )
        else:
            dependency = self._db.execute(
                """SELECT revision,source_id,source_revision,active FROM memory_dependencies
                   WHERE principal=? AND memory_id=?""",
                (principal, item.memory_id),
            ).fetchone()
            if not dependency or dependency[0] != item.revision - 1 or not dependency[3]:
                raise ValueError("stale_revision")
            source = item.fact_source
            reaffirmed = False
            if source != dependency[1]:
                if (
                    self.entry(Key(principal, source)) is None
                    or self._db.execute(
                        "SELECT 1 FROM memory_source_fences WHERE principal=? AND source_id=?",
                        (principal, source),
                    ).fetchone()
                ):
                    raise ValueError("stale_revision")
                prior = self.memory(Key(principal, item.memory_id))
                if prior is None:
                    raise ValueError("incomplete_dependency")
                # Confirming the same experience changes this item's support,
                # not the truth of separate facts from the original statement.
                reaffirmed = (
                    prior.reason == "experience"
                    and item.reason == "explicit"
                    and fact_key(prior.fact) == fact_key(item.fact)
                )
            self._revise(principal, item.memory_id, item.revision - 1, item.changed_at, body)
            changed = self._db.execute(
                """UPDATE memory_dependencies SET revision=?,source_id=?,source_revision=1,active=1
                   WHERE principal=? AND memory_id=? AND revision=? AND active=1""",
                (item.revision, source, principal, item.memory_id, item.revision - 1),
            )
            if changed.rowcount != 1:
                raise ValueError("incomplete_dependency")
            self._fence_revision(principal, item.memory_id, item.revision, False, item.changed_at)
            if source != dependency[1] and not reaffirmed:
                # Move the corrected item first; only the old source is withdrawn.
                self.apply_source_fence(principal, str(dependency[1]), item.changed_at)

    def memory_family(self, principal: str, source_id: str) -> tuple[tuple[str, int], ...]:
        return tuple(
            (row[0], row[1])
            for row in self._db.execute(
                """SELECT memory_id,revision FROM memory_dependencies
                   WHERE principal=? AND source_id=? AND active=1 ORDER BY memory_id""",
                (principal, source_id),
            )
        )

    def erase_memory(self, principal: str, item: Memory, now: int) -> None:
        dependency = self._db.execute(
            """SELECT revision,source_id,active FROM memory_dependencies
               WHERE principal=? AND memory_id=?""",
            (principal, item.memory_id),
        ).fetchone()
        if (
            not dependency
            or dependency[0] != item.revision
            or dependency[1] != item.fact_source
            or not dependency[2]
        ):
            raise ValueError("stale_revision")
        self.apply_source_fence(principal, item.fact_source, now)

    def apply_source_fence(self, principal: str, source_id: str, at: int) -> None:
        """Invalidate all remaining dependents in the same live or recovery transaction."""
        if not source_id:
            raise ValueError("incomplete_dependency")
        self._db.execute(
            "INSERT INTO memory_source_fences VALUES (?,?,?) ON CONFLICT DO NOTHING",
            (principal, source_id, at),
        )
        self.memory_revocations_changed = True
        for memory_id, revision in self.memory_family(principal, source_id):
            item = self._db.execute(
                """SELECT changed_at FROM memory_items
                   WHERE principal=? AND memory_id=? AND revision=? AND body IS NOT NULL""",
                (principal, memory_id, revision),
            ).fetchone()
            if not item or revision >= 2147483647:
                raise RuntimeError("incomplete_memory")
            changed_at = max(at, item[0])
            self._revise(principal, memory_id, revision, changed_at, None)
            changed = self._db.execute(
                """UPDATE memory_dependencies SET revision=?,source_id=NULL,source_revision=NULL,active=0
                   WHERE principal=? AND memory_id=? AND revision=? AND active=1""",
                (revision + 1, principal, memory_id, revision),
            )
            if changed.rowcount != 1:
                raise RuntimeError("incomplete_memory")
            self._fence_revision(principal, memory_id, revision + 1, True, changed_at)

    def _fence_revision(
        self, principal: str, memory_id: str, revision: int, deleted: bool, at: int
    ) -> None:
        self._db.execute(
            """INSERT INTO memory_revision_fences VALUES (?,?,?,?,?)
               ON CONFLICT(principal,memory_id) DO UPDATE SET
                 revision=MAX(memory_revision_fences.revision,excluded.revision),
                 deleted=MAX(memory_revision_fences.deleted,excluded.deleted),
                 changed_at=MAX(memory_revision_fences.changed_at,excluded.changed_at)""",
            (principal, memory_id, revision, int(deleted), at),
        )
        self.memory_revocations_changed = True

    def _revise(
        self, principal: str, target: str, expected: int, now: int, body: str | None
    ) -> None:
        result = self._db.execute(
            """UPDATE memory_items SET revision=revision+1,changed_at=?,body=?
               WHERE principal=? AND memory_id=? AND revision=? AND body IS NOT NULL""",
            (now, body, principal, target, expected),
        )
        if result.rowcount != 1:
            raise ValueError("stale_revision")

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
        revision = int(fields.get("revision", 1))
        fields.setdefault("control_version", revision)
        if "handoff" not in fields:
            fields["handoff"] = Handoff(
                task_revision=revision,
                control_version=int(fields["control_version"]),
            )
        elif isinstance(fields["handoff"], dict):
            fields["handoff"] = Handoff(**fields["handoff"])
        else:
            raise RuntimeError("incomplete_handoff")
        task = Reminder(**fields)
        evidence = task.handoff
        if (
            type(task.revision) is not int
            or type(task.control_version) is not int
            or not evidence.task_revision <= task.revision <= 2147483647
            or not evidence.control_version <= task.control_version <= 2147483647
            or (
                evidence.owner == "mac"
                and (evidence.task_revision, evidence.control_version)
                != (task.revision, task.control_version)
            )
        ):
            raise RuntimeError("incomplete_handoff")
        if row["wake"] != task.wake:
            raise RuntimeError("incomplete_schedule")
        return task

    def reminder(self, key: Key) -> Reminder | None:
        row = self._db.execute(
            "SELECT * FROM reminders WHERE principal=? AND target=?",
            (key.principal, key.request_id),
        ).fetchone()
        return self._read(row) if row else None

    def soonest(self, principal: str, *, mac_owned: bool = False) -> Reminder | None:
        if mac_owned:
            row = self._db.execute(
                """SELECT * FROM reminders WHERE principal=? AND wake IS NOT NULL AND
                   (json_type(body,'$.handoff') IS NULL OR
                    json_extract(body,'$.handoff.phase')='mac_owned')
                   ORDER BY wake LIMIT 1""",
                (principal,),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT * FROM reminders WHERE principal=? AND wake IS NOT NULL ORDER BY wake LIMIT 1",
                (principal,),
            ).fetchone()
        return self._read(row) if row else None

    def has_unknown_notice(self, key: Key) -> bool:
        return bool(
            self._db.execute(
                """SELECT 1 FROM notices WHERE principal=? AND target=? AND result='unknown' LIMIT 1""",
                (key.principal, key.request_id),
            ).fetchone()
        )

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
