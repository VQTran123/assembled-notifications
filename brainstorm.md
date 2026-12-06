# Brainstorm session

## Context

A rule defines a contract between the user and system that when breached triggers an alarm/notification. Rules are applied on queues, agents and groups that a team lead owns. 

- **Alarm** - an open problem raised when a rule is breached. It has a lifecycle: open until the condition clears, then resolved.
- **Notification** - a message sent to the rule's owner about an alarm. It carries the reason it fired: which rule, what was observed, and when.

## Functional Requirements

- Configurable rules - users can create, edit, pause and delete their own notification rules.
- Timely detection - alarms fire as soon as a rule's condition is met.
- Signal over noise - one ongoing problem is one alarm, not a notification per event.
- Alarm visibility - all notifications can be seen in a single location.
- Alarm persistence - Alarms should persist while the problem persists. It should stay open until resolution.
- Data resilience - Duplicate, out-of-order and incomplete events should not trigger false or missing notifications or crashes.

## Nonfunctional Requirements

- Isolation - one noisy customer, bad rule or a flood of events cannot delay or break alarms for anyone else.
- Durability - The system must be able to persist ongoing alarms through a crash or restart, without losing or duplicating notifications.
- Latency -  alarms reach the user within 1s of the rule's condition becoming true.
- Scalability - The system should be able to handle thousands of customers and millions of events per day.

## Rule Templates

Four templates to start, each exercising a distinct engine capability.

| Template | User configures | Capability exercised |
|---|---|---|
| Queue SLA at risk / breached | queue(s), warn at X% of SLA | Threshold relative to a target carried in the event (`sla_target_sec`) |
| Queue backlog | queue(s), tickets waiting > N | Simple threshold on a snapshot field |
| Agent out of adherence | agent or group, for > N minutes | Duration supplied by the event (`violation_started_at`), group scope |
| Agent in state too long | agent or group, state, for > N minutes | Duration the system tracks itself and fires on as time passes, with no triggering event |

- Cut for now: volume vs. forecast. Mechanically identical to queue backlog, so it adds a rule type without proving anything new. First candidate to add later; demonstrates the cost of adding a template.

## Interface

The system is a service that consumes a pushed event stream; it does not poll agents or queues.

```
events in  ──►  [ service: ingest → engine (pure library) → alarm store ]  ──►  notifications out
                              ▲                                                   (stub: console / page)
                         rules API (JSON)
```

- Events in - upstream systems push `queue_snapshot`, `agent_state_change` and `adherence_check` events. Ingestion sits behind an event-source interface: production would read from a message queue; the prototype replays `events.jsonl` through the same interface.
- Rules - rules are JSON data validated against a schema on write. Users manage them through a small rules API (create, update, pause, delete); the demo loads a seed file at startup. A static, hand-edited config file was rejected because it can't support user self-service or runtime changes such as pausing.
- Engine as a pure library, wrapped by a service - the engine takes events and rules in and emits alarm transitions out, with no database, network or clock inside. The service owns ingestion, alarm state storage, the clock, delivery and the rules API. Shipping the whole system as an embeddable library was rejected: alarm state would fragment across applications, breaking single-location visibility, causing duplicate alarms for the same problem, and pushing durability and isolation onto every consumer.
- Clock - the only place the system acts on its own initiative is time-based rules (e.g. agent in state too long), where no event arrives at the moment the condition becomes true.
