"""SQLite persistence for entity state, rules, alarms, deadlines, outbox and stream position."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from notifications.alarms import Alarm, Notification
from notifications.entity import EntityKey, EntityState
from notifications.rules import Rule

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rules (
    rule_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, enabled INTEGER NOT NULL, rule_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entity_state (
    customer_id TEXT NOT NULL, entity_id TEXT NOT NULL, kind TEXT NOT NULL, state_json TEXT NOT NULL,
    state_since TEXT, violation_first_seen TEXT, last_ts_by_type_json TEXT NOT NULL,
    PRIMARY KEY (customer_id, entity_id));
CREATE TABLE IF NOT EXISTS alarms (
    alarm_id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, owner_id TEXT NOT NULL,
    customer_id TEXT NOT NULL, entity_id TEXT NOT NULL, status TEXT NOT NULL,
    condition_at TEXT NOT NULL, opened_at TEXT NOT NULL, last_notified_at TEXT NOT NULL,
    next_reminder_at TEXT, resolved_at TEXT, resolve_reason TEXT,
    last_observed_json TEXT NOT NULL, last_observed_at TEXT, opened_observed_json TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS alarms_one_open
    ON alarms (rule_id, customer_id, entity_id) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS alarms_next_reminder ON alarms (next_reminder_at);
CREATE TABLE IF NOT EXISTS deadlines (
    rule_id TEXT NOT NULL, customer_id TEXT NOT NULL, entity_id TEXT NOT NULL, due_at TEXT NOT NULL,
    PRIMARY KEY (rule_id, customer_id, entity_id));
CREATE INDEX IF NOT EXISTS deadlines_due_at ON deadlines (due_at);
CREATE TABLE IF NOT EXISTS outbox (
    notification_id TEXT PRIMARY KEY, alarm_id TEXT NOT NULL, owner_id TEXT NOT NULL, kind TEXT NOT NULL,
    payload_json TEXT NOT NULL, condition_at TEXT NOT NULL, emitted_at TEXT NOT NULL, sent_at TEXT);
CREATE INDEX IF NOT EXISTS outbox_alarm ON outbox (alarm_id);
CREATE TABLE IF NOT EXISTS processed_events (event_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stream_position (
    source_id TEXT PRIMARY KEY, position INTEGER, watermark TEXT);
"""

_DT_TAG = "__dt__"


def _default(value: Any) -> Any:
    if isinstance(value, datetime):
        return {_DT_TAG: value.isoformat()}
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def _hook(obj: dict) -> Any:
    if len(obj) == 1 and _DT_TAG in obj:
        return datetime.fromisoformat(obj[_DT_TAG])
    return obj


def _dumps(value: Any) -> str:
    return json.dumps(value, default=_default)


