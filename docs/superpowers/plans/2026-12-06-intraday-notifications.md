# Intraday Notification System Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A replayable, rule-driven alarm engine for team leads that turns Assembled's event stream into deduplicated, persistent, explainable notifications, with a rules API and a notifications page.

**Architecture:** A pure engine (`Engine`) evaluates template rules per `(rule, entity)` against entity state updated by each event, driving an OPEN → RESOLVED alarm lifecycle with reminders and persisted deadlines. Time is event time only (a persisted watermark). All state, alarms, deadlines, outbox rows, stream position and watermark live in SQLite and are committed in one transaction per event. A replay CLI feeds `events.jsonl`; a FastAPI app serves rules, alarms and notifications.

**Tech Stack:** Python ≥ 3.12 (machine has 3.14), pydantic v2, FastAPI + uvicorn, stdlib `sqlite3`, pytest, httpx (FastAPI TestClient).

**Spec:** `docs/superpowers/specs/2026-12-06-intraday-notifications-design.md` (read it; this plan argues from it).

## Global Constraints

- Package lives in `src/notifications/`; tests in `tests/`; run everything from the repo root.
- Environment: `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`. All commands below use `.venv/bin/python -m pytest` and `.venv/bin/python -m notifications`.
- No wall clock anywhere in `src/` (no `datetime.now()`, `time.time()`). All time is event time.
- All datetimes are timezone-aware UTC. Store them in SQLite as ISO-8601 strings (`dt.isoformat()`), which sort correctly as text.
- `customer_id` is the constant `DEFAULT_CUSTOMER = "default"` but is present in every entity/alarm/deadline key.
- Reminder cadence: `remind_every_min` default 15, minimum 5.
- `queue_sla`: `threshold_pct` 1–200 default 100; `clear_pct` default `threshold_pct − 10`; must be `< threshold_pct`. Opens at `longest_wait_sec >= sla_target_sec × threshold_pct/100`; clears at `longest_wait_sec < sla_target_sec × clear_pct/100`.
- `queue_backlog`: `max_waiting` ≥ 1; `clear_at` default `max(0, max_waiting − 5)`; must be `< max_waiting`. Opens at `tickets_waiting > max_waiting`; clears at `tickets_waiting <= clear_at`.
- `agent_adherence`: `min_minutes` ≥ 1. `agent_state_duration`: `state` (str), `min_minutes` ≥ 1. Time comparisons are inclusive (`>=`).
- Timers (deadlines, reminders) due at T fire only once the watermark has moved past T, or at `finish()` (inclusive). See spec §10.
- Notification kinds: `opened`, `reminder`, `resolved`, `closed`. Resolve/close reasons: `cleared`, `rule_edited`, `rule_paused`, `rule_deleted`.
- Commit after each task. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Same-timestamp events in any file order** — a reminder due at T must not fire before an event at T that resolves the alarm. Test pinned in Task 6 (`test_event_at_reminder_time_resolves_without_reminder_either_order`).
2. **Rule created while an agent is already mid-call or mid-violation** — must get a deadline (or open immediately) from stored state, not wait for the next event. Task 7 (`test_create_rule_mid_call_sets_deadline`).
3. **Engine restarted over an existing db** — resumes from stored position and watermark, never re-sends. Task 9 (`test_restart_matches_uninterrupted_run`).
4. **API edit that makes params invalid** (e.g. `clear_pct >= threshold_pct` via PATCH) — must be rejected with 422 and leave the stored rule untouched. Task 10 (`test_patch_invalid_params_rejected_and_rule_unchanged`).
5. **Scope pointing at an agent with no state yet** (agent never seen in events) — evaluation has no opinion, no crash, no alarm. Task 3 (`test_state_duration_unknown_state_no_opinion`) and Task 7 (`test_create_rule_for_unseen_agent_is_noop`).

---

## File Structure

```
pyproject.toml                       # package metadata, deps, pytest config (Task 1)
.gitignore                           # .venv, *.db, __pycache__ (Task 1)
src/notifications/__init__.py
src/notifications/events.py          # pydantic event models, parse_event (Task 1)
src/notifications/entity.py          # EntityKey, EntityState, apply_event, is_stale (Task 2)
src/notifications/templates/__init__.py      # REGISTRY: dict[str, Template] (Task 3)
src/notifications/templates/base.py          # Template protocol, Evaluation (Task 3)
src/notifications/templates/queue_sla.py
src/notifications/templates/queue_backlog.py
src/notifications/templates/agent_adherence.py
src/notifications/templates/agent_state_duration.py
src/notifications/rules.py           # Scope, Rule, OrgConfig, validate_rule, resolve_scope (Task 4)
src/notifications/alarms.py          # Alarm, Notification dataclasses (Task 5)
src/notifications/store.py           # SqliteStateStore (Task 5)
src/notifications/engine.py          # Engine (Tasks 6–7)
src/notifications/outbox.py          # Notifier, ConsoleNotifier, format_notification, drain (Task 8)
src/notifications/replay.py          # FileReplaySource, run_replay (Task 9)
src/notifications/api.py             # create_app (Task 10)
src/notifications/__main__.py        # CLI: replay, serve (Tasks 9–10)
seed/org.json, seed/seed_rules.json  # demo config (Task 9)
tests/conftest.py                    # shared fixtures: ts(), org, store, engine (Tasks 2+)
tests/test_events.py, test_entity.py, test_templates.py, test_rules.py,
tests/test_store.py, test_engine.py, test_rule_changes.py, test_outbox.py,
tests/test_replay_golden.py, test_api.py
README.md                            # how to run (Task 10)
```

---

### Task 1: Project scaffold and event parsing

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `src/notifications/__init__.py`, `src/notifications/events.py`
- Test: `tests/test_events.py`

