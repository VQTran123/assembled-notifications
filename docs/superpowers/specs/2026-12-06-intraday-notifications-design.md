# Intraday Notification System — Design

Status: final (implemented) · 2026-12-06 · rev 2 (after feasibility audit and production-patterns research)

Calls marked **(call)** were made by Claude during design and have not been explicitly confirmed; everything else was decided in the brainstorm (`brainstorm.md`) or the review that followed.

## 1. Intent

Operations team leads oversee queues and groups of agents and need to react quickly when things go wrong during the day: a queue backing up, an agent drifting off schedule, a call running far too long. They can't watch dashboards all day. This system lets each lead define the conditions they care about as rules, evaluates those rules against Assembled's live event stream, and notifies the lead once per real problem: when it starts, periodically while it persists, and when it resolves.

This is a take-home for Assembled. The graders weigh product thinking and scope, systems design at scale, code quality and tests, and judgment with AI. A smaller, sharper system beats a sprawling one, so the build is a focused prototype and anything production-only is explained in the write-up rather than built (§19).

## 2. Audience

**Team leads** are the primary and only audience for this build. They have the richest set of actionable rules (queue health plus the behavior of their own agents) and the strongest "react now" need.

Out of scope, noted as next steps: agent-facing self-notifications, and head-of-support digests.

## 3. Definitions

- **Rule** — a contract between a user and the system that, when breached, raises an alarm. Rules have an owner and apply to queues, agents, or groups the owner leads.
- **Entity** — one thing a rule watches: a queue or an agent, identified by `(customer_id, entity_id)`. Every event is about exactly one entity.
- **Alarm** — an open problem for one `(rule, entity)` pair. Lifecycle: `OPEN` → `RESOLVED`. At most one open alarm per `(rule, entity)` at a time.
- **Notification** — a message to the rule's owner about an alarm transition (`opened`, `reminder`, `resolved`, `closed`). It carries its reason: which rule, what was observed, and when.
- **Event time / watermark** — the system's only clock: the latest event `ts` seen. It never moves backwards and is persisted.

## 4. Requirements

### Functional
- **Configurable rules** — users can create, edit, pause and delete their own rules.
- **Timely detection** — alarms fire as soon as a rule's condition is met.
- **Signal over noise** — one ongoing problem is one alarm, not a notification per event.
- **Alarm visibility** — all notifications can be seen in a single location.
- **Alarm persistence** — alarms persist while the problem persists and stay open until resolution.
- **Data resilience** — duplicate, out-of-order and incomplete events must not cause false or missing notifications or crashes.

### Non-functional
- **Isolation** — one noisy customer, bad rule or flood of events cannot delay or break alarms for anyone else.
- **Durability** — ongoing alarms survive a crash or restart without losing or duplicating notifications.
- **Latency** — alarms reach the user within 1s of the rule's condition becoming true (including conditions that become true by time passing, with no event).
- **Scalability** — thousands of customers, millions of events per day.

**Latency in the prototype:** the prototype has no wall clock; time advances with event time (§10). Event-driven conditions fire on the event that makes them true. Time-based conditions and reminders fire on the first event at or after their due time, and record the true due time as `condition_at`. A live clock ticking the same `advance(now)` call is the production follow-up (§19); no engine change is needed for it.

### Non-goals
- Agent-facing rules, executive digests, escalation chains.
- Real Slack/email/push delivery (stubbed), auth, multi-tenancy plumbing, deployment.
- Rules that combine several entities (e.g. "more than 3 of my agents out of adherence").
- A live wall clock (see above).

### Anti-goals
- A system that fires on every snapshot while a problem persists, or flaps open/resolved around a threshold. Technically correct, practically muted by the user.
- Rules a non-technical lead can't understand or can misconfigure into nonsense.

## 5. Input data

Three event types arrive on a pushed stream (see `instructions.md` for full schemas): `queue_snapshot` (~every 30s per queue), `agent_state_change` (on transition), `adherence_check` (~every 60s per agent).

