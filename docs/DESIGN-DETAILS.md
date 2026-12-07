# Intraday Notification System: Detailed Design

Companion to [DESIGN.md](DESIGN.md), which covers the glossary, requirements, architecture and the rationale for key decisions. This file covers how the parts work and interact.

## How the design meets the requirements

| Requirement | How the design meets it |
| --- | --- |
| Configurable rules | Rules API: create, edit, pause, delete; each rule is validated against its template's schema on write |
| Timely detection | Rules are evaluated on every event; time-based conditions fire from persisted deadlines |
| Signal over noise | One alarm per (rule, entity) problem, hysteresis on queue rules, at most one reminder per interval |
| Alarm visibility | Every notification is kept in one outbox, served by `GET /notifications` and an HTML page |
| Alarm persistence | An alarm stays OPEN until its condition clears or its rule changes |
| Data resilience | Duplicate and stale events are dropped and logged; fields the engine doesn't use are optional |
| Isolation | Each rule runs in its own savepoint; a failing rule is skipped without affecting the others |
| Durability | State, alarms, outbox and stream position commit in one SQLite transaction per event |
| Latency | Event-driven conditions fire on the event itself; time-based ones fire on the next event after they fall due (a live clock is the production follow-up) |
| Scalability | Every key includes (customer, entity), so the stream can be partitioned by entity with no cross-worker coordination |

Replaying the sample stream (`events.jsonl`) against the seed rules produces 28 notifications. Stopping and restarting midway produces the same 28, each delivered exactly once.

**Out of scope for the prototype:** authentication, a wall-clock timer, acknowledge/snooze, real delivery channels (email, Slack) and a distributed deployment.

## Components

Ten modules in `src/notifications/` (about 1,500 lines) split into three layers. The **domain** layer is pure: no database, network or clock. The **engine** decides what happens to alarms. The **edges** (store, outbox, replay, API) do all I/O.

| Module | Layer | Responsibility | Talks to |
| --- | --- | --- | --- |
| `events.py` | Domain | Parses one JSON line into a typed `QueueSnapshot`, `AgentStateChange` or `AdherenceCheck`. Normalises times to UTC; fields the engine doesn't use are optional. | Called by replay |
| `entity.py` | Domain | `EntityState`: the latest known facts per queue or agent, keyed by (customer, entity). `apply_event` folds an event in; `is_stale` spots an out-of-order one. | Called by engine |
| `templates/` | Domain | The four rule types. Each `evaluate(params, entity, now)` returns an `Evaluation`: open, clear, or no opinion, plus an optional deadline and the observed values. `summarize` turns those values into the notification's plain-English line. | Called by engine |
| `rules.py` | Domain | `Rule` (template, params, scope, owner, `remind_every_min`, enabled) and `OrgConfig` (agent groups). `validate_rule` checks the whole rule against its template; `resolve_scope` expands groups to entity ids. | Called by engine and API |
| `alarms.py` | Domain | `Alarm` (OPEN or RESOLVED) and `Notification` (opened, reminder, resolved, closed), with deterministic ids. | Shared by all |
| `engine.py` | Engine | `Engine`: handles each event, fires timers, applies rule changes. The only place alarm state changes. | Templates, rules, store |
| `store.py` | Edge | `SqliteStateStore`: rules, entity state, alarms, deadlines, outbox, processed event ids, stream position and watermark. Transactions and per-rule savepoints. | SQLite |
| `outbox.py` | Edge | `drain` sends unsent notifications through a `Notifier` in emission order and marks each sent. `ConsoleNotifier` prints one line each. | Store, notifier |
| `replay.py`, `__main__.py` | Edge | `ReplaySession` reads `events.jsonl` from the stored position a step at a time, feeds the engine and drains after each event. The `replay` command runs it straight through; `serve` lets the web page step it via `POST /replay/step`, through the same engine and lock as the rules API. | Engine, outbox |
| `api.py`, `static/index.html` | Edge | FastAPI: `/rules` CRUD, `GET /alarms`, `GET /notifications`, `GET /templates`, `GET /org`. `/` serves a static page, a thin client over these endpoints, where users configure rules and view open alarms. One lock serialises all store access. | Engine, store, outbox |

The engine never branches on a template name. Adding a template means adding one file to `templates/` and registering it; the engine, store and API are unchanged.

## Lifecycle of one event

Every event runs through the same ten steps, and steps 2 to 9 commit as one SQLite transaction. A crash anywhere before the commit leaves the store exactly as it was before the event.