**Interfaces:**
- Produces:
  - `class QueueSnapshot(BaseModel)`: `event_id: str, ts: datetime, type: Literal["queue_snapshot"], queue_id: str, tickets_waiting: int, longest_wait_sec: int, sla_target_sec: int, agents_available: int | None = None, agents_on_call: int | None = None, volume_last_15m: int | None = None, volume_forecast_next_15m: int | None = None`
  - `class AgentStateChange(BaseModel)`: `event_id, ts, type: Literal["agent_state_change"], agent_id: str, queue_ids: list[str] | None = None, previous_state: str | None = None, previous_state_duration_sec: int | None = None, new_state: str`
  - `class AdherenceCheck(BaseModel)`: `event_id, ts, type: Literal["adherence_check"], agent_id: str, queue_ids: list[str] | None = None, scheduled_state: str, actual_state: str, in_violation: bool, violation_started_at: datetime | None = None`
  - Each model has properties `entity_kind: Literal["queue","agent"]` and `entity_id: str`.
  - `Event = Annotated[QueueSnapshot | AgentStateChange | AdherenceCheck, Field(discriminator="type")]`
  - `class EventParseError(ValueError)`
  - `def parse_event(line: str) -> Event` — raises `EventParseError` on invalid JSON, unknown type, or missing required field.

- [ ] **Step 1: Create `pyproject.toml`** (setuptools, `src` layout, name `notifications`, `requires-python = ">=3.12"`, deps `pydantic>=2,<3`, `fastapi`, `uvicorn`; extra `dev = ["pytest", "httpx"]`; `[tool.pytest.ini_options] testpaths = ["tests"]`) and `.gitignore` (`.venv/`, `*.db`, `__pycache__/`, `*.egg-info/`). Run `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`. Expected: installs without error.

- [ ] **Step 2: Write the failing tests** in `tests/test_events.py`

```python
def test_parses_all_three_types_from_sample_file():
    events = [parse_event(l) for l in open("events.jsonl")]
    assert len(events) == 96
    assert {type(e).__name__ for e in events} == {"QueueSnapshot", "AgentStateChange", "AdherenceCheck"}

def test_null_queue_ids_is_accepted():          # evt_01HXYZ073
    e = parse_event('{"event_id":"e1","ts":"2026-05-26T10:01:40Z","type":"agent_state_change","agent_id":"a_05","queue_ids":null,"previous_state":"available","previous_state_duration_sec":3610,"new_state":"on_call"}')
    assert e.queue_ids is None and e.entity_kind == "agent" and e.entity_id == "a_05"

def test_null_forecast_is_accepted():           # evt_01HXYZ068
    e = parse_event('{"event_id":"e2","ts":"2026-05-26T10:00:00Z","type":"queue_snapshot","queue_id":"billing","tickets_waiting":14,"longest_wait_sec":200,"sla_target_sec":120,"volume_forecast_next_15m":null}')
    assert e.entity_id == "billing" and e.ts.tzinfo is not None

@pytest.mark.parametrize("line", ["not json", '{"type":"mystery","event_id":"x","ts":"2026-05-26T10:00:00Z"}',
                                  '{"event_id":"x","ts":"2026-05-26T10:00:00Z","type":"queue_snapshot","queue_id":"b"}'])
def test_malformed_lines_raise_parse_error(line):
    with pytest.raises(EventParseError):
        parse_event(line)
```

- [ ] **Step 3: Run** `.venv/bin/python -m pytest tests/test_events.py -v` — Expected: FAIL (import error).
- [ ] **Step 4: Implement `events.py`** per Interfaces. Use a `TypeAdapter(Event)`; wrap `json.JSONDecodeError` and `ValidationError` in `EventParseError`.
- [ ] **Step 5: Run tests** — Expected: PASS.
- [ ] **Step 6: Commit** `feat: project scaffold and event parsing`.

---

### Task 2: Entity state

**Files:**
- Create: `src/notifications/entity.py`, `tests/conftest.py`
- Test: `tests/test_entity.py`

**Interfaces:**
- Consumes: `Event` models (Task 1).
- Produces:
  - `DEFAULT_CUSTOMER = "default"`
  - `class EntityKey(NamedTuple)`: `customer_id: str, entity_id: str`
  - `@dataclass class EntityState`: `key: EntityKey, kind: Literal["queue","agent"], fields: dict[str, Any]` (latest values), `state_since: datetime | None = None`, `violation_first_seen: datetime | None = None`, `last_ts_by_type: dict[str, datetime]`.
    - Queue `fields` after a snapshot: `tickets_waiting, longest_wait_sec, sla_target_sec`.
    - Agent `fields`: `current_state` (from state changes); `in_violation, violation_start, scheduled_state, actual_state` (from checks).
  - `def new_entity(event: Event) -> EntityState`
  - `def is_stale(entity: EntityState, event: Event) -> bool` — `event.ts < entity.last_ts_by_type.get(event.type)`.
  - `def apply_event(entity: EntityState, event: Event) -> EntityState` — returns an updated copy; sets `last_ts_by_type[event.type] = event.ts`.
  - `def observed_at(entity: EntityState, event_type: str) -> datetime | None` — `last_ts_by_type.get(event_type)`.
  - `tests/conftest.py`: `def ts(hhmmss: str) -> datetime` returning `2026-05-26T{hhmmss}Z` aware UTC, plus small event builders `snapshot(t, queue, waiting, wait, sla)`, `state_change(t, agent, new_state)`, `check(t, agent, in_violation, started=None)`.

Violation-start rule (spec §9): on a check with `in_violation=True`: if `violation_first_seen` is None, set it to `event.ts`; `violation_start = event.violation_started_at or violation_first_seen`. On `in_violation=False`: clear `violation_first_seen` and set `violation_start = None`.

- [ ] **Step 1: Write the failing tests**

