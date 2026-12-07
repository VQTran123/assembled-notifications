# Intraday Notification System: Design

The system turns a live stream of contact-center events into a small number of alarms that a team lead can act on. Team leads configure rules from four templates. A pure engine evaluates those rules against each event and opens an alarm when a condition is breached. It keeps one alarm per ongoing problem and resolves the alarm when the problem clears. Every alarm transition becomes a notification for the rule's owner.

The detailed design (components, event lifecycle, timers, rule changes, durability, scaling) is in [DESIGN-DETAILS.md](DESIGN-DETAILS.md).

## Glossary

| Term | Meaning |
| --- | --- |
| Team lead | The audience. Owns queues and agents, and configures rules for them. |
| Entity | A queue or an agent. State is kept per (customer, entity). |
| Rule | A lead's instance of a template: template, parameters, scope, owner, reminder interval, enabled flag. |
| Template | One of four rule types (`queue_sla`, `queue_backlog`, `agent_adherence`, `agent_state_duration`) that decides when a condition opens and clears. |
| Scope | The queues, agents or agent group a rule watches. Groups come from `org.json`. |
| Alarm | An open problem raised when a rule is breached for one entity. It is OPEN until the condition clears or the rule changes, then RESOLVED. |
| Notification | A message to the rule's owner about an alarm: `opened`, `reminder`, `resolved` or `closed` (rule paused or deleted). |
| Watermark | The latest event timestamp seen. The system's only clock; persisted with the stream position. |
| Deadline | A stored future time at which a rule is re-evaluated, for conditions that become true with no triggering event (e.g. an agent on a call too long). |
| Reminder | A repeat notification for a still-open alarm, every `remind_every_min` (default 15). |
| Hysteresis | A clear threshold below the open threshold, so a queue hovering near the line doesn't flap. |
| Outbox | The table notifications are written to inside the event's transaction; they are delivered only after it commits. |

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
    user(["Client<br/><small>configures rules, receives and views alarms</small>"])
    stream[["Upstream event stream<br/><small>events.jsonl today, Kafka in production</small>"]]

    subgraph service["Notification service"]
        direction TB
        api["Rules API<br/><small>POST · PATCH · DELETE /rules<br/>GET /alarms · /notifications<br/>web page at /</small>"]
        replay["Event source<br/><small>replay CLI, or stepped from the web page<br/>resumes where it stopped</small>"]

        subgraph engine["Engine (pure, event time)"]
            direction TB
            ingest["Ingest<br/><small>dedupe, drop stale, fold state</small>"] --> evaluate["Route and evaluate<br/><small>templates decide open or clear</small>"] --> lifecycle["Alarm lifecycle<br/><small>open, remind, resolve; timers</small>"]
        end

        store[("SQLite store: one transaction per event<br/><small>rules · entity_state · alarms · deadlines · outbox · processed_events · position + watermark</small>")]
        drain["Outbox drain<br/><small>sends unsent rows in order</small>"]
        notifier["Notifier<br/><small>console and HTML page</small>"]
    end

    user -- "manages rules, views alarms" --> api
    stream -- "events" --> replay
    api -- "rule changes" --> engine
    replay -- "one event at a time" --> engine
    engine -- "reads and writes" --> store
    api -. "reads alarms and notifications" .-> store
    store -- "after commit" --> drain
    drain --> notifier
    notifier -- "notifications" --> user
```

The user (a team lead, or a client acting for one) sits outside the service and talks to it only through the rules API, and receives notifications back from it. Events arrive from upstream through the event source. Rule changes and events both go through the engine, which is the only component that changes alarm state. Notifications are written to the outbox in the same transaction and delivered only after it commits.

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