The sample `events.jsonl` (96 lines, 09:00–10:30, queues billing/tier_2/vip, 8 agents) contains mess the system must handle:
- `evt_01HXYZ050` is redelivered at line 95 with a different ts (09:36:30 vs 09:36:00): a duplicate that is also out of order. Dedupe by `event_id` must run before any ts-based check.
- `evt_01HXYZ096` (vip snapshot, 09:49) arrives after the 10:30 events: stale, dropped.
- `evt_01HXYZ073` has `queue_ids: null`, `evt_01HXYZ074` has `queue_ids: []`. `queue_ids` is optional and unused by evaluation; these events must still be processed (dropping evt_073 would lose a_05's transition to `on_call`).
- `evt_01HXYZ068` has a null `volume_forecast_next_15m` (unused field; must not fail parsing).
- a_23's adherence check at 10:15:30 has `in_violation=true` with null `violation_started_at`.
- `evt_01HXYZ095` does not exist (id gap); nothing to handle.

## 6. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| A | **Event-driven evaluation + deadlines.** Each event is routed to rules that watch its entity; each `(rule, entity)` has an alarm state machine. Time-based conditions store a deadline that the clock fires if no event cancels it. | Lowest latency; work scales with events, not rules. Must persist alarm state and deadlines. | **Chosen** |
| B | **Periodic sweep.** Keep latest entity state; every N seconds evaluate all rules. This is what Prometheus, Grafana and Datadog do. | Simplest; timers come free. Cost scales with rules × entities per tick even when nothing changes; latency bounded by tick interval, at odds with the 1s requirement. | Rejected |
| C | **Stream framework** (Flink / Kafka Streams). | Provides partitioning, timers and checkpointed state properly. Too heavy for a take-home and hides the interesting logic in config. | Named in write-up as the production home for A |

Interface approaches considered:
- **Static hand-edited JSON config** — rejected as the user interface: can't support self-service create/edit/pause/delete or runtime changes. JSON is kept as the rule *format*.
- **Whole system as an embeddable library** — rejected: alarm state would fragment across consuming apps, breaking single-location visibility, duplicating alarms for the same problem, and pushing durability onto every consumer. Instead the **engine** is a pure library, wrapped by a service.
- **General rule engine** (Drools/Rete, Esper CEP) — rejected: expressive but not authorable by non-technical leads (anti-goal).

## 7. Architecture

```
events in ──► [ ingest ──► engine (pure library) ──► store ] ──► outbox drain ──► notifications out
  (EventSource:                 ▲                      │                          (console log +
   file replay now,        rules API (JSON)            └── /alarms, /notifications   /notifications page)
   message queue in prod)
```

- **EventSource** (interface) — yields parsed events with a position. Prototype: `FileReplaySource` over `events.jsonl` (position = line number). Production: message-queue consumer (position = offset).
- **Engine** (pure library) — `handle_event(event) -> [Transition]` and `advance(now) -> [Transition]`. No database, network or wall clock inside; `now` is always an input. Reads and writes state only through a `StateStore` protocol.
- **StateStore** — one implementation, `SqliteStateStore`. Unit tests use SQLite `:memory:`. The protocol stays as the seam for a production store.
- **Outbox drain** — after each commit, unsent outbox rows are delivered to a `Notifier` (stub: console + log file) and marked sent. Inline in the same process. A separate delivery stage partitioned by owner is the production shape (write-up).
- **Rules API** — CRUD over rules with schema validation.

## 8. Rule model and org config

Rules are JSON data validated against a per-template schema on write. **(call)** Example:

```json
{
  "rule_id": "r_billing_sla",
  "owner_id": "lead_maria",
  "template": "queue_sla",
  "scope": {"queues": ["billing"]},
  "params": {"threshold_pct": 100},
  "remind_every_min": 15,
  "enabled": true
}
```

- **Scope** is exactly one of `{"queues": [...]}`, `{"agents": [...]}`, `{"group": "<group_id>"}`. Queue templates accept only `queues`; agent templates accept `agents` or `group`.
- **Org config** — a static `org.json` **(call)** lists known `queues`, and `groups` as `group_id -> {lead_id, agent_ids}`. No management API for it.
- **Ownership** — a rule may only reference a group its owner leads, and an `agents` scope may only list agents in groups the owner leads. Queues are visible to all leads.
- **`remind_every_min`** — reminder cadence for open alarms; default 15, min 5. **(call)**
- **Validation** rejects unknown templates, missing/out-of-range params, wrong scope kind, unknown queues/groups/agents, and agents outside the owner's groups. Errors name the field and the reason.

## 9. Templates

Each template is a small class implementing one interface **(call)**:

```python
class Template(Protocol):
    name: str
    params_schema: type[BaseModel]
    entity_kind: Literal["queue", "agent"]
    watches: set[EventType]
    def evaluate(self, rule, entity_state, event: Event | None, now) -> Evaluation
    # event=None means "evaluate from stored entity_state" (rule enabled/created/edited).
    # Evaluation = open (bool), clear (bool), observed values for the message,
    # and an optional deadline at which the condition will become true without another event.
```

The engine never branches on template name; adding a template means adding a class and registering it.

| Template | Params (defaults) | Watches | Opens when | Clears when (hysteresis) |
|---|---|---|---|---|
| `queue_sla` | `threshold_pct` (1–200, 100), `clear_pct` (default `threshold_pct − 10`) | `queue_snapshot` | `longest_wait_sec >= sla_target_sec × threshold_pct/100` | `longest_wait_sec < sla_target_sec × clear_pct/100` |
| `queue_backlog` | `max_waiting` (≥1), `clear_at` (default `max(0, max_waiting − 5)`) | `queue_snapshot` | `tickets_waiting > max_waiting` | `tickets_waiting <= clear_at` |
| `agent_adherence` | `min_minutes` (≥1) | `adherence_check` | `in_violation` and `now − violation_start >= min_minutes` | a check with `in_violation=false` |
| `agent_state_duration` | `state`, `min_minutes` (≥1) | `agent_state_change` | current state = `state` and `now − state_since >= min_minutes` | agent changes to a different state |

- **Hysteresis (queue templates).** An open alarm stays open until the value drops past the clear threshold, not merely back under the open threshold. Between the two thresholds nothing changes. This mirrors Datadog recovery thresholds. In the sample data it stops the billing 80% rule from resolving at 10:15 (90s) and reopening at 10:16 (110s). Agent templates don't need it: their clear signal is a discrete state change, not a noisy number. Validation requires `clear_pct < threshold_pct` and `clear_at < max_waiting`.
- **Thresholds are inclusive** (`>=`) for time and SLA comparisons; backlog uses `>` to match the prompt's "more than 20 tickets waiting."
- **At risk vs breached:** a lead creates two `queue_sla` rules (e.g. 80 and 100). **(call)** One template = one condition. Suppressing the 80% alarm while the 100% one is open (inhibition) is a write-up item.

### Time-based conditions
`agent_adherence` and `agent_state_duration` become true by time passing. When the start time is known but the threshold hasn't elapsed, the template returns a **deadline** (`violation_start + min_minutes`, or `state_since + min_minutes`). The engine stores it; `advance(now)` opens the alarm when `now >= deadline`. An event that makes the condition false clears the deadline. Example: a_11's call crosses 45 min at 09:55; the only event about it arrives at 10:20.

### Agent state tracking
- `state_since` is the `ts` of the latest applied `agent_state_change`. Before the first one is seen, the agent's state is unknown and `agent_state_duration` has no opinion. **(call)**
- `violation_start` = `violation_started_at` from the check. If that is null on a violating check, fall back to `violation_first_seen` (the `ts` of the first violating check in the current run of violations), else the event's own `ts`. **(call)** `violation_first_seen` is set on the first violating check and **cleared** on any check with `in_violation=false`, so a later violation never reuses an old start. a_23 at 10:15:30 is the test case.

## 10. Engine and alarm lifecycle

Per `(rule, entity)`:

```
            open condition (or deadline reached)
   (none) ───────────────────────────────────────► OPEN ──emit opened
                                                     │
                 now >= next_reminder_at             │──emit reminder (latest values + data age)
                                                     │
                 clear condition                     ▼
                                                  RESOLVED ──emit resolved
            rule paused / deleted ───────────────► RESOLVED ──emit closed (reason)
```

**Order of work for each event** (all in **one transaction**, together with the stream position and watermark):
1. Dedupe by `event_id`; skip if seen.
2. If `event.ts` > watermark: `advance(event.ts, inclusive=False)`, firing deadlines then reminders due **strictly before** `event.ts`, and raise the watermark to `event.ts`.
3. Staleness check per `(entity, event type)`; drop and log if older.
4. Update `entity_state`.
5. For each enabled rule whose template watches this event type and whose scope includes this entity: evaluate → apply transition → write outbox rows. Each rule's evaluation is wrapped so an exception is logged against that rule and skipped; it never aborts the event for other rules (isolation).

At **end of input**, `finish()` runs `advance(watermark, inclusive=True)`, firing anything due exactly at the last timestamp.

Timers due at instant T fire only once time has moved *past* T (a later event, or end of input), so every event at T, in any file order, is applied first. A queue that recovers at exactly the reminder time resolves; it does not get a reminder and then a resolve, whichever order same-timestamp events arrive in.

- **Reminders** carry the latest observed values and their age ("still breaching: oldest wait 260s as of 09:45, 3 min ago; was 130s at open"). Stale numbers are never shown as current.
- **Signal over noise:** while OPEN, further open-condition evaluations update `last_observed` but emit nothing.
- **Notification timestamps:** `condition_at` (when the condition became true, e.g. the deadline 09:55) and `emitted_at` (watermark when emitted). Without a live clock these can differ by up to one event gap.
- **End of input:** deadlines and reminders due after the last event don't fire, since no time has passed in the data (e.g. a_42's 10:33 deadline). The golden test asserts this.