```python
def test_state_change_sets_current_state_and_since():
    e = apply_event(new_entity(state_change(ts("09:10:00"), "a_11", "on_call")), state_change(ts("09:10:00"), "a_11", "on_call"))
    assert e.fields["current_state"] == "on_call" and e.state_since == ts("09:10:00")

def test_null_violation_start_falls_back_to_first_seen():
    e = new_entity(check(ts("10:15:30"), "a_23", True))
    e = apply_event(e, check(ts("10:15:30"), "a_23", True, started=None))
    e = apply_event(e, check(ts("10:16:30"), "a_23", True, started=None))
    assert e.fields["violation_start"] == ts("10:15:30")

def test_explicit_violation_start_wins():
    e = apply_event(new_entity(check(ts("09:36:00"), "a_19", True)), check(ts("09:36:00"), "a_19", True, started=ts("09:35:00")))
    assert e.fields["violation_start"] == ts("09:35:00")

def test_violation_first_seen_resets_when_violation_ends():
    e = new_entity(check(ts("10:00:00"), "a_9", True))
    for ev in [check(ts("10:00:00"), "a_9", True), check(ts("10:01:00"), "a_9", False), check(ts("10:20:00"), "a_9", True)]:
        e = apply_event(e, ev)
    assert e.fields["violation_start"] == ts("10:20:00")

def test_staleness_is_per_event_type():
    e = apply_event(new_entity(check(ts("10:00:30"), "a_1", False)), check(ts("10:00:30"), "a_1", False))
    assert is_stale(e, check(ts("10:00:00"), "a_1", False))
    assert not is_stale(e, state_change(ts("10:00:00"), "a_1", "on_call"))
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_entity.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement `entity.py`** and the `conftest.py` helpers per Interfaces.
- [ ] **Step 4: Run tests** — Expected: PASS.
- [ ] **Step 5: Commit** `feat: entity state tracking`.

---

### Task 3: Rule templates

**Files:**
- Create: `src/notifications/templates/{__init__,base,queue_sla,queue_backlog,agent_adherence,agent_state_duration}.py`
- Test: `tests/test_templates.py`

**Interfaces:**
- Consumes: `EntityState`, `observed_at` (Task 2).
- Produces:
  - `@dataclass(frozen=True) class Evaluation`: `open: bool = False, clear: bool = False, condition_at: datetime | None = None, deadline: datetime | None = None, observed: dict[str, Any] = {}, observed_at: datetime | None = None`. Meanings: `open` = condition true now (alarm should be open); `clear` = past the clear threshold (alarm should resolve); neither = no change (hysteresis band, waiting on a deadline, or no data). `NO_OPINION = Evaluation()`.
  - `class Template(Protocol)`: `name: str; params_schema: type[BaseModel]; entity_kind: Literal["queue","agent"]; watches: frozenset[str]; def evaluate(self, params: BaseModel, entity: EntityState, now: datetime) -> Evaluation; def describe(self, params: BaseModel, entity_id: str) -> str`.
  - `REGISTRY: dict[str, Template]` keyed by `"queue_sla" | "queue_backlog" | "agent_adherence" | "agent_state_duration"`.
  - Params models (pydantic, with defaults and the `<` cross-field validation from Global Constraints): `QueueSlaParams(threshold_pct, clear_pct)`, `QueueBacklogParams(max_waiting, clear_at)`, `AdherenceParams(min_minutes)`, `StateDurationParams(state, min_minutes)`.

Design note: templates read only from `EntityState` (already updated with the triggering event), so the event path and the "evaluate from stored state on rule create/edit" path are the same call (spec §9's `event=None` case).

Per template:
- Queue templates: no snapshot yet → `NO_OPINION`. `condition_at = observed_at` (the snapshot ts). `observed` includes the compared value and threshold.
- `agent_adherence`: not in violation (or no check yet) → `clear=True` if a check exists with `in_violation=False`, else `NO_OPINION`. In violation: `due = violation_start + min_minutes`; `now >= due` → `open=True, condition_at=due`; else `deadline=due`.
- `agent_state_duration`: `current_state` unknown → `NO_OPINION`; `current_state != params.state` → `clear=True`; else `due = state_since + min_minutes`, open or deadline as above.
- `describe` examples: `"billing SLA ≥ 100%"`, `"billing backlog > 20"`, `"a_19 out of adherence ≥ 10 min"`, `"a_11 on_call ≥ 45 min"`.

- [ ] **Step 1: Write the failing tests** (build `EntityState` via Task 2 helpers)

```python
def test_sla_opens_at_threshold_inclusive():           # billing 09:30: 130 >= 120
    ev = REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=100), queue(130, 120, at="09:30:00"), ts("09:30:00"))
    assert ev.open and ev.condition_at == ts("09:30:00")

def test_sla_hysteresis_band_is_no_change():           # 80% rule: open >= 96, clear < 84; 10:15 wait 90
    ev = REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=80), queue(90, 120, at="10:15:00"), ts("10:15:00"))
    assert not ev.open and not ev.clear

def test_sla_clears_below_clear_pct():
    ev = REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=80), queue(30, 120, at="10:30:00"), ts("10:30:00"))
    assert ev.clear

def test_backlog_open_band_clear():                    # max 20 → clear_at 15
    p = QueueBacklogParams(max_waiting=20)
    assert REGISTRY["queue_backlog"].evaluate(p, queue_tix(22), ts("09:36:00")).open
    band = REGISTRY["queue_backlog"].evaluate(p, queue_tix(17), ts("09:50:00"))
    assert not band.open and not band.clear
    assert REGISTRY["queue_backlog"].evaluate(p, queue_tix(14), ts("10:00:00")).clear

def test_params_reject_clear_not_below_open():
    with pytest.raises(ValidationError): QueueSlaParams(threshold_pct=80, clear_pct=80)
    with pytest.raises(ValidationError): QueueBacklogParams(max_waiting=20, clear_at=20)

def test_adherence_deadline_then_open():               # a_19 started 09:35, min 10
    e = agent_violating(start="09:35:00", at="09:36:00")
    assert REGISTRY["agent_adherence"].evaluate(AdherenceParams(min_minutes=10), e, ts("09:36:00")).deadline == ts("09:45:00")
    ev = REGISTRY["agent_adherence"].evaluate(AdherenceParams(min_minutes=10), e, ts("09:45:00"))
    assert ev.open and ev.condition_at == ts("09:45:00")

def test_state_duration_deadline_open_clear():         # a_11 on_call since 09:10
    p, e = StateDurationParams(state="on_call", min_minutes=45), agent_in("on_call", since="09:10:00")
    assert REGISTRY["agent_state_duration"].evaluate(p, e, ts("09:20:00")).deadline == ts("09:55:00")
    assert REGISTRY["agent_state_duration"].evaluate(p, e, ts("09:55:00")).open
    assert REGISTRY["agent_state_duration"].evaluate(p, agent_in("available", since="10:20:00"), ts("10:20:00")).clear