def _loads(text: str) -> Any:
    return json.loads(text, object_hook=_hook)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _dt(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text is not None else None


class SqliteStateStore:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._depth = 0
        self._savepoints = 0
        self._conn.executescript(_SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._depth > 0:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self._conn.execute("BEGIN")
        self._depth = 1
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")
        finally:
            self._depth = 0

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """Roll back only this block's writes if it raises; the exception propagates."""
        self._savepoints += 1
        name = f"sp_{self._savepoints}"
        self._conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self._conn.execute(f"ROLLBACK TO {name}")
            self._conn.execute(f"RELEASE {name}")
            raise
        else:
            self._conn.execute(f"RELEASE {name}")
        finally:
            self._savepoints -= 1

    def mark_processed(self, event_id: str) -> bool:
        cur = self._conn.execute("INSERT OR IGNORE INTO processed_events (event_id) VALUES (?)", (event_id,))
        return cur.rowcount == 1

    # entity state
    def get_entity(self, key: EntityKey) -> EntityState | None:
        row = self._conn.execute(
            "SELECT * FROM entity_state WHERE customer_id = ? AND entity_id = ?", tuple(key)).fetchone()
        return self._entity(row) if row else None

    def put_entity(self, entity: EntityState) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO entity_state (customer_id, entity_id, kind, state_json, state_since,"
            " violation_first_seen, last_ts_by_type_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (entity.key.customer_id, entity.key.entity_id, entity.kind, _dumps(entity.fields),
             _iso(entity.state_since), _iso(entity.violation_first_seen), _dumps(entity.last_ts_by_type)))

    def list_entities(self, kind: str) -> list[EntityState]:
        rows = self._conn.execute(
            "SELECT * FROM entity_state WHERE kind = ? ORDER BY customer_id, entity_id", (kind,))
        return [self._entity(r) for r in rows]

    @staticmethod
    def _entity(row: sqlite3.Row) -> EntityState:
        return EntityState(
            key=EntityKey(row["customer_id"], row["entity_id"]), kind=row["kind"],
            fields=_loads(row["state_json"]), state_since=_dt(row["state_since"]),
            violation_first_seen=_dt(row["violation_first_seen"]),
            last_ts_by_type=_loads(row["last_ts_by_type_json"]))

    # rules
    def put_rule(self, rule: Rule) -> None:
        self._conn.execute(
            "INSERT INTO rules (rule_id, owner_id, enabled, rule_json) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(rule_id) DO UPDATE SET owner_id = excluded.owner_id,"
            " enabled = excluded.enabled, rule_json = excluded.rule_json",
            (rule.rule_id, rule.owner_id, int(rule.enabled), rule.model_dump_json()))

    def get_rule(self, rule_id: str) -> Rule | None:
        row = self._conn.execute("SELECT rule_json FROM rules WHERE rule_id = ?", (rule_id,)).fetchone()
        return Rule.model_validate_json(row["rule_json"]) if row else None

    def list_rules(self, owner_id: str | None = None, enabled_only: bool = False) -> list[Rule]:
        sql, args = "SELECT rule_json FROM rules WHERE 1 = 1", []
        if owner_id is not None:
            sql += " AND owner_id = ?"
            args.append(owner_id)
        if enabled_only:
            sql += " AND enabled = 1"
        rows = self._conn.execute(sql + " ORDER BY rule_id", args)
        return [Rule.model_validate_json(r["rule_json"]) for r in rows]

    def delete_rule(self, rule_id: str) -> None:
        self._conn.execute("DELETE FROM rules WHERE rule_id = ?", (rule_id,))

    # alarms
    def get_open_alarm(self, rule_id: str, key: EntityKey) -> Alarm | None:
        row = self._conn.execute(
            "SELECT * FROM alarms WHERE rule_id = ? AND customer_id = ? AND entity_id = ?"
            " AND status = 'open'", (rule_id, key.customer_id, key.entity_id)).fetchone()
        return self._alarm(row) if row else None

    def put_alarm(self, alarm: Alarm) -> None:
        self._conn.execute(
            "INSERT INTO alarms (alarm_id, rule_id, owner_id, customer_id, entity_id, status, condition_at,"
            " opened_at, last_notified_at, next_reminder_at, resolved_at, resolve_reason,"
            " last_observed_json, last_observed_at, opened_observed_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(alarm_id) DO UPDATE SET rule_id = excluded.rule_id, owner_id = excluded.owner_id,"
            " customer_id = excluded.customer_id, entity_id = excluded.entity_id, status = excluded.status,"
            " condition_at = excluded.condition_at, opened_at = excluded.opened_at,"
            " last_notified_at = excluded.last_notified_at, next_reminder_at = excluded.next_reminder_at,"
            " resolved_at = excluded.resolved_at, resolve_reason = excluded.resolve_reason,"
            " last_observed_json = excluded.last_observed_json,"
            " last_observed_at = excluded.last_observed_at,"
            " opened_observed_json = excluded.opened_observed_json",
            (alarm.alarm_id, alarm.rule_id, alarm.owner_id, alarm.key.customer_id, alarm.key.entity_id,
             alarm.status, _iso(alarm.condition_at), _iso(alarm.opened_at), _iso(alarm.last_notified_at),
             _iso(alarm.next_reminder_at), _iso(alarm.resolved_at), alarm.resolve_reason,
             _dumps(alarm.last_observed), _iso(alarm.last_observed_at), _dumps(alarm.opened_observed)))

    def count_alarms(self, rule_id: str, key: EntityKey) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM alarms WHERE rule_id = ? AND customer_id = ? AND entity_id = ?",
            (rule_id, key.customer_id, key.entity_id)).fetchone()[0]

    def open_alarms_for_rule(self, rule_id: str) -> list[Alarm]:
        rows = self._conn.execute(
            "SELECT * FROM alarms WHERE rule_id = ? AND status = 'open' ORDER BY opened_at, alarm_id",
            (rule_id,))
        return [self._alarm(r) for r in rows]

    def list_alarms(self, owner_id: str | None = None, status: str | None = None) -> list[Alarm]:
        sql, args = "SELECT * FROM alarms WHERE 1 = 1", []
        if owner_id is not None:
            sql += " AND owner_id = ?"
            args.append(owner_id)
        if status is not None:
            sql += " AND status = ?"
            args.append(status)
        rows = self._conn.execute(sql + " ORDER BY opened_at, alarm_id", args)
        return [self._alarm(r) for r in rows]

    def due_reminders(self, now: datetime, inclusive: bool) -> list[Alarm]:
        op = "<=" if inclusive else "<"
        rows = self._conn.execute(
            f"SELECT * FROM alarms WHERE status = 'open' AND next_reminder_at IS NOT NULL"
            f" AND next_reminder_at {op} ? ORDER BY next_reminder_at, alarm_id", (_iso(now),))
        return [self._alarm(r) for r in rows]

    @staticmethod
    def _alarm(row: sqlite3.Row) -> Alarm:
        return Alarm(
            alarm_id=row["alarm_id"], rule_id=row["rule_id"], owner_id=row["owner_id"],
            key=EntityKey(row["customer_id"], row["entity_id"]), status=row["status"],
            condition_at=_dt(row["condition_at"]), opened_at=_dt(row["opened_at"]),
            last_notified_at=_dt(row["last_notified_at"]), next_reminder_at=_dt(row["next_reminder_at"]),
            resolved_at=_dt(row["resolved_at"]), resolve_reason=row["resolve_reason"],
            last_observed=_loads(row["last_observed_json"]), last_observed_at=_dt(row["last_observed_at"]),
            opened_observed=_loads(row["opened_observed_json"]))

    # deadlines
    def set_deadline(self, rule_id: str, key: EntityKey, due_at: datetime) -> None:
        self._conn.execute(
            "INSERT INTO deadlines (rule_id, customer_id, entity_id, due_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(rule_id, customer_id, entity_id) DO UPDATE SET due_at = excluded.due_at",
            (rule_id, key.customer_id, key.entity_id, _iso(due_at)))

    def clear_deadline(self, rule_id: str, key: EntityKey) -> None:
        self._conn.execute(
            "DELETE FROM deadlines WHERE rule_id = ? AND customer_id = ? AND entity_id = ?",
            (rule_id, key.customer_id, key.entity_id))

    def clear_deadlines_for_rule(self, rule_id: str) -> None:
        self._conn.execute("DELETE FROM deadlines WHERE rule_id = ?", (rule_id,))

    def due_deadlines(self, now: datetime, inclusive: bool) -> list[tuple[str, EntityKey, datetime]]:
        op = "<=" if inclusive else "<"
        rows = self._conn.execute(
            f"SELECT * FROM deadlines WHERE due_at {op} ? ORDER BY due_at, rule_id, entity_id", (_iso(now),))
        return [(r["rule_id"], EntityKey(r["customer_id"], r["entity_id"]), _dt(r["due_at"])) for r in rows]

    # outbox
    def add_notification(self, n: Notification) -> None:
        payload = {"rule_id": n.rule_id, "entity_id": n.entity_id, "title": n.title, "detail": n.detail,
                   "observed": n.observed, "observed_at": n.observed_at, "reason": n.reason}
        self._conn.execute(
            "INSERT INTO outbox (notification_id, alarm_id, owner_id, kind, payload_json, condition_at,"
            " emitted_at, sent_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (n.notification_id, n.alarm_id, n.owner_id, n.kind, _dumps(payload), _iso(n.condition_at),
             _iso(n.emitted_at), _iso(n.sent_at)))

    def count_notifications(self, alarm_id: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM outbox WHERE alarm_id = ?", (alarm_id,)).fetchone()[0]

    def unsent_notifications(self) -> list[Notification]:
        rows = self._conn.execute(
            "SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY emitted_at, rowid")
        return [self._notification(r) for r in rows]

    def mark_sent(self, notification_id: str, at: datetime) -> None:
        self._conn.execute(
            "UPDATE outbox SET sent_at = ? WHERE notification_id = ?", (_iso(at), notification_id))

    def list_notifications(self, owner_id: str | None = None, limit: int = 200) -> list[Notification]:
        sql, args = "SELECT * FROM outbox WHERE 1 = 1", []
        if owner_id is not None:
            sql += " AND owner_id = ?"
            args.append(owner_id)
        rows = self._conn.execute(sql + " ORDER BY emitted_at DESC, rowid DESC LIMIT ?", (*args, limit))
        return [self._notification(r) for r in rows]

    @staticmethod
    def _notification(row: sqlite3.Row) -> Notification:
        p = _loads(row["payload_json"])
        return Notification(
            notification_id=row["notification_id"], alarm_id=row["alarm_id"], owner_id=row["owner_id"],
            rule_id=p["rule_id"], entity_id=p["entity_id"], kind=row["kind"], title=p["title"],
            detail=p["detail"],
            observed=p["observed"], observed_at=p["observed_at"], condition_at=_dt(row["condition_at"]),
            emitted_at=_dt(row["emitted_at"]), reason=p["reason"], sent_at=_dt(row["sent_at"]))

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)"
                           " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def clear_runtime_state(self) -> None:
        """Delete everything the event stream produced; keep the rules. Call inside a transaction."""
        for table in ("entity_state", "alarms", "deadlines", "outbox", "processed_events", "stream_position"):
            self._conn.execute(f"DELETE FROM {table}")

    # stream position
    def get_position(self, source_id: str) -> tuple[int | None, datetime | None]:
        row = self._conn.execute(
            "SELECT position, watermark FROM stream_position WHERE source_id = ?", (source_id,)).fetchone()
        return (row["position"], _dt(row["watermark"])) if row else (None, None)

    def set_position(self, source_id: str, position: int, watermark: datetime | None) -> None:
        self._conn.execute(
            "INSERT INTO stream_position (source_id, position, watermark) VALUES (?, ?, ?)"
            " ON CONFLICT(source_id) DO UPDATE SET position = excluded.position,"
            " watermark = excluded.watermark", (source_id, position, _iso(watermark)))