### Rule changes
- **Pause** (`enabled=false`) and **delete:** open alarms resolve with reason `rule_paused` / `rule_deleted`, and a `closed` notification is sent so the lead never has an "opened" with no ending. Pending deadlines are dropped. Delete keeps alarm history.
- **Create / enable:** the rule is evaluated against current `entity_state` for every in-scope entity (`event=None`), setting deadlines from stored `state_since` / violation start. Otherwise an agent already 40 minutes into a call would get no deadline until their next event.
- **Edit:** the rule is re-evaluated against current state. Open alarms whose condition still holds under the new params stay open with no new notification; those that no longer hold resolve with reason `rule_edited`. Entities newly in scope are evaluated as on create. Deadlines are recomputed. **(call)**

## 11. Data resilience

- **Duplicates:** `processed_events(event_id)` checked first. The redelivered `evt_01HXYZ050` is skipped. Production: bounded retention window.
- **Out-of-order:** each entity keeps `last_event_ts` **per event type**. An event older than that for the same entity and type is **dropped as stale** and logged. Snapshots and checks are state reports, so an older one carries no new information; an older state change would corrupt `state_since`. Per type, so near-simultaneous events of different types for the same agent don't reject each other. **(call)**
- **Incomplete:** events are parsed with pydantic; fields not used by evaluation (`queue_ids`, `volume_*`, `agents_*`) are optional. Unparseable lines or missing *required* fields are logged and skipped, never a crash.
- **Watermark:** a late event never moves time backwards. Known limitation (write-up): an event with a far-future `ts` would jump the watermark and fire deadlines early. Production would clamp the watermark to wall clock plus allowed skew.