def test_state_duration_unknown_state_no_opinion():    # Review Focus #5
    assert REGISTRY["agent_state_duration"].evaluate(StateDurationParams(state="on_call", min_minutes=45), agent_unknown(), ts("10:00:00")) == NO_OPINION
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_templates.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement** base, four templates and `REGISTRY` per Interfaces.
- [ ] **Step 4: Run tests** — Expected: PASS.
- [ ] **Step 5: Commit** `feat: four rule templates with hysteresis and deadlines`.

---

### Task 4: Rules and org config

**Files:**
- Create: `src/notifications/rules.py`
- Test: `tests/test_rules.py`

**Interfaces:**
- Consumes: `REGISTRY`, params models (Task 3).
- Produces:
  - `class Group(BaseModel)`: `lead_id: str, agent_ids: list[str]`
  - `class OrgConfig(BaseModel)`: `queues: list[str], groups: dict[str, Group]`; `def load_org(path: str) -> OrgConfig`
  - `class Scope(BaseModel)`: `queues: list[str] | None = None, agents: list[str] | None = None, group: str | None = None` (exactly one set, else validation error)
  - `class Rule(BaseModel)`: `rule_id: str, owner_id: str, template: str, scope: Scope, params: dict[str, Any] = {}, remind_every_min: int = Field(15, ge=5), enabled: bool = True`
  - `class RuleValidationError(ValueError)`: attributes `field: str, reason: str`
  - `def validate_rule(rule: Rule, org: OrgConfig) -> Rule` — returns a copy with `params` normalized through the template's `params_schema` (defaults filled, e.g. `clear_pct` present). Raises `RuleValidationError` for: unknown template (`field="template"`); params invalid (`field="params"`); queue template with non-`queues` scope or agent template with `queues` scope (`field="scope"`); unknown queue/group/agent (`field="scope"`); group not led by owner, or agent not in any group the owner leads (`field="scope"`).
  - `def resolve_scope(rule: Rule, org: OrgConfig) -> set[str]` — entity ids the rule watches.
  - `def params_model(rule: Rule) -> BaseModel` — `REGISTRY[rule.template].params_schema(**rule.params)`.

- [ ] **Step 1: Write the failing tests** (fixture `org`: queues billing/tier_2/vip; groups `team_maria` lead `lead_maria` agents all 8 sample agents, `team_sam` lead `lead_sam` agents `["a_99"]`)

```python
def test_valid_rule_gets_defaults_filled(org):
    r = validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="queue_sla", scope=Scope(queues=["billing"]), params={"threshold_pct": 80}), org)
    assert r.params == {"threshold_pct": 80, "clear_pct": 70}

@pytest.mark.parametrize("kwargs,field", [
    (dict(template="nope", scope=Scope(queues=["billing"])), "template"),
    (dict(template="queue_sla", scope=Scope(queues=["billing"]), params={"threshold_pct": 0}), "params"),
    (dict(template="queue_sla", scope=Scope(group="team_maria")), "scope"),
    (dict(template="queue_backlog", scope=Scope(queues=["refunds"]), params={"max_waiting": 5}), "scope"),
    (dict(template="agent_adherence", scope=Scope(group="team_sam"), params={"min_minutes": 10}), "scope"),
    (dict(template="agent_adherence", scope=Scope(agents=["a_99"]), params={"min_minutes": 10}), "scope"),
])
def test_invalid_rules_rejected_with_field(org, kwargs, field):
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(Rule(rule_id="r", owner_id="lead_maria", **kwargs), org)
    assert exc.value.field == field

def test_scope_must_set_exactly_one():
    with pytest.raises(ValidationError): Scope(queues=["billing"], group="team_maria")

def test_resolve_group_scope(org):
    r = Rule(rule_id="r", owner_id="lead_maria", template="agent_adherence", scope=Scope(group="team_maria"), params={"min_minutes": 10})
    assert resolve_scope(r, org) == set(org.groups["team_maria"].agent_ids)
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_rules.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement `rules.py`** per Interfaces.
- [ ] **Step 4: Run tests** — Expected: PASS.
- [ ] **Step 5: Commit** `feat: rule model, org config and validation`.

---

### Task 5: Alarm records and SQLite store

**Files:**
- Create: `src/notifications/alarms.py`, `src/notifications/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `EntityKey`, `EntityState` (Task 2), `Rule` (Task 4).
- Produces (`alarms.py`):
  - `@dataclass class Alarm`: `alarm_id: str, rule_id: str, owner_id: str, key: EntityKey, status: Literal["open","resolved"], condition_at: datetime, opened_at: datetime, last_notified_at: datetime, next_reminder_at: datetime | None, resolved_at: datetime | None = None, resolve_reason: str | None = None, last_observed: dict = {}, last_observed_at: datetime | None = None`. `alarm_id = f"{rule_id}:{entity_id}:{condition_at.isoformat()}"` (deterministic, needed for restart equality).
  - `@dataclass class Notification`: `notification_id: str, alarm_id: str, owner_id: str, rule_id: str, entity_id: str, kind: Literal["opened","reminder","resolved","closed"], title: str, observed: dict, observed_at: datetime | None, condition_at: datetime, emitted_at: datetime, reason: str | None = None, sent_at: datetime | None = None`. `notification_id = f"{alarm_id}:{kind}:{seq}"`, `seq` = number of notifications already written for that alarm.
