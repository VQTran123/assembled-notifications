import json
import logging
from collections.abc import Iterator

from notifications.engine import Engine
from notifications.events import EventParseError, parse_event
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


def run_replay(events_path: str, rules_path: str, org_path: str, db_path: str,
               notifier: Notifier, stop_after: int | None = None) -> SqliteStateStore:
    store = SqliteStateStore(db_path)
    engine = Engine(store, load_org(org_path), source_id=SOURCE_ID)
    for rule in load_rules(rules_path):
        if store.get_rule(rule.rule_id) is None:
            engine.upsert_rule(rule)
    drain(store, notifier)

    start_after, _ = store.get_position(SOURCE_ID)
    lines = iter(FileReplaySource(events_path, start_after))
    try:
        processed = 0
        for position, line in lines:
            if stop_after is not None and processed >= stop_after:
                return store
            try:
                event = parse_event(line)
            except EventParseError as exc:
                log.warning("skipping unparseable line %d: %s", position, exc)
                engine.skip(position)
            else:
                engine.handle_event(event, position)
            drain(store, notifier)
            processed += 1
    finally:
        lines.close()

    engine.finish()
    drain(store, notifier)
    return store