## 12. Storage (SQLite)

```
rules            (rule_id PK, owner_id, template, scope_json, params_json, remind_every_min, enabled, updated_at)
entity_state     (customer_id, entity_id, kind, state_json, state_since, violation_first_seen,
                  last_ts_by_type_json, PK(customer_id, entity_id))
alarms           (alarm_id PK, rule_id, owner_id, customer_id, entity_id, status, condition_at, opened_at,
                  last_notified_at, next_reminder_at, resolved_at, resolve_reason, last_observed_json,
                  last_observed_at)
                  -- partial unique index: one OPEN per (rule_id, customer_id, entity_id); index on next_reminder_at
deadlines        (rule_id, customer_id, entity_id, due_at, PK(rule_id, customer_id, entity_id)), index on due_at
outbox           (notification_id PK, alarm_id, owner_id, kind, payload_json, condition_at, emitted_at, sent_at)
                  -- notification_id = alarm_id + kind + sequence; the delivery idempotency key
processed_events (event_id PK)
stream_position  (source_id PK, position, watermark)
```

`owner_id` is copied onto alarms so `/alarms?owner_id=` works after a rule is deleted. `customer_id` is a constant `"default"` in the prototype (multi-tenancy out of scope) but is in every key so partitioning works unchanged.

Timers are rows, not in-memory structures: `advance(now)` runs `SELECT ... WHERE due_at <= now` and the same on `alarms.next_reminder_at`. Nothing needs rebuilding on restart.