- Produces (`store.py`), `class SqliteStateStore(path: str)` (`":memory:"` allowed); schema per spec §12, created on init:
  - `transaction() -> ContextManager[None]` — `BEGIN`/`COMMIT`, `ROLLBACK` on exception; nested calls join the outer transaction.
  - `mark_processed(event_id: str) -> bool` — False if already present.
  - `get_entity(key) -> EntityState | None`, `put_entity(entity) -> None`, `list_entities(kind: str) -> list[EntityState]`
  - `put_rule(rule) -> None`, `get_rule(rule_id) -> Rule | None`, `list_rules(owner_id: str | None = None, enabled_only: bool = False) -> list[Rule]`, `delete_rule(rule_id) -> None`
  - `get_open_alarm(rule_id, key) -> Alarm | None`, `put_alarm(alarm) -> None` (upsert), `open_alarms_for_rule(rule_id) -> list[Alarm]`, `list_alarms(owner_id=None, status=None) -> list[Alarm]`, `due_reminders(now, inclusive: bool) -> list[Alarm]` (open alarms with `next_reminder_at < now`, or `<=` when inclusive, ordered by `next_reminder_at`)
  - `set_deadline(rule_id, key, due_at)`, `clear_deadline(rule_id, key)`, `clear_deadlines_for_rule(rule_id)`, `due_deadlines(now, inclusive: bool) -> list[tuple[str, EntityKey, datetime]]` (ordered by `due_at`)
  - `add_notification(n) -> None`, `count_notifications(alarm_id) -> int`, `unsent_notifications() -> list[Notification]`, `mark_sent(notification_id, at: datetime)`, `list_notifications(owner_id=None, limit=200) -> list[Notification]` (newest `emitted_at` first, ties broken by insertion order, newest first)
  - `get_position(source_id) -> tuple[int | None, datetime | None]` (position, watermark), `set_position(source_id, position: int, watermark: datetime | None)`

- [ ] **Step 1: Write the failing tests**

```python
def test_transaction_rolls_back_everything(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.mark_processed("e1"); store.set_position("replay", 1, ts("09:00:00"))
            raise RuntimeError
    assert store.mark_processed("e1") is True
    assert store.get_position("replay") == (None, None)

def test_one_open_alarm_per_rule_entity(store):  # partial unique index
    store.put_alarm(make_alarm("r", "billing", "09:30:00"))
    with pytest.raises(sqlite3.IntegrityError):
        store.put_alarm(make_alarm("r", "billing", "09:40:00"))

def test_due_deadlines_strict_vs_inclusive(store):
    store.set_deadline("r", EntityKey("default", "a_11"), ts("09:55:00"))
    assert store.due_deadlines(ts("09:55:00"), inclusive=False) == []
    assert len(store.due_deadlines(ts("09:55:00"), inclusive=True)) == 1

def test_roundtrips_entity_rule_alarm_notification(store): ...
    # put/get each record type and assert equality, including tz-aware datetimes and dict fields
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_store.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement** `alarms.py` and `store.py`. JSON-encode dict fields; ISO strings for datetimes; `isolation_level=None` with explicit `BEGIN`.
- [ ] **Step 4: Run tests** — Expected: PASS.
- [ ] **Step 5: Commit** `feat: sqlite state store`.

---

### Task 6: Engine — events, timers, lifecycle

**Files:**
- Create: `src/notifications/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**
- Consumes: everything from Tasks 1–5.
- Produces: `class Engine(store: SqliteStateStore, org: OrgConfig, templates: Mapping[str, Template] = REGISTRY, source_id: str = "replay")` with:
  - `watermark: datetime | None` (loaded from `store.get_position(source_id)` on init)
  - `handle_event(event: Event, position: int) -> list[Notification]` — the spec §10 order of work, in one `store.transaction()`, ending with `store.set_position(source_id, position, watermark)`. Duplicates and stale events still record the position.
  - `skip(position: int) -> None` — records the position for an unparseable line.
  - `finish() -> list[Notification]` — `advance(watermark, inclusive=True)` in a transaction.
  - private `_advance(now, inclusive)`: for each due deadline → clear it, load rule (skip if missing/disabled), entity, evaluate at `now`, apply; then for each due reminder → emit reminder.
  - private `_apply(rule, entity, ev: Evaluation, now, edit: bool = False)` — the transition below.
  - Logging via `logging.getLogger("notifications.engine")`.

Transition (`_apply`), where `now` is the watermark:

```
alarm = store.get_open_alarm(rule.rule_id, entity.key)
if alarm is None:
    if ev.open:   clear deadline; open alarm(condition_at = ev.condition_at or now, opened_at = now,
                  last_notified_at = condition_at, next_reminder_at = condition_at + remind); emit "opened"
    elif ev.deadline: set_deadline(ev.deadline)
    elif ev.clear:    clear_deadline
else:
    if ev.clear:  resolve(reason="cleared", resolved_at = now); emit "resolved"
    else:         update last_observed / last_observed_at from ev (if ev.observed)
```

Reminder: `condition_at = alarm.next_reminder_at`; `observed = alarm.last_observed`, `observed_at = alarm.last_observed_at`; then `last_notified_at = due`, `next_reminder_at = due + remind`. Every emitted notification has `emitted_at = now` and `title = template.describe(...)`. Each rule's evaluate+apply is wrapped in `try/except Exception`: log with `rule_id` and continue.

- [ ] **Step 1: Write the failing tests** (fixture `engine` over `:memory:` store with `org`; helper `add_rule(engine, ...)` writes via `store.put_rule(validate_rule(...))` for now; helper `kinds(notifs)` → list of `(rule_id, entity_id, kind, condition_at)`)

