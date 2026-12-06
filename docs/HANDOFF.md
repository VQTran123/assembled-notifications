# Implementation Handoff Log

Shared catch-up notes for everyone (human or agent) building this system. Read this before starting a task; append to it when you finish one.

- **Spec:** `docs/superpowers/specs/2026-12-06-intraday-notifications-design.md`
- **Plan:** `docs/superpowers/plans/2026-12-06-intraday-notifications.md`
- **Setup:** `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`; tests: `.venv/bin/python -m pytest`

## How to add an entry

When you finish a task, append a section **at the end** using this shape. Do not write your commit SHA into it (amending changes the SHA); `git log` is the source of truth. Keep it short and factual; it is for the next builder, not a report to a manager.

```
## Task N — <name>
**Built:** one or two lines.
**Public interfaces (exact names/signatures others use):** bullets.
**Decisions / deviations from the plan:** bullets with the reason, or "none".
**Gotchas for later tasks:** bullets, or "none".
**Test helpers added (where):** bullets, or "none".
```

## Cross-task conventions (set by the controller before Task 1)

- Shared test helpers live in `tests/conftest.py`: `ts()` and event builders (Task 2), `make_alarm` (Task 5), `add_rule` / `kinds` (Task 6), `make_notification` / `FakeNotifier` (Task 8). Task-local fixtures (e.g. template `EntityState` builders) stay in that task's test file.
- Template `observed` dicts use the event's own field names (`longest_wait_sec`, `tickets_waiting`, `violation_start`, `current_state`, …) plus threshold keys.
- `SqliteStateStore.put_alarm` upserts with `INSERT … ON CONFLICT(alarm_id) DO UPDATE`, never `INSERT OR REPLACE`, so the one-open-alarm partial unique index raises instead of silently deleting a row.
- `Engine` exposes `.store` and `.org` as public attributes.

---

## Task 1 — Project scaffold and event parsing
**Built:** `pyproject.toml` (setuptools, src layout), `.gitignore`, `notifications.events` with three pydantic event models and `parse_event`.
**Public interfaces (exact names/signatures others use):**
- `QueueSnapshot`, `AgentStateChange`, `AdherenceCheck` (each with `entity_kind` / `entity_id` properties); `Event` discriminated union on `type`.
- `EventParseError(ValueError)`; `parse_event(line: str) -> Event`.
**Decisions / deviations from the plan:** `ts` and `violation_started_at` typed `AwareDatetime` (pydantic), so naive timestamps are rejected as parse errors; enforces the all-UTC-aware constraint.
**Gotchas for later tasks:** parsed `ts` and `violation_started_at` are normalized to UTC (`UtcDatetime` in `events.py`), so ISO strings compare correctly as text. Tests open `events.jsonl` relative to the repo root (run pytest from there).
**Test helpers added (where):** none.

## Task 2 — Entity state
**Built:** `notifications.entity` (per-queue/agent state, staleness, violation-start rule); UTC normalization of event datetimes in `events.py`.
**Public interfaces (exact names/signatures others use):**
- `DEFAULT_CUSTOMER = "default"`, `EntityKey(customer_id, entity_id)`, `EntityState` dataclass (`key, kind, fields, state_since, violation_first_seen, last_ts_by_type`).
- `new_entity(event)`, `is_stale(entity, event)`, `apply_event(entity, event) -> EntityState` (returns a copy, never mutates input), `observed_at(entity, event_type)`.
**Decisions / deviations from the plan:** added `UtcDatetime` (AfterValidator `.astimezone(utc)`) for `ts` / `violation_started_at` per controller ruling. `apply_event` does not itself check staleness; callers use `is_stale`. `is_stale` is False when no prior event of that type exists.
**Gotchas for later tasks:** `state_since` is only set by state changes. `violation_start` field is None when not in violation.
**Test helpers added (where):** `tests/conftest.py`: `ts(hhmmss)`, `snapshot`, `state_change`, `check` (unique auto `event_id`s, defaults for unused required fields). Import as `from tests.conftest import ...`.
