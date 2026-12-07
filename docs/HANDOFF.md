# Implementation Handoff Log

Shared catch-up notes for everyone (human or agent) building this system. Read this before starting a task; append to it when you finish one.

- **Design:** [`docs/DESIGN.md`](DESIGN.md) and [`docs/DESIGN-DETAILS.md`](DESIGN-DETAILS.md). The original spec and task plan were working documents and are not in the repo; "spec §N" below refers to their sections.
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

## Task 3 — Rule templates
**Built:** `notifications.templates` package: `Evaluation`, `NO_OPINION`, `Template` protocol, four templates, params models, `REGISTRY`.
**Public interfaces (exact names/signatures others use):**
- `from notifications.templates import REGISTRY, NO_OPINION, Evaluation, Template, QueueSlaParams, QueueBacklogParams, AdherenceParams, StateDurationParams`.
- `Template.evaluate(params, entity, now) -> Evaluation`; `Template.describe(params, entity_id) -> str`; attrs `name, params_schema, entity_kind, watches`.
- `Evaluation(open, clear, condition_at, deadline, observed, observed_at)` frozen; `observed` uses `default_factory=dict`.
- `QueueSlaParams(threshold_pct).model_dump() == {"threshold_pct": 80, "clear_pct": 70}`; `QueueBacklogParams(max_waiting=20).clear_at == 15`.
**Decisions / deviations from the plan:**
- Ranges: `threshold_pct` default 100, 1..200; `max_waiting` >= 1; `clear_pct`/`clear_at` >= 0.
- Derived defaults: `clear_pct = max(0, threshold_pct-10)`, `clear_at = max(0, max_waiting-5)`; cross-field `clear < open` raises `ValidationError`. Both fields are `int | None` in the schema, filled by an after-validator.
- SLA: open if `wait*100 >= sla*threshold_pct`, clear if `wait*100 < sla*clear_pct`. Backlog: open if `tickets > max_waiting`, clear if `tickets <= clear_at`.
- `AdherenceParams.min_minutes` and `StateDurationParams.min_minutes` must be > 0.
- Agent `observed_at` is the last ts of `adherence_check` / `agent_state_change`; adherence clear case has no `condition_at`.
- `watches`: queue templates `{"queue_snapshot"}`, adherence `{"adherence_check"}`, state duration `{"agent_state_change"}`.
**Gotchas for later tasks:** observed keys: `longest_wait_sec, sla_target_sec, threshold_pct, clear_pct` / `tickets_waiting, max_waiting, clear_at` / adherence open or deadline: `violation_start, min_minutes` (clear: only `in_violation: False`) / `current_state, state_since, state, min_minutes`. Unknown current state (no state change yet) is `NO_OPINION`.
**Test helpers added (where):** `tests/test_templates.py` local: `queue`, `queue_tix`, `agent_violating`, `agent_in`, `agent_unknown` (built via `new_entity`/`apply_event`).

## Task 4 — Rules and org config
**Built:** `notifications.rules`: org config, rule/scope models, validation, scope resolution.
**Public interfaces (exact names/signatures others use):**
- `Group(lead_id, agent_ids)`, `OrgConfig(queues, groups)`, `load_org(path: str) -> OrgConfig` (JSON in `OrgConfig` shape), `Scope(queues|agents|group)`, `Rule(rule_id, owner_id, template, scope, params={}, remind_every_min=15 (>=5), enabled=True)`.
- `RuleValidationError(field, reason)`; `str()` is `"<field>: <reason>"`.
- `validate_rule(rule, org) -> Rule` (copy, `params` = params model `model_dump()`); `resolve_scope(rule, org) -> set[str]`; `params_model(rule) -> BaseModel`.
**Decisions / deviations from the plan:** validation order template -> params -> scope. Queue templates need a `queues` scope; agent templates accept `agents` or `group` only. Params reason is `"<field>: <msg>; ..."` from the pydantic errors. `Scope` with none or more than one field set raises `ValidationError`.
**Gotchas for later tasks:** `validate_rule` does not check `owner_id` otherwise; `resolve_scope` / `params_model` assume an already-validated rule (unknown template/group raises `KeyError`).
**Test helpers added (where):** `tests/conftest.py`: `org` fixture (queues billing/tier_2/vip; `team_maria`/`lead_maria` with 8 agents, `team_sam`/`lead_sam` with `a_99`).
**Fix round 1:** the four params models in `templates/*.py` now use `extra="forbid"`, so unknown/misspelled param keys raise `ValidationError` (surfaced as `RuleValidationError(field="params")` naming the key).