```python
def test_opens_once_and_not_again_while_open(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    n1 = engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n2 = engine.handle_event(snapshot(ts("09:36:00"), "billing", 22, 180, 120), 2)
    assert kinds(n1) == [("r", "billing", "opened", ts("09:30:00"))] and n2 == []

def test_reminder_every_15_min_with_observed_age(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    engine.handle_event(snapshot(ts("09:40:00"), "billing", 20, 240, 120), 2)
    n = engine.handle_event(state_change(ts("09:46:00"), "a_1", "available"), 3)
    assert kinds(n) == [("r", "billing", "reminder", ts("09:45:00"))]
    assert n[0].observed_at == ts("09:40:00") and n[0].observed["longest_wait_sec"] == 240

@pytest.mark.parametrize("order", ["snapshot_first", "other_first"])
def test_event_at_reminder_time_resolves_without_reminder_either_order(engine, order):  # Review Focus #1
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    evs = [snapshot(ts("09:45:00"), "billing", 1, 10, 120), state_change(ts("09:45:00"), "a_1", "available")]
    if order == "other_first": evs.reverse()
    out = [n for i, e in enumerate(evs) for n in engine.handle_event(e, 2 + i)] + engine.finish()
    assert [n.kind for n in out] == ["resolved"]

def test_deadline_fires_without_event_about_entity(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    n = engine.handle_event(state_change(ts("09:56:00"), "a_07", "available"), 2)
    assert kinds(n) == [("r", "a_11", "opened", ts("09:55:00"))] and n[0].emitted_at == ts("09:56:00")

def test_event_cancels_deadline(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    engine.handle_event(state_change(ts("09:30:00"), "a_11", "available"), 2)
    assert engine.handle_event(state_change(ts("10:00:00"), "a_07", "available"), 3) == []

def test_finish_fires_deadline_due_exactly_at_last_ts(engine):    # a_23 at 10:30
    add_rule(engine, "r", "agent_state_duration", agents=["a_23"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:45:00"), "a_23", "on_call"), 1)
    assert engine.handle_event(state_change(ts("10:30:00"), "a_07", "available"), 2) == []
    assert kinds(engine.finish()) == [("r", "a_23", "opened", ts("10:30:00"))]

def test_duplicate_and_stale_events_ignored(engine):
    add_rule(engine, "r", "queue_backlog", queues=["vip"], params={"max_waiting": 1})
    engine.handle_event(snapshot(ts("10:30:00"), "vip", 0, 0, 60), 1)
    assert engine.handle_event(snapshot(ts("09:49:00"), "vip", 5, 35, 60), 2) == []   # stale (evt_096 shape); would open if applied
    e = snapshot(ts("10:31:00"), "vip", 0, 0, 60)
    engine.handle_event(e, 3)
    assert engine.handle_event(e, 4) == []                                           # duplicate id
    assert engine.store.get_position("replay")[0] == 4

def test_failing_template_does_not_block_other_rules(engine, monkeypatch): ...
    # register a template whose evaluate raises; assert a second rule on the same event still opens
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_engine.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement `engine.py`** per Interfaces and the transition above.
- [ ] **Step 4: Run tests** — Expected: PASS.
- [ ] **Step 5: Commit** `feat: alarm engine with deadlines and reminders`.

---

### Task 7: Engine — rule changes

**Files:**
- Modify: `src/notifications/engine.py`
- Test: `tests/test_rule_changes.py`

**Interfaces:**
- Consumes: Task 6 `Engine`.
- Produces on `Engine`:
  - `upsert_rule(rule: Rule) -> list[Notification]` — validates (`validate_rule`, raising `RuleValidationError`), stores, then reconciles, all in one transaction. Covers create, edit, pause (`enabled=False`) and re-enable.
  - `delete_rule(rule_id: str) -> list[Notification]` — closes open alarms (`kind="closed"`, `reason="rule_deleted"`), clears deadlines, deletes the rule row. Unknown id → `KeyError`.
  - Tests' `add_rule` helper switches to `engine.upsert_rule`.

Reconcile (`now` = watermark; if watermark is None nothing has been seen, only store the rule):
- `enabled=False`: each open alarm → resolve `reason="rule_paused"`, emit `closed`; `clear_deadlines_for_rule`.
- Otherwise: `clear_deadlines_for_rule`; open alarms for entities no longer in scope → resolve `rule_edited`, emit `resolved`. For each in-scope entity with stored state of the template's kind: evaluate; if an alarm is open, keep it iff `ev.open` or (`not ev.clear` and `ev.deadline is None`), else resolve `rule_edited` (emit `resolved`) and set any `ev.deadline`; if no alarm is open, `_apply` as normal. On kept alarms, recompute `next_reminder_at = last_notified_at + remind_every_min`.

- [ ] **Step 1: Write the failing tests**

```python
def test_create_rule_mid_call_sets_deadline(engine):          # Review Focus #2
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    engine.handle_event(state_change(ts("09:40:00"), "a_07", "available"), 2)
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    n = engine.handle_event(state_change(ts("09:56:00"), "a_07", "on_call"), 3)
    assert kinds(n) == [("r", "a_11", "opened", ts("09:55:00"))]

def test_create_rule_for_unseen_agent_is_noop(engine):        # Review Focus #5
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    assert add_rule(engine, "r", "agent_adherence", agents=["a_31"], params={"min_minutes": 10}) == []

