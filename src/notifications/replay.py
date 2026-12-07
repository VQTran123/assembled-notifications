import json
import logging
from collections import deque
from collections.abc import Iterator
from typing import Any

from notifications.engine import Engine
from notifications.events import AgentStateChange, Event, EventParseError, QueueSnapshot, parse_event
from notifications.outbox import Notifier, drain
from notifications.rules import Rule, load_org
from notifications.store import SqliteStateStore

log = logging.getLogger("notifications.replay")

SOURCE_ID = "replay"


class FileReplaySource:
    """Yields (position, line) with 1-based line numbers, skipping positions <= start_after."""

    def __init__(self, path: str, start_after: int | None):
        self.path = path
        self.start_after = start_after or 0

    def __iter__(self) -> Iterator[tuple[int, str]]:
        with open(self.path, encoding="utf-8") as f:
            for position, line in enumerate(f, start=1):
                if position > self.start_after:
                    yield position, line


def load_rules(path: str) -> list[Rule]:
    with open(path, encoding="utf-8") as f:
        return [Rule.model_validate(r) for r in json.load(f)]


def seed_rules(engine: Engine, rules_path: str) -> None:
    """Load the seed rules into a database once. After that the database owns its rules: an edited or
    deleted seed rule is never restored. A database that already has rules counts as seeded."""
    store = engine.store
    if store.get_meta("rules_seeded") is None:
        if not store.list_rules():
            for rule in load_rules(rules_path):
                engine.upsert_rule(rule)
        with store.transaction():
            store.set_meta("rules_seeded", rules_path)


def describe_event(event: Event) -> str:
    """One plain line about what an event says, for the web page's replay panel."""
    if isinstance(event, QueueSnapshot):
        return (f"{event.queue_id}: {event.tickets_waiting} waiting, oldest {event.longest_wait_sec}s"
                f" (SLA {event.sla_target_sec}s)")
    if isinstance(event, AgentStateChange):
        before = f"{event.previous_state} → " if event.previous_state else ""
        return f"{event.agent_id}: {before}{event.new_state}"
    status = "out of adherence" if event.in_violation else "in adherence"
    return f"{event.agent_id}: {status} (scheduled {event.scheduled_state}, actually {event.actual_state})"


class ReplaySession:
    """Feeds an events file to the engine a step at a time, resuming from the stored position.

    Each line commits with its position (Engine.handle_event), and new notifications are drained
    after each one. Reaching the end of the file runs Engine.finish once. The caller serializes
    access: the CLI runs it straight through, the API calls step() under its lock."""

    def __init__(self, engine: Engine, notifier: Notifier, events_path: str, keep_recent: int = 20):
        self.engine = engine
        self.notifier = notifier
        self.events_path = events_path
        with open(events_path, encoding="utf-8") as f:
            self.total = sum(1 for _ in f)
        self.recent: deque[dict[str, Any]] = deque(maxlen=keep_recent)
        self._open()

    def _open(self) -> None:
        start_after, _ = self.engine.store.get_position(self.engine.source_id)
        self._lines = iter(FileReplaySource(self.events_path, start_after))
        self.done = False
        if (start_after or 0) >= self.total:
            self._finish()

    def reset(self) -> None:
        """Start over: clear everything the replay produced (rules are kept) and rewind to line 1."""
        self.close()
        self.engine.reset()
        self.recent.clear()
        self._open()

    @property
    def position(self) -> int:
        return self.engine.store.get_position(self.engine.source_id)[0] or 0

    def step(self, count: int = 1) -> list[dict[str, Any]]:
        """Process up to `count` lines; returns what each one was. Finishes at the end of the file."""
        processed = []
        while len(processed) < count and not self.done:
            item = next(self._lines, None)
            if item is None:
                self._finish()
                break
            processed.append(self._process(*item))
        if not self.done and self.position >= self.total:
            self._finish()
        return processed

    def status(self) -> dict[str, Any]:
        watermark = self.engine.watermark
        return {"position": self.position, "total": self.total, "done": self.done,
                "stream_time": watermark.isoformat() if watermark else None, "recent": list(self.recent)}

    def close(self) -> None:
        close = getattr(self._lines, "close", None)
        if close:
            close()

    def _process(self, position: int, line: str) -> dict[str, Any]:
        try:
            event = parse_event(line)
        except EventParseError as exc:
            log.warning("skipping unparseable line %d: %s", position, exc)
            self.engine.skip(position)
            entry = {"position": position, "ts": None, "type": "unparseable", "text": "unreadable line, skipped"}
        else:
            self.engine.handle_event(event, position)
            entry = {"position": position, "ts": event.ts.isoformat(), "type": event.type,
                     "text": describe_event(event)}
        drain(self.engine.store, self.notifier)
        self.recent.appendleft(entry)
        return entry

    def _finish(self) -> None:
        self.engine.finish()
        drain(self.engine.store, self.notifier)
        self.done = True
        self.close()


def run_replay(events_path: str, rules_path: str, org_path: str, db_path: str,
               notifier: Notifier, stop_after: int | None = None) -> SqliteStateStore:
    store = SqliteStateStore(db_path)
    engine = Engine(store, load_org(org_path), source_id=SOURCE_ID)
    seed_rules(engine, rules_path)
    drain(store, notifier)
    session = ReplaySession(engine, notifier, events_path)
    try:
        if stop_after is None:
            while not session.done:
                session.step(100)
        else:
            session.step(stop_after)
    finally:
        session.close()
    return store