1. **Read.** Replay reads the next line after the stored stream position and parses it. An unparseable line is logged and only its position is recorded.
2. **Begin.** The engine opens a transaction.
3. **Dedupe.** `mark_processed(event_id)` inserts the id. If it already exists, the event is a duplicate: it is logged at WARNING and skipped.
4. **Advance time.** If the event's timestamp is later than the watermark, timers due strictly before it fire first, in due-time order. Then the watermark moves to the event's timestamp.
5. **Stale check.** The entity's state is loaded. An event older than the last one of the same type for that entity is stale: logged at WARNING and dropped.
6. **Update state.** `apply_event` folds the event into the entity's state, which is saved.
7. **Route.** The engine selects enabled rules whose template watches this event type and whose resolved scope contains the entity.
8. **Evaluate.** Each routed rule runs inside its own savepoint. The template returns an `Evaluation`, and the engine applies it:
    - **Open:** no open alarm and the condition holds → create an alarm, emit `opened`, schedule the first reminder.
    - **Clear:** an open alarm and the condition is past its clear threshold → resolve it, emit `resolved`.
    - **Deadline:** the condition will become true later if nothing changes → store a deadline row.
    - **No opinion:** inside the hysteresis band, or not enough data → nothing changes.
9. **Commit.** The stream position and watermark are written, and the transaction commits.
10. **Deliver.** `drain` sends each unsent outbox row through the notifier and marks it sent.

At the end of the input, `finish()` fires any timers due at or before the final watermark.

## Time, deadlines and reminders

The system runs on event time only: nothing in `src/` reads the wall clock. "Now" is the **watermark**, the latest event timestamp seen, and it is persisted with the stream position. Replays are therefore deterministic, and a restart resumes on exactly the same clock.

**Deadlines** handle conditions that become true with no triggering event. For example, an agent goes `on_call` at 09:10 under a 45-minute rule. The template can't open an alarm yet, so it returns a deadline of 09:55, stored as a row. The deadline fires when the watermark moves past 09:55, and the rule is evaluated again against the agent's current state. A later state change makes that re-evaluation clear instead, so nothing opens.

**Firing rule.** When an event at time T arrives, timers due strictly before T fire first, then the event is processed at T. Deadlines and reminders fire in due-time order, with deadlines first on a tie. At the end of the input, `finish()` also fires timers due exactly at the final watermark.

**Reminders** keep an open alarm visible without repeating every event. Reminder slots fall at `condition_at + k × remind_every_min` (default 15, minimum 5). The first reminder is the first slot after the alarm opened. If several slots pass during a gap in the stream, one reminder is sent for the latest one, not a burst. Each queue reminder states the data's age and the value when the alarm opened, e.g. "was 130s at open".

**Hysteresis** stops queue alarms from flapping around a threshold. Each queue rule has a separate, lower clear threshold:

| Template | Opens when | Clears when (default) |
| --- | --- | --- |
| `queue_sla` | longest wait ≥ `threshold_pct` of the queue's SLA | longest wait < `clear_pct` of SLA (threshold − 10 points) |
| `queue_backlog` | tickets waiting > `max_waiting` | tickets waiting ≤ `clear_at` (max − 5) |
| `agent_adherence` | out of adherence for ≥ `min_minutes` | back in adherence |
| `agent_state_duration` | in `state` for ≥ `min_minutes` (via a deadline) | leaves that state |

With an SLA of 120s and an 80% rule, the alarm opens at 96s and clears only below 84s. A value of 90s therefore keeps an open alarm open, and doesn't open a new one.

## Rule changes via the API

A rule change takes effect immediately, against the current state of every entity in its scope, so a lead never waits for the next event to see the result. The API validates the whole rule first, then calls `Engine.upsert_rule` or `delete_rule`. These reconcile the rule's alarms and deadlines in one transaction and return the notifications to drain.

| Action | Endpoint | What happens to alarms | Notification |
| --- | --- | --- | --- |
| Create | `POST /rules` | Every entity in scope is evaluated now; breaches open immediately | `opened` |
| Edit, still true | `PATCH /rules/{id}` | Stays open silently; a new reminder interval re-anchors its slots | none |
| Edit, no longer true | `PATCH /rules/{id}` | Resolved, including entities that left the scope | `resolved`, reason `rule_edited` |
| Pause | `PATCH` with `enabled: false` | All open alarms closed; deadlines dropped | `closed`, reason `rule_paused` |
| Resume | `PATCH` with `enabled: true` | Re-evaluated like a new rule | `opened` where breached |
| Delete | `DELETE /rules/{id}` | Open alarms closed, history kept, rule removed | `closed`, reason `rule_deleted` |

Invalid input returns 422 with one shape, `{field, reason}`, for both body errors and template rules. Examples are a reminder interval under 5 minutes, an empty scope, an unknown parameter, or a clear threshold at or above the open threshold. Nothing is written for a rejected change. A rule's group is resolved against `org.json` on every event. A rule whose group no longer exists is skipped with a warning, so it doesn't break routing for the others.

## HTTP API

`serve` exposes the API on port 8000 by default; the web page at `/` uses nothing but these endpoints. Every rule change drains new notifications to the server console.