def test_pause_closes_open_alarms_with_notification(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n = engine.upsert_rule(engine.store.get_rule("r").model_copy(update={"enabled": False}))
    assert [(x.kind, x.reason) for x in n] == [("closed", "rule_paused")]

def test_edit_keeps_still_true_alarm_silently(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert add_rule(engine, "r", "queue_sla", queues=["billing"], params={"threshold_pct": 90}) == []

def test_edit_resolves_alarm_no_longer_true(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n = add_rule(engine, "r", "queue_sla", queues=["billing"], params={"threshold_pct": 150, "clear_pct": 140})
    assert [(x.kind, x.reason) for x in n] == [("resolved", "rule_edited")]

def test_delete_closes_and_keeps_history(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert [(x.kind, x.reason) for x in engine.delete_rule("r")] == [("closed", "rule_deleted")]
    assert engine.store.get_rule("r") is None
    assert engine.store.list_alarms(owner_id="lead_maria")[0].status == "resolved"
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_rule_changes.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement** `upsert_rule`, `delete_rule` and reconcile per Interfaces.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -v` — Expected: all PASS.
- [ ] **Step 5: Commit** `feat: rule create/edit/pause/delete reconciliation`.

---

### Task 8: Outbox drain and console notifier

**Files:**
- Create: `src/notifications/outbox.py`
- Test: `tests/test_outbox.py`

**Interfaces:**
- Consumes: `Notification`, `SqliteStateStore` (Task 5).
- Produces:
  - `class Notifier(Protocol)`: `def send(self, n: Notification, text: str) -> None`
  - `class ConsoleNotifier`: prints `text` to stdout and appends it to an optional log file path.
  - `def format_notification(n: Notification) -> str` — `[HH:MM:SS] {KIND:<8} {owner_id} · {title} · {detail}` where time is `condition_at`; detail renders `observed` as `k=v` pairs; reminders append `(as of HH:MM:SS, {age}m ago)` with age = `condition_at − observed_at` in whole minutes; resolved/closed append `reason=…` when not `cleared`.
  - `def drain(store: SqliteStateStore, notifier: Notifier) -> int` — sends each unsent notification in `emitted_at, notification_id` order, marks it sent with `sent_at = n.emitted_at`, returns count.

- [ ] **Step 1: Write the failing tests**

```python
def test_format_reminder_shows_data_age():
    text = format_notification(make_notification(kind="reminder", condition_at=ts("09:45:00"), observed_at=ts("09:40:00"),
                                                 title="billing SLA ≥ 100%", observed={"longest_wait_sec": 240}))
    assert text.startswith("[09:45:00] REMINDER lead_maria · billing SLA ≥ 100% · ")
    assert "longest_wait_sec=240" in text and "(as of 09:40:00, 5m ago)" in text

def test_drain_sends_once(store):
    store.add_notification(make_notification())
    sent = []
    assert drain(store, FakeNotifier(sent)) == 1 and drain(store, FakeNotifier(sent)) == 0 and len(sent) == 1
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_outbox.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement `outbox.py`** per Interfaces.
- [ ] **Step 4: Run tests** — Expected: PASS.
- [ ] **Step 5: Commit** `feat: outbox drain and console notifier`.

---

### Task 9: Replay, seed config, golden and restart tests

**Files:**
- Create: `src/notifications/replay.py`, `src/notifications/__main__.py`, `seed/org.json`, `seed/seed_rules.json`
- Test: `tests/test_replay_golden.py`

**Interfaces:**
- Consumes: `Engine` (Tasks 6–7), `drain`, `ConsoleNotifier` (Task 8), `load_org`, `Rule` (Task 4).
- Produces:
  - `class FileReplaySource(path: str, start_after: int | None)`: iterates `(position, line)` with 1-based line numbers, skipping positions `<= start_after`.
  - `def run_replay(events_path: str, rules_path: str, org_path: str, db_path: str, notifier: Notifier, stop_after: int | None = None) -> SqliteStateStore` — opens the store, builds `Engine`, upserts each seed rule **only if** `store.get_rule(id)` is None, resumes from `store.get_position("replay")`, for each line: parse → `handle_event` (or `skip` on `EventParseError`, logging it) → `drain`. If the source is exhausted (not stopped by `stop_after`, which counts lines processed in this call), call `finish()` and `drain`. Returns the store.
  - CLI: `python -m notifications replay EVENTS --rules R --org O [--db notif.db] [--stop-after N] [--log notifications.log]` (argparse subcommands; `serve` added in Task 10).

Seed (spec §17), all `owner_id = "lead_maria"`, `remind_every_min = 15`:
- `org.json`: queues `["billing","tier_2","vip"]`; `team_maria` led by `lead_maria`, agents `["a_05","a_07","a_11","a_19","a_23","a_31","a_42","a_88"]`.
- `r_sla_breach`: `queue_sla`, queues billing/tier_2/vip, `threshold_pct` 100
- `r_billing_at_risk`: `queue_sla`, queues billing, `threshold_pct` 80
- `r_billing_backlog`: `queue_backlog`, queues billing, `max_waiting` 20
- `r_team_adherence`: `agent_adherence`, group team_maria, `min_minutes` 10
- `r_team_long_call`: `agent_state_duration`, group team_maria, `state` on_call, `min_minutes` 45

- [ ] **Step 1: Write the failing golden test.** Expected list derived by hand from `events.jsonl` (keep these comments in the test):

```python
EXPECTED = sorted([
    # billing longest_wait: 130@09:30 … 200@10:00, 90@10:15 (<108 clears), 110@10:16, 30@10:30
    ("r_sla_breach", "billing", "opened",   "09:30:00"),
    ("r_sla_breach", "billing", "reminder", "09:45:00"),
    ("r_sla_breach", "billing", "reminder", "10:00:00"),
    ("r_sla_breach", "billing", "resolved", "10:15:00"),  # reminder due 10:15 never fires: event at 10:15 resolves first
    # tier_2: 320@10:00 opens, 180@10:15 (<270) clears
    ("r_sla_breach", "tier_2", "opened",   "10:00:00"),
    ("r_sla_breach", "tier_2", "resolved", "10:15:00"),
    # 80%: open >=96, clear <84. 90@10:15 is in the band (no flap), 110@10:16 still open, 30@10:30 clears
    ("r_billing_at_risk", "billing", "opened",   "09:30:00"),
    ("r_billing_at_risk", "billing", "reminder", "09:45:00"),
    ("r_billing_at_risk", "billing", "reminder", "10:00:00"),
    ("r_billing_at_risk", "billing", "reminder", "10:15:00"),
    ("r_billing_at_risk", "billing", "resolved", "10:30:00"),
    # backlog >20 opens at 22@09:36; 20,19,17 are in the band; 14@10:00 (<=15) clears
    ("r_billing_backlog", "billing", "opened",   "09:36:00"),
    ("r_billing_backlog", "billing", "reminder", "09:51:00"),
    ("r_billing_backlog", "billing", "resolved", "10:00:00"),
    # a_19 violation since 09:35 → 09:45; clean check 10:10:30
    ("r_team_adherence", "a_19", "opened",   "09:45:00"),
    ("r_team_adherence", "a_19", "reminder", "09:55:00"),
    ("r_team_adherence", "a_19", "reminder", "10:05:00"),
    ("r_team_adherence", "a_19", "resolved", "10:10:30"),
    # a_88 violation since 10:00 → 10:10; still violating at 10:30
    ("r_team_adherence", "a_88", "opened",   "10:10:00"),
    ("r_team_adherence", "a_88", "reminder", "10:25:00"),
    # a_23 null start at 10:15:30 → first-seen fallback → 10:25:30
    ("r_team_adherence", "a_23", "opened",   "10:25:30"),
    # on_call >= 45: a_11 since 09:10, a_07 since 09:25, a_31 since 09:30, a_23 since 09:45 (fires at finish)
    ("r_team_long_call", "a_11", "opened",   "09:55:00"),
    ("r_team_long_call", "a_11", "reminder", "10:10:00"),
    ("r_team_long_call", "a_11", "resolved", "10:20:00"),
    ("r_team_long_call", "a_07", "opened",   "10:10:00"),
    ("r_team_long_call", "a_07", "reminder", "10:25:00"),
    ("r_team_long_call", "a_31", "opened",   "10:15:00"),
    ("r_team_long_call", "a_31", "resolved", "10:25:00"),
    ("r_team_long_call", "a_23", "opened",   "10:30:00"),
    # a_42 since 09:48 → due 10:33, after the data ends: must NOT appear
])

def test_golden_replay(tmp_path):
    store = run_replay("events.jsonl", "seed/seed_rules.json", "seed/org.json", str(tmp_path / "g.db"), FakeNotifier([]))
    got = sorted((n.rule_id, n.entity_id, n.kind, n.condition_at.strftime("%H:%M:%S")) for n in store.list_notifications(limit=1000))
    assert got == EXPECTED

def test_restart_matches_uninterrupted_run(tmp_path):        # Review Focus #3
    full = run_replay(..., str(tmp_path / "a.db"), FakeNotifier([]))
    run_replay(..., str(tmp_path / "b.db"), FakeNotifier([]), stop_after=45)   # mid-run: alarms open, not resolved
    resumed = run_replay(..., str(tmp_path / "b.db"), FakeNotifier([]))
    strip = lambda s: sorted((n.notification_id, n.kind, n.condition_at, n.emitted_at) for n in s.list_notifications(limit=1000))
    assert strip(resumed) == strip(full)
```

If the golden test fails, re-derive the disputed line from `events.jsonl` by hand and decide whether the engine or the expectation is wrong. Do **not** paste engine output into `EXPECTED`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_replay_golden.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement** `replay.py`, `__main__.py` (replay subcommand), and the two seed files.
- [ ] **Step 4: Run tests** — Expected: PASS. Then run `.venv/bin/python -m notifications replay events.jsonl --rules seed/seed_rules.json --org seed/org.json --db /tmp/demo.db` and eyeball that the console shows 29 notification lines in time order.
- [ ] **Step 5: Commit** `feat: replay CLI, seed config, golden and restart tests`.

---

### Task 10: HTTP API, serve command, README

**Files:**
- Create: `src/notifications/api.py`, `README.md`
- Modify: `src/notifications/__main__.py` (add `serve`)
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `Engine.upsert_rule/delete_rule` (Task 7), store queries (Task 5), `drain`/`ConsoleNotifier`/`format_notification` (Task 8).
- Produces: `def create_app(store: SqliteStateStore, org: OrgConfig, notifier: Notifier) -> FastAPI`, with endpoints per spec §15:
  - `POST /rules` (body `Rule`) → 201 + normalized rule; 409 if `rule_id` exists.
  - `GET /rules?owner_id=`, `GET /rules/{id}` (404 if missing).
  - `PATCH /rules/{id}` (body: any subset of `scope`, `params`, `remind_every_min`, `enabled`; `params` replaces the stored params) → merged rule run through `engine.upsert_rule`.
  - `DELETE /rules/{id}` → 204.
  - `RuleValidationError` → 422 `{"field": ..., "reason": ...}`. Every mutating call drains the outbox after the engine call.
  - `GET /alarms?status=&owner_id=`, `GET /notifications?owner_id=` (JSON, newest first). Alarms serialize flat: `customer_id` and `entity_id` instead of a nested `key`; datetimes as ISO strings.
  - `GET /` → minimal HTML table of notifications (time, kind, owner, title, detail) using `format_notification` fields.
- CLI: `python -m notifications serve [--db notif.db] [--org seed/org.json] [--port 8000]` runs uvicorn; it does not ingest events.

- [ ] **Step 1: Write the failing tests** (TestClient over a store produced by `run_replay` into `tmp_path`)

```python
def test_list_open_alarms_for_owner(client):
    body = client.get("/alarms", params={"status": "open", "owner_id": "lead_maria"}).json()
    assert {(a["rule_id"], a["entity_id"]) for a in body} >= {("r_team_adherence", "a_88"), ("r_team_long_call", "a_07")}

def test_pause_via_patch_emits_closed(client):
    client.patch("/rules/r_team_long_call", json={"enabled": False})
    kinds = [n["kind"] for n in client.get("/notifications").json()[:2]]
    assert kinds == ["closed", "closed"]                       # a_07 and a_23 were open

def test_patch_invalid_params_rejected_and_rule_unchanged(client):   # Review Focus #4
    r = client.patch("/rules/r_billing_at_risk", json={"params": {"threshold_pct": 80, "clear_pct": 90}})
    assert r.status_code == 422 and r.json()["field"] == "params"
    assert client.get("/rules/r_billing_at_risk").json()["params"]["clear_pct"] == 70

def test_create_and_delete_rule(client):
    r = client.post("/rules", json={"rule_id": "r_vip", "owner_id": "lead_maria", "template": "queue_backlog",
                                    "scope": {"queues": ["vip"]}, "params": {"max_waiting": 5}})
    assert r.status_code == 201 and r.json()["params"]["clear_at"] == 0
    assert client.delete("/rules/r_vip").status_code == 204 and client.get("/rules/r_vip").status_code == 404

def test_index_page_lists_notifications(client):
    assert "a_07 on_call ≥ 45 min" in client.get("/").text
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_api.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement** `api.py` and the `serve` subcommand. The app builds one `Engine(store, org)` at startup.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -v` — Expected: all PASS. Smoke test: replay into `/tmp/demo.db`, then `serve --db /tmp/demo.db`, open `http://localhost:8000/`, confirm the table renders.
- [ ] **Step 5: Write `README.md`**: setup, the replay and serve commands, a restart demo (`--stop-after 45`, then rerun), where the design doc is, and a placeholder section "Write-up" pointing to spec §19.
- [ ] **Step 6: Commit** `feat: rules/alarms/notifications API and serve command`.

---

## Stretch (only if time remains; spec §18a)

### Task 11: Acknowledge alarms
- `Engine.ack(alarm_id: str) -> None` sets `next_reminder_at = None` on an open alarm (404/`KeyError` if not open); `POST /alarms/{alarm_id}/ack` → 204.
- Test: after ack, advancing past the next due time emits no reminder; a later clear still emits `resolved`.