## Task 5 — Alarm records and SQLite store
**Built:** `notifications.alarms` (`Alarm`, `Notification` dataclasses, id helpers) and `notifications.store.SqliteStateStore` (schema per spec §12, one `isolation_level=None` connection).
**Public interfaces (exact names/signatures others use):**
- `Alarm`, `Notification`, `alarm_id_for(rule_id, entity_id, seq)` → `"{rule_id}:{entity_id}:{seq}"` where `seq = store.count_alarms(rule_id, key)` (changed in Task 6 fix round 1; was `condition_at`, which collided on reopen), `notification_id_for(alarm_id, kind, seq)`.
- `SqliteStateStore(path)`: `transaction()`, `mark_processed`, `get_entity/put_entity/list_entities(kind)`, `put_rule/get_rule/list_rules(owner_id=None, enabled_only=False)/delete_rule`, `get_open_alarm/put_alarm/count_alarms(rule_id, key)/open_alarms_for_rule/list_alarms(owner_id=None, status=None)/due_reminders(now, inclusive)`, `set_deadline/clear_deadline/clear_deadlines_for_rule/due_deadlines(now, inclusive)`, `add_notification/count_notifications/unsent_notifications/mark_sent/list_notifications(owner_id=None, limit=200)`, `get_position/set_position`.
**Decisions / deviations from the plan:**
- `rules` table stores the whole `Rule` as `rule_json` plus indexed `owner_id`/`enabled` (not the spec's split columns); controller ruling.
- Datetimes inside JSON dict fields (entity `fields`, `last_ts_by_type`, `observed`, `last_observed`) are encoded as `{"__dt__": iso}` and decoded back to aware datetimes. Column datetimes are `isoformat()` strings.
- Outbox `payload_json` holds `rule_id, entity_id, title, observed, observed_at, reason`.
- `transaction()` nests via a depth counter; writes outside it autocommit. `put_alarm` is an `ON CONFLICT(alarm_id)` upsert, so a second open alarm for the same rule/entity raises `sqlite3.IntegrityError`.
**Gotchas for later tasks:** `due_reminders`/`due_deadlines` compare ISO strings, so all datetimes must be UTC (`+00:00`). `list_alarms` orders by `opened_at, alarm_id`. A dict containing a literal single key `__dt__` would be misdecoded (not a real case).
**Test helpers added (where):** `tests/conftest.py`: `make_alarm(rule_id, entity_id, condition_hhmmss, **overrides)`.

## Task 6 — Engine: events, timers, lifecycle
**Built:** `notifications.engine.Engine` (spec §10 order of work, deadlines/reminders on event time, OPEN → RESOLVED, outbox writes) and `SqliteStateStore.savepoint()`.
**Public interfaces (exact names/signatures others use):**
- `Engine(store, org, templates=REGISTRY, source_id="replay")`; public `.store`, `.org`, `.watermark` (loaded from `get_position` on init).
- `handle_event(event, position) -> list[Notification]`, `skip(position) -> None`, `finish() -> list[Notification]` (each returns only notifications written during that call).
- Private, reusable for Task 7: `_route(event)`, `_isolated(rule_id, entity_id)` (savepoint + log + drop that rule's emitted notifications), `_evaluate_rule(rule, entity, now)`, `_apply(rule, entity, ev, now)`, `_open`, `_resolve(rule, alarm, now, reason, kind="resolved", ev=None)`, `_advance(now, inclusive)`, `_fire_reminder(rule, alarm, now)`, `_emit(...)`.
- `SqliteStateStore.savepoint()` context manager: `SAVEPOINT sp_n` / `RELEASE`; on exception `ROLLBACK TO` + `RELEASE`, re-raises.
**Decisions / deviations from the plan:**
- `_apply` has no `edit` flag (controller: reconciliation is Task 7); Task 7 adds whatever edit behavior it needs. `_resolve` already takes `reason`/`kind` and an optional `ev` (without one it reports the alarm's `last_observed`), so `closed`/`rule_edited` can reuse it.
- Rule isolation uses a SAVEPOINT per rule (evaluate + apply) and per reminder; a failure rolls back only that rule's writes and its in-memory emitted list. Deadline firing clears the deadline outside the savepoint, so a failing rule does not retry it forever.
- `now` for event-driven evaluation is the watermark; timers fired by `_advance(event.ts)` use `event.ts` as `now`/`emitted_at`.
- Resolve notifications carry `reason="cleared"`; `condition_at` = clearing evaluation's `condition_at` or `now`.
- If the transaction raises, the in-memory watermark is restored.
- Reminder slots are `condition_at + k*remind` (k >= 1), via pure helper `_next_slot(anchor, remind, after, inclusive)` in `engine.py`. On open, `next_reminder_at` = first slot strictly after `opened_at` (so a backdated open, e.g. a deadline fired late, gets no reminder in the same call). When reminders are due on a pass, exactly ONE reminder is emitted with `condition_at` = latest passed slot (= `last_notified_at`), and `next_reminder_at` = first slot not yet passed under the same strict/inclusive rule. A long event gap never produces a burst of stale reminders.
- `_fire_reminder(rule, alarm, now, inclusive)`.
**Gotchas for later tasks:**
- Params come from `params_model(rule)`, which reads the global `REGISTRY`; a custom `templates=` mapping must use names also in `REGISTRY` (tests use `monkeypatch.setitem(REGISTRY, ...)`).
- Alarm ids are `rule:entity:n` (n = alarms already stored for that rule/entity), so each open → resolve lifecycle has its own row; a reopen never revives a resolved row. Task 7 should keep this (deleting alarm rows would make ids repeat).
- Task 7: if an edit changes `remind_every_min`, slots re-anchor on `condition_at` with the new interval; recompute `next_reminder_at` with `_next_slot(alarm.condition_at, remind, now, inclusive=True)` (or as the Task 7 brief says) and note the choice.
- `_advance` skips due deadlines whose rule is missing/disabled (and clears them); reminders for an alarm whose rule row is gone are logged and skipped (Task 7 closes alarms on delete).
**Test helpers added (where):** `tests/conftest.py`: `engine` fixture (`Engine` over `:memory:` with `org`), `add_rule(engine, rule_id, template, *, queues=None, agents=None, group=None, params=None, owner="lead_maria", remind_every_min=15)` (stores via `put_rule(validate_rule(...))`, returns `[]`; Task 7 switches to `engine.upsert_rule`), `kinds(notifs)`.

## Task 7 — Engine: rule changes
**Built:** `Engine.upsert_rule` / `Engine.delete_rule` with reconciliation of alarms and deadlines against stored entity state at the watermark (spec §10 "Rule changes").
**Public interfaces (exact names/signatures others use):**
- `Engine.upsert_rule(rule: Rule) -> list[Notification]`: `validate_rule` first (raises `RuleValidationError` before any write), then store + reconcile in one unit of work; covers create, edit, pause (`enabled=False`) and re-enable. With `watermark is None` it only stores the rule.
- `Engine.delete_rule(rule_id: str) -> list[Notification]`: open alarms → `closed` / `rule_deleted`, deadlines cleared, rule row deleted; alarm rows kept. Unknown id → `KeyError`.
- Private: `_reconcile(old, rule, now)`, `_keep(old, rule, alarm, ev, now)`.
**Decisions / deviations from the plan:**
- Kept alarms: `next_reminder_at` is recomputed only if `remind_every_min` changed, as `_next_slot(condition_at, new_remind, now, inclusive=False)` (controller ruling; the brief's `last_notified_at + remind` would break the condition_at anchoring). `last_observed` is refreshed from the re-evaluation, silently.
- `closed` / `rule_edited` notifications have `condition_at` = watermark; `rule_edited` resolves carry the re-evaluation's observed values.
- Closing notifications (pause, scope-out, `rule_edited`) are titled with the rule the alarm was opened under (the pre-edit rule), so a lead sees "billing SLA ≥ 100%" resolve, not the new threshold.
- No per-rule savepoint isolation in reconcile: any exception aborts the whole upsert/delete (nothing written, watermark and emitted list restored) so the API can report it.
**Gotchas for later tasks:**
- `upsert_rule` / `delete_rule` return only that call's notifications; they are also in the outbox, so the API/drain need not forward the return value separately.
- Reminder cadence after an interval change can skip already-passed slots under the new interval (no burst), consistent with `_fire_reminder`.
- `SqliteStateStore` has no `close()`; with `-W error` a `ResourceWarning` for a GC'd in-memory connection can surface (nondeterministic, not seen in a normal run).
**Test helpers added (where):** `tests/conftest.py` `add_rule` now calls `engine.upsert_rule(...)` and returns its notifications.

## Task 8 — Outbox drain and console notifier
**Built:** `notifications.outbox`: `Notifier` protocol, `ConsoleNotifier`, `format_notification`, `drain`.
**Public interfaces (exact names/signatures others use):**
- `Notifier.send(n, text) -> None`; `ConsoleNotifier(log_path: str | None = None)` prints `text` (flushed) and appends `text + "\n"` to `log_path` if given.
- `format_notification(n) -> str`: `[HH:MM:SS] {KIND:<8} {owner_id} · {title} · {detail}`; time is `condition_at`; detail is `k=v` pairs (insertion order, `", "`-joined; datetimes as `HH:MM:SS`); ` (as of HH:MM:SS, {age}m ago)` when `observed_at` is set; ` reason=…` on resolved/closed when reason is set and not `cleared`.
- `drain(store, notifier) -> int`: delivers unsent in the store's order (`emitted_at, rowid` = emission order; no re-sorting by id), sends then `mark_sent(id, n.emitted_at)` one by one; if `send` raises, drain stops and re-raises (earlier ones stay marked; the failed one is resent next drain).
**Decisions / deviations from the plan:** no wrapping transaction around drain (send-then-mark per item, at-least-once).
**Gotchas for later tasks:** an empty `observed` with no `observed_at` leaves a trailing `" · "` in the line.
**Test helpers added (where):** `tests/conftest.py`: `make_notification(**overrides)` (unique ids), `FakeNotifier(sent)` appending `(n, text)`; `tests/test_outbox.py` local `store` fixture.

## Task 9 — Replay, seed config, golden and restart tests
**Built:** `notifications.replay` (file source + resumable `run_replay`), `python -m notifications replay` CLI, `seed/org.json`, `seed/seed_rules.json`, golden/restart tests.
**Public interfaces (exact names/signatures others use):**
- `FileReplaySource(path, start_after)`: iterates `(position, line)`, 1-based, skipping positions `<= start_after`.
- `load_rules(path) -> list[Rule]` (seed file is a JSON list of `Rule` dicts).
- `run_replay(events_path, rules_path, org_path, db_path, notifier, stop_after=None) -> SqliteStateStore`; source id `"replay"` (`replay.SOURCE_ID`).
- CLI: `python -m notifications replay EVENTS --rules R --org O [--db notifications.db] [--stop-after N] [--log PATH]`; `main(argv)` in `__main__.py` with argparse subparsers (`dest="command"`), for Task 10 to add `serve`.
**Decisions / deviations from the plan:**
- Seed rules are upserted via `engine.upsert_rule` only when `store.get_rule(id)` is None, so a resumed db keeps edits/pauses. `drain` runs after seeding, after every line, and after `finish()`.
- `stop_after` counts lines (parsed or skipped) handled in this call; the check happens before reading the next line, so a run whose source is exhausted at exactly N still calls `finish()`.
- Unparseable lines: `logging.getLogger("notifications.replay").warning("skipping unparseable line %d: ...")` + `engine.skip(position)`.
- Golden EXPECTED has 28 notifications. The a_19 adherence reminder is at 10:00 (the 09:45 open + 15 min). The brief's original 09:55/10:05 rows came from a hand-derivation error, and the controller corrected them.
**Gotchas for later tasks:**
- Console output is in emission order, not strictly `condition_at` order: a reminder due at a slot fires on the first event strictly after it, so a 10:25:30 open can print before 10:25:00 reminders.
- Re-running the replay on a finished db delivers nothing (position is at the end, outbox drained).
- The sample data has one stale vip snapshot (evt_01HXYZ096, logged by the engine) and one duplicate event id (evt_01HXYZ050 on line 95).
**Test helpers added (where):** none shared; `tests/test_replay_golden.py` local `_replay`, `_golden`.

## Task 10 — HTTP API, serve command, README
**Built:** `notifications.api.create_app`, `serve` subcommand, `README.md`, `tests/test_api.py`.
**Public interfaces (exact names/signatures others use):**
- `create_app(store, org, notifier) -> FastAPI`; endpoints `POST/GET /rules`, `GET/PATCH/DELETE /rules/{id}`, `GET /alarms`, `GET /notifications`, `GET /` (HTML).
- CLI: `python -m notifications serve [--db notifications.db] [--org seed/org.json] [--host 127.0.0.1] [--port 8000]`.
**Decisions / deviations from the plan:**
- `SqliteStateStore` connection opens with `check_same_thread=False`; the app serializes all store/engine access with one `threading.Lock` (sync endpoints run in a threadpool).
- PATCH uses `RulePatch` (all-optional, `extra="forbid"` → 422), merged onto the stored rule, then `engine.upsert_rule`. `RuleValidationError` → 422 `{"field","reason"}`; unknown rule 404; duplicate POST 409.
- Alarms serialize flat (`customer_id`, `entity_id`, no `key`); datetimes ISO strings. HTML page has no JS; cells escaped.
**Gotchas for later tasks:** the Starlette `httpx` TestClient deprecation warning is silenced by a narrow `filterwarnings` entry in `pyproject.toml` (no `httpx2` dependency). `serve` prints drained notifications via `ConsoleNotifier`.
**Test helpers added (where):** `client` fixture in `tests/test_api.py`.

## Final fix wave — whole-branch review findings
**Built:** fixes for the final review: whole-rule validation, non-empty scopes, plain-English notification details, due-time-ordered timers, duplicate warnings, one API error shape, routing that survives org edits, restart-test precondition, spec status.
**Public interfaces (exact names/signatures others use):**
- `rules.parse_rule(data: dict) -> Rule`: pydantic errors → `RuleValidationError(field=<first loc>, reason)`. `validate_rule` calls it first (on `rule.model_dump()`), so a `model_copy(update=...)` rule with e.g. `remind_every_min=1` is rejected. The API's PATCH merges via `parse_rule({**stored.model_dump(), **patch.model_dump(exclude_unset=True)})`; `RulePatch.remind_every_min` has `ge=5`.
- `Scope.queues` / `Scope.agents` have `min_length=1`; `Scope.group` `min_length=1`.
- `Template.summarize(params, observed) -> str` (one plain-English line; `""` for empty observed) and `Template.at_open(observed) -> str | None` (headline value for "was X at open"; `None` for agent templates). Helpers `clock(dt)` (HH:MM, or HH:MM:SS when seconds ≠ 0) and `number(x)` in `templates/base.py`.
- `Notification.detail: str = ""` (persisted in outbox `payload_json`; `observed` kept). `Alarm.opened_observed: dict` (new column `alarms.opened_observed_json`, set on open).
- `outbox.reason_suffix(n) -> str`; `format_notification(n)` = `[HH:MM:SS] KIND owner · title[ · detail][ reason=…]`.
- Engine private: `_advance` merges due deadlines and reminders sorted by due time (deadline first on a tie), via `_fire_deadline(rule_id, key, now)` / `_due_reminder(alarm, now, inclusive)`; `_detail(...)` builds the detail at emit time.
- API: `RequestValidationError` → 422 `{"field": <first loc after "body">, "reason": <msg>}`.
**Decisions / deviations from the plan:**
- Detail = `summarize` + ` (as of HH:MM:SS, Nm ago)` for queue templates only (agent values are start times, current by construction) + `; was <at_open> at open` on reminders. Agent templates return `None` from `at_open`, since their opening value (a start time) cannot differ from the current one while the alarm is open.
- `summarize` takes thresholds from `params` (the rule the notification is titled with), values from `observed`.
- `_advance` fetches due timers once: a deadline firing at `now` can only open an alarm whose first reminder is after `now`, so nothing new becomes due in the same pass. A reminder whose alarm was resolved earlier in the pass is skipped (re-read with `get_open_alarm`).
- Duplicates log at WARNING; README now says the replay prints two warnings.
- `_route` catches errors from `resolve_scope` per rule, logs a WARNING naming the rule, and skips it.
**Gotchas for later tasks:**
- Databases created before this wave lack `alarms.opened_observed_json` (`CREATE TABLE IF NOT EXISTS` doesn't migrate them). Delete old `*.db` files and replay again.
- Replay output is now in due-time order within each advance; the 10:25:00 reminders print before the 10:25:30 open. Emission order across advances is unchanged.
- The Task 8 gotcha about a trailing `" · "` is gone: empty detail renders no separator.
**Test helpers added (where):** none (conftest `make_notification` accepts `detail=` through `**overrides`).