| Endpoint | What it does |
| --- | --- |
| `POST /rules` | Create a rule. 409 if the id exists. |
| `GET /rules?owner_id=` | List rules, each with a plain-English `summary` of its settings. |
| `GET /rules/{id}` | One rule. 404 if unknown. |
| `PATCH /rules/{id}` | Change `scope`, `params`, `remind_every_min` or `enabled`. `params` replaces the stored params. |
| `DELETE /rules/{id}` | Delete a rule and close its open alarms. |
| `GET /alarms?status=&owner_id=` | Alarms, each with a `title` and `detail` in plain English. |
| `GET /notifications?owner_id=` | Notifications, newest first (up to 200). |
| `GET /templates` | Each template's label, description, entity kind and settings schema (titles, units, help). |
| `GET /org` | Queues and agent groups, for scope choices. |
| `GET /replay` | Replay status: position, total, stream time, whether it has finished, and the latest events. |
| `POST /replay/step` | Process the next `{"count": n}` events (1–1000). Does nothing once the replay has finished. |
| `POST /replay/reset` | Start over: delete alarms, notifications, entity state, deadlines, processed events and progress. Rules are kept. |
| `GET /` | The web page. |

Invalid input returns 422 with `{"field", "reason"}`.

Example calls, against a server started on a replayed database:

```
# open alarms
curl 'localhost:8000/alarms?status=open'
curl 'localhost:8000/alarms?status=open&owner_id=lead_maria'

# pause a rule: its open alarms are closed
curl -X PATCH localhost:8000/rules/r_team_long_call \
     -H 'content-type: application/json' -d '{"enabled": false}'

# see the "closed" notifications
curl 'localhost:8000/notifications?owner_id=lead_maria' | python3 -m json.tool | grep -B3 -A3 '"closed"'

# create / inspect / delete
curl -X POST localhost:8000/rules -H 'content-type: application/json' \
     -d '{"rule_id":"r_vip","owner_id":"lead_maria","template":"queue_backlog","scope":{"queues":["vip"]},"params":{"max_waiting":5}}'
curl localhost:8000/rules/r_vip
curl -X DELETE localhost:8000/rules/r_vip

# step the replay through the next 10 events
curl -X POST localhost:8000/replay/step -H 'content-type: application/json' -d '{"count": 10}'
```

## Durability and data resilience

Each event commits as one unit, together with its stream position and watermark. A crash can lose at most the event in flight, which is replayed on restart, and never half-applies it.

- **Transactional outbox.** Notifications are written to the `outbox` table inside the event's transaction and sent only after the commit. A crash after the commit but before delivery leaves unsent rows, and the next drain sends them. Delivery is at-least-once; deterministic notification ids (`{alarm_id}:{kind}:{seq}`) let a real channel deduplicate.
- **Deterministic ids.** An alarm id is `{rule_id}:{entity_id}:{n}`, where n counts that pair's earlier alarms. A reopened problem gets a new alarm, and a resumed replay produces identical ids.
- **Per-rule isolation.** Each rule's evaluation runs in a SQLite savepoint. If a rule raises, its writes and notifications are rolled back and logged, and the other rules and the event still commit.
- **Restart.** A test stops a replay after 45 events, with an open alarm and a pending deadline, then resumes from the stored position. It checks that the combined output equals one uninterrupted run, including ids and timestamps.

| Messy input | Handling |
| --- | --- |
| Duplicate `event_id` | Skipped via `processed_events`; WARNING logged |
| Out-of-order (older than the entity's last event of that type) | Dropped as stale; WARNING logged |
| Missing fields the engine doesn't use | Optional in the models; the event is still processed |
| Missing `violation_started_at` | Falls back to `violation_first_seen`, then the event time |
| Mixed time-zone offsets | Normalised to UTC at parse time, so stored times sort correctly |
| Unparseable line | Logged; its position is recorded so it isn't retried forever |

## Scaling to production

The prototype is one process, but its keys and boundaries are the ones a partitioned deployment needs. Realistic cadences imply about 290M events/day: 1,000 customers × 200 agents × one adherence check a minute, roughly 3,300/s on average and 10k/s at peak. That is a modest load for a keyed stream processor.

| Prototype | Production | Why it carries over |
| --- | --- | --- |
| Replay of `events.jsonl` behind an event-source interface | Kafka topic hashed by `(customer_id, entity_id)` | Every key already contains `customer_id`; one entity's events stay in order on one partition with no locks |
| `Engine` in one process | Flink or Kafka Streams workers running the same engine logic | Engine is pure; state access goes through the store |
| SQLite store, one transaction per event | Keyed state with checkpointed offsets; Postgres for alarms and outbox | Position and watermark already commit with state, so a worker can take over a partition and resume |
| Watermark-only clock | Event-time timers plus a processing-time ticker calling the same `advance(now)` | Deadlines fire on time even when a feed goes quiet |
| Inline `drain` to the console | Separate delivery stage partitioned by owner (Slack, email, pager) | Slow delivery never holds up evaluation; notification ids allow deduplication |
| Rules read from the store per event | Rules replicated and cached per worker, refreshed on change | Rules are small and change slowly |

Entities are hashed individually rather than by customer, so one large customer can't create a hot partition. Noisy customers are contained by per-customer rate limits and dedicated partitions for the largest. Every template must be decidable from a single entity's events. A rule across entities, such as "3 agents in the same group offline", would need a second stage keyed by rule.