## 13. Durability

1. **State, position and watermark commit together.** Each event's state changes, alarm changes, outbox rows, new stream position and watermark are one transaction. A crash keeps all of it or none; restart resumes from the stored position with matching state and clock.
2. **Reprocessing is idempotent.** Re-delivering an event hits `processed_events` or finds the alarm already OPEN, so no new transition.
3. **Outbox.** The engine never sends. The drain delivers unsent rows and marks `sent_at`; a crash between send and mark can resend once, so each notification carries `notification_id` for downstream dedupe. On startup, unsent rows are drained first.
4. **Clock on restart.** The clock resumes from the stored watermark. No wall-clock time enters the system, so a restarted run produces exactly the same notifications as an uninterrupted one.

## 14. Scalability

- **Partitioning:** the event stream is hashed by `(customer_id, entity_id)`. One entity's events go to one partition, processed in order by one worker, so no locks or cross-worker coordination. Entity state, alarms and deadlines are keyed by entity and move with the partition. On worker failure, another takes over its partitions and resumes from the committed position and watermark.
- **Rules are replicated, not partitioned:** small and slow-changing; each worker caches rules for its customers and refreshes on change.
- **Notification delivery** is a separate stage partitioned by owner in production, so slow delivery never back-pressures evaluation.
- **Why not partition by customer alone:** one large customer would become a hot partition. Entity-level hashing spreads it. Isolation from noisy customers is handled by per-customer rate limits and dedicated partitions for the largest customers (write-up). Within a worker, per-rule exception handling (§10) keeps one bad rule from breaking others.
- **Constraint:** every template must be decidable from a single entity's events. Cross-entity rules need a second aggregation stage keyed by rule/owner. Future work.
- **Sizing:** the prompt says millions of events/day, but realistic cadences imply more. 1,000 customers × 200 agents × one adherence check per minute ≈ 290M events/day (~3,300/s average, ~10k/s peak), plus queue snapshots and state changes. Entity state is a few hundred thousand to a few million rows. That's a modest number of partitions for a keyed stream processor, and per-event work here is a handful of indexed reads and writes.
- **Production:** approach A on Flink/Kafka Streams (keyed state + checkpointed offsets + event-time timers + a processing-time clock) with Postgres for alarms/outbox.

The prototype is a single process. It demonstrates the partition-ready design (keys, idempotency, state behind an interface, a persisted clock) rather than running distributed.

## 15. Service surface

**(call)** Python 3.12, FastAPI, pydantic v2, SQLite (stdlib `sqlite3`), pytest.

- `POST /rules`, `GET /rules?owner_id=`, `GET /rules/{id}`, `PATCH /rules/{id}` (params, scope, `enabled`), `DELETE /rules/{id}`. 422 on validation failure with the reason.
- `GET /alarms?status=open&owner_id=`: current and past alarms.
- `GET /notifications?owner_id=`: recent notifications, newest first. Plus a minimal HTML page at `/` listing them.
- Console/log notifier prints one line per notification, e.g.
  `[09:55:00] OPENED  lead_maria · "a_11 on_call > 45 min" · a_11 on_call since 09:10 (45m)`.
- CLI:
  - `python -m notifications replay events.jsonl --rules seed_rules.json --org org.json [--db notif.db]` runs the replay (clock advanced by event time), drains notifications to the console, and leaves state in the db.
  - `python -m notifications serve [--db notif.db]` starts the API over that db: read alarms/notifications and manage rules. It does not ingest events. Rule changes made here are evaluated against stored entity state (§10) at the stored watermark. **(call)**

## 16. Testing

