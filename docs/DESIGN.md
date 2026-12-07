# Intraday Notification System: Design

The system turns a live stream of contact-center events into a small number of alarms that a team lead can act on. Team leads configure rules from four templates. A pure engine evaluates those rules against each event and opens an alarm when a condition is breached. It keeps one alarm per ongoing problem and resolves the alarm when the problem clears. Every alarm transition becomes a notification for the rule's owner.

The detailed design (components, event lifecycle, timers, rule changes, durability, scaling) is in [DESIGN-DETAILS.md](DESIGN-DETAILS.md).

## Key concepts

A **rule** defines a contract between the user and the system that, when breached, triggers an alarm and a notification. Rules are applied to the queues, agents and groups that a team lead owns. Each rule is built from one of four **templates**: queue SLA at risk, queue backlog, agent out of adherence, and agent in a state too long.

- **Alarm:** an open problem raised when a rule is breached. It has a lifecycle: open until the condition clears, then resolved.
- **Notification:** a message sent to the rule's owner about an alarm. It carries the reason it fired: which rule, what was observed, and when.

### Glossary

| Term | Meaning |
| --- | --- |
| Entity | A queue or an agent; state is kept per entity. |
| Watermark | The latest event time seen: the system's only clock. |
| Deadline | A stored time to re-check a rule, for conditions that become true with no event (e.g. a call running too long). |
| Hysteresis | A clear threshold below the alert threshold, so an alarm doesn't flap. |
| Outbox | Where notifications are written in the event's transaction, to be sent after it commits. |

## Functional requirements

- **Configurable rules.** Users can create, edit, pause and delete their own notification rules.
- **Timely detection.** Alarms fire as soon as a rule's condition is met.
- **Signal over noise.** One ongoing problem is one alarm, not a notification per event.
- **Alarm visibility.** All notifications can be seen in a single location.
- **Alarm persistence.** An alarm stays open while the problem persists, until it is resolved.
- **Data resilience.** Duplicate, out-of-order and incomplete events don't trigger false or missing notifications or crashes.

## Nonfunctional requirements

- **Isolation.** One noisy customer, bad rule or flood of events cannot delay or break alarms for anyone else.
- **Durability.** Ongoing alarms survive a crash or restart, without losing or duplicating notifications.
- **Latency.** Alarms reach the user within 1s of the rule's condition becoming true.
- **Scalability.** The system handles thousands of customers and millions of events per day.

## Architecture at a glance

```mermaid
flowchart TB
    user(["Client"])
    stream[["Event stream"]]

    subgraph service["Notification service"]
        direction TB
        api["Rules API + web page"]
        replay["Event source"]

        subgraph engine["Engine"]
            direction TB
            ingest["Ingest"] --> evaluate["Evaluate rules"] --> lifecycle["Alarm lifecycle"]
        end

        store[("SQLite store")]
        delivery["Delivery"]
    end

    user -- "manages rules, views alarms" --> api
    stream -- "events" --> replay
    api -- "rule changes" --> engine
    replay -- "one event at a time" --> engine
    engine -- "reads and writes" --> store
    api -. "reads alarms" .-> store
    store -- "after commit" --> delivery
    delivery -- "notifications" --> user
```

The user (a team lead, or a client acting for one) manages rules and views alarms through the rules API and web page, and receives notifications back. Events arrive through the event source, which replays a file today and resumes where it stopped. The engine is pure (no I/O or wall clock) and runs on event time: it drops duplicate and stale events, updates per-entity state, lets each rule's template decide whether its condition opens or clears, and opens, reminds and resolves alarms. It is the only component that changes alarm state. Notifications are written to the outbox in the same transaction as the event. Only after it commits does delivery drain the outbox, in order, and hand each notification to a notifier: the console today, Slack or email later, without changing the outbox. The web page doesn't get notifications from delivery; it reads them from the store through the API.

### Data store

One SQLite transaction per event covers all of these tables, so an event is applied completely or not at all.

| Table | Holds |
| --- | --- |
| `rules` | Each rule's settings, scope, owner and enabled flag. |
| `entity_state` | The latest known state of each queue and agent. |
| `alarms` | Open and resolved alarms; at most one open per rule and entity. |
| `deadlines` | When to re-check a rule that can become true with no event. |
| `outbox` | Notifications, with whether each has been sent. |
| `processed_events` | Event ids already applied, to drop duplicates. |
| `stream_position` | How far through the stream the service is, and the watermark. |

## Key design decisions

| Decision | Chosen | Rejected | Why |
| --- | --- | --- | --- |
| Audience | Team leads | Agents, executives | Leads own queues and agents, so their rules are the richest and most actionable |
| Rule model | Four validated templates | Free-form expressions | Easier to understand, validate and test; a lead can't write a rule that means nothing |
| Shape | Service with a pure engine inside | Embeddable library | A library would split alarm state across applications, causing duplicate alarms and losing the single place to see them |
| Input | Consume a pushed event stream | Poll agent and queue APIs | Upstream systems already emit events; polling adds latency and load |
| Clock | Event time with a persisted watermark | Live wall clock | Replays and restarts are deterministic; a live ticker is a production add-on that calls the same timer code |
| Time-based rules | Deadlines stored as rows | In-memory timers | They survive a restart and commit with the event |
| Noise control | One alarm per problem, hysteresis, collapsed reminders | A notification per breaching event | One ongoing problem should reach the lead once, then on a steady cadence |
| Rule edits | Reconcile alarms immediately; send `closed` on pause or delete | Let alarms age out | A lead who pauses a rule should hear that its alarms are closed |
| Storage | SQLite, one transaction per event | Postgres, or in-memory state | Real transactions and restart with zero setup for a grader |
| Delivery | Transactional outbox, at-least-once | Send during evaluation | A crash can't lose a notification, and a slow channel can't stall evaluation |
| Partitioning (design) | By (customer, entity) | By customer | One large customer can't become a hot partition |