- **Template unit tests** — each open condition, boundary (exactly at threshold), hysteresis band (no change between open and clear thresholds), clear, deadline calculation, and `event=None` evaluation.
- **Engine tests** — open once / no repeat while open / reminder cadence with data age / resolve; event-before-timer ordering at the same instant; pause and delete send `closed`; edit keeps still-true alarms open silently; create on an agent mid-call sets a deadline; deadline fires via `advance` with no event; event cancels deadline; an exception in one template doesn't affect another rule.
- **Resilience tests** — duplicate skipped; stale event dropped (per entity and type); `queue_ids: null` processed; null `violation_started_at` fallback and `violation_first_seen` reset; malformed line skipped without crash.
- **Rules API tests** — validation rejections (including scope ownership and hysteresis ordering), CRUD, pause.
- **Golden replay test** — replay `events.jsonl` with the seed rules and assert the exact list of `(rule, entity, kind, condition_at)` notifications. Confirmed against the data so far (the 80% hysteresis outcome must be re-derived):
  - billing SLA 100% opens 09:30, resolves 10:15; tier_2 SLA opens 10:00, resolves 10:15
  - billing 80% opens 09:30; with hysteresis it no longer resolves at 10:15 / reopens at 10:16
  - billing backlog > 20 opens 09:36
  - a_19 adherence opens 09:45, resolves 10:10:30; a_88 adherence opens 10:10, still open at end
  - a_23 adherence opens with `condition_at` 10:25:30 via the null-start fallback
  - on_call > 45 min: a_11 09:55 (resolves 10:20), a_07 10:10 (never resolves), a_31 10:15 (resolves 10:25), a_23 10:30
  - a_42's 10:33 deadline does **not** fire
  - reminders at 15-minute cadence for long-open alarms (e.g. billing SLA at 09:45 and 10:00)

  The builder derives and reviews the full expected list by hand against the data, not by copying engine output. Where hysteresis changes a resolve time (e.g. backlog now clears at ≤ 15), the derivation is written out in the test as comments.
- **Restart test** — stop the replay midway (after some alarms opened, before they resolve), construct a fresh engine over the same SQLite file, finish the replay, and assert the notification list equals the uninterrupted run: nothing lost, nothing duplicated.

## 17. Seed configuration (demo)

`org.json`: queues `billing`, `tier_2`, `vip`; one group `team_maria` led by `lead_maria` containing all 8 agents. `seed_rules.json` **(call)**:
- `queue_sla` billing @100%, tier_2 @100%, vip @100%
- `queue_sla` billing @80% (at-risk example, demonstrates hysteresis)
- `queue_backlog` billing > 20
- `agent_adherence` group team_maria > 10 min
- `agent_state_duration` group team_maria, `on_call` > 45 min

All owned by `lead_maria` **(call)**; a second lead with one rule may be added to show that notifications only reach a rule's owner.

## 18. Left to the builder

- Module layout and naming inside the package.
- Exact notification message wording (must include rule, entity, observed values with their age, times).
- Logging format and levels.
- Whether the HTML page auto-refreshes.

## 18a. Stretch goal (only if time remains)

- **Acknowledge / snooze:** `POST /alarms/{id}/ack` sets `next_reminder_at = null` so reminders stop while the alarm stays open; resolve still notifies. About 15 lines plus a test. Otherwise it stays a write-up item (§19).

## 19. Write-up topics (explain, don't build)

- **Live clock:** a processing-time ticker calling the same `advance(now)`, for exact-time firing and quiet feeds; clamp the watermark against wall-clock skew.
- **Production shape:** Kafka + Flink/Kafka Streams, Postgres, delivery stage partitioned by owner; per-customer rate limits and dedicated partitions.
- **Noise controls not built:** acknowledge/snooze an alarm to stop reminders (PagerDuty ack, Alertmanager silences; WFM-native version: approved adherence exceptions), grouping/digests per owner (Alertmanager `group_by`), inhibition of the 80% alarm while 100% is open, `for:`-style pending periods on queue rules (Prometheus), quiet hours tied to the lead's own schedule.
- **No-data state:** CloudWatch `INSUFFICIENT_DATA` / Datadog no-data alerts for a queue feed that stops; reminders already show data age.
- **SLA latency between snapshots:** oldest wait grows 1s per second, so a breach time can be predicted as a deadline instead of waiting for the next snapshot.
- **Why push + timers when most alerting systems sweep:** the 1s latency requirement and event-carried durations (`violation_started_at`).
- **Cross-entity rules and new audiences:** agent self-notifications, head-of-support digests, volume vs. forecast as the next template.
- **Real delivery channels** with idempotency keys.
- **AI usage notes.**
