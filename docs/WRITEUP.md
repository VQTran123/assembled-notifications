# Write-up

I built a rule-driven alarm system for **team leads** in a contact center. Leads configure rules from four templates, a pure engine evaluates them against the event stream, and each ongoing problem becomes exactly one alarm that stays open until it clears. A web page lets a lead manage their rules, watch open alarms, and play, pause or restart the sample events to see it work.

How to run it is in the [README](../README.md). The design is in [DESIGN.md](DESIGN.md), with details in [DESIGN-DETAILS.md](DESIGN-DETAILS.md).

## Product thinking and scope

### Who it's for

I built for team leads. They own queues and a group of agents, so every example in the prompt applies to them: a queue breaching SLA, a backlog, an agent out of adherence, an agent on one call too long. Their rules are the richest and the most actionable, because the lead is the person who can move agents between queues or check in on an agent.

The other audiences were left out on purpose:

- **Agents** mostly need one rule, "tell me when I've drifted out of adherence". It's the same template scoped to themselves, so it adds an audience without adding a capability.
- **Heads of support** want a digest unless something is on fire. That's a different delivery shape (summaries, escalation), and it would be built on top of the alarms this system already produces.

### Rules are templates, not expressions

A lead picks one of four templates and fills in its settings. Templates are easier to understand than a free-form rule language, they can be validated on save, and a lead can't write a rule that means nothing. Each template exercises a different engine capability:

| Template | What it shows |
| --- | --- |
| Queue SLA at risk | A threshold relative to a target carried in the event (`sla_target_sec`) |
| Queue backlog | A plain threshold on a snapshot field |
| Agent out of adherence | A duration the event supplies (`violation_started_at`), scoped to a group |
| Agent in a state too long | A duration the system tracks itself and fires on with no triggering event |

I cut **volume vs. forecast**. Mechanically it's the same as queue backlog, so it would add a rule type without proving anything new. It's the first template I'd add, and adding one is a single file.

### Signal over noise

The prompt's hardest product requirement is reaching the right person without becoming noise. What's built:

- **One alarm per problem.** A queue that breaches for 20 minutes produces one "opened", not 40 notifications.
- **Hysteresis.** An 80% SLA rule opens at 80% and clears only below 70%, so a queue hovering at the line doesn't flap.
- **Reminders at most once per interval** (default 15 minutes), each saying how old the data is and what the value was at open. After a gap in the stream, missed reminders collapse into one.
- **Rule changes take effect immediately.** Pausing or deleting a rule closes its alarms with a "closed" notification, so a lead is never left wondering whether an alarm still matters.

What I'd add next, roughly in order of value:

1. **Acknowledge/snooze** to stop reminders while someone is handling it (PagerDuty ack, Alertmanager silences). The WFM-native version is an approved adherence exception.
2. **Grouping and digests per owner**: one message for "3 agents out of adherence", not three.
3. **Inhibition**: suppress the 80% alarm while the 100% alarm for the same queue is open.
4. **Pending periods on queue rules** (Prometheus `for:`): require a breach to hold across two snapshots before opening.
5. **No-data alarms**: a queue whose snapshots stop arriving should alarm, not go quiet.

### The web page

Leads use a page, not a config file. It shows open alarms first, with the time each started. Rules are listed as sentences ("Alert when more than 20 contacts are waiting; clear once 15 or fewer are waiting"). The rule form changes with the template, and every setting has a label, a unit and help text. Errors name the setting to fix.

Because the system runs on event time, the page also drives the sample replay. You can play, pause, step and start over, and you can change a rule while paused and watch its alarms close at that point in the stream. That makes the product behaviour visible in a minute rather than asking a reviewer to read logs.

## Systems design

### Shape

The engine is pure: it takes events and rules and decides alarm transitions, with no database, network or wall clock inside. Everything with side effects sits at the edges: a SQLite store, an outbox and notifier, the replay reader, and the HTTP API. Templates are the only place a condition is decided, and the engine never branches on a template name.

I chose a service with a pure engine inside rather than shipping a library. A library would scatter alarm state across every application that embeds it, causing duplicate alarms and losing the single place to see them.

### Time

The system runs on **event time**. Its clock is the watermark, the latest event timestamp seen, which is persisted with the stream position. Conditions that become true with no event, such as a call running past 45 minutes, are stored as **deadline rows** and fire when the watermark passes them. Replays and restarts are therefore deterministic, and the tests can assert exact timestamps.

The trade-off is latency for time-based rules. An event-driven condition fires on the event itself, well inside the 1-second target. A deadline fires on the next event after it's due, so on a quiet feed it can be late. The production fix is a processing-time ticker that calls the same `advance(now)` the events use, with the watermark clamped against wall-clock skew. I left it out because it adds a thread and nondeterminism for little gain on a replayed file.

Most alerting systems sweep (evaluate every rule every N seconds). I chose push plus timers because of the 1-second latency target, and because the events already carry durations (`violation_started_at`), so there's nothing to poll for.

### Durability

Each event commits in one SQLite transaction: entity state, alarm changes, new notifications in an outbox table, the stream position and the watermark. Notifications are delivered from the outbox only after the commit, so:

- A crash can lose at most the event in flight, which is reprocessed on restart.
- No notification is lost or delivered twice. Ids are deterministic (`rule:entity:n`), so a real channel could deduplicate on them.
- Each rule runs in its own savepoint, so one failing rule is rolled back and logged while the others commit.

A test stops a replay after 45 events, with an alarm open and a deadline pending, then resumes. The result matches an uninterrupted run exactly, ids and timestamps included.

### Scale

The prompt says millions of events a day. Realistic cadences imply more: 1,000 customers × 200 agents × one adherence check a minute is about 290M events a day (about 3,300/s on average, 10k/s at peak). That's a modest load for a keyed stream processor.

Every key already includes `customer_id` and `entity_id`, so the stream can be partitioned by **(customer, entity)**. One entity's events then stay in order on one worker, with no locks and no cross-worker coordination. I partitioned by entity rather than customer so one large customer can't create a hot partition. The production shape I'd build:

- **Ingest:** Kafka, hashed by (customer, entity).
- **Evaluation:** Flink or Kafka Streams running the same engine logic, with keyed state, checkpointed offsets, event-time timers and a processing-time clock.
- **Storage:** Postgres for alarms and the outbox.
- **Delivery:** a separate stage partitioned by owner, so a slow Slack call never holds up evaluation.
- **Rules:** small and slow-changing, so replicated and cached on each worker.
- **Isolation:** per-customer rate limits, and dedicated partitions for the largest customers.

The constraint this design accepts is that **every template must be decidable from one entity's events**. A rule like "three agents in my group offline at once" needs a second aggregation stage keyed by rule. All four templates fit, which is part of why I chose them.

## Code quality

- **Size:** about 1,700 lines of Python in `src/notifications/`, a 780-line static page, and about 1,600 lines of tests.
- **Module boundaries:** events (parsing), entity (per-queue or per-agent state), templates, rules (model and validation), alarms, engine, store, outbox, replay, API. Each module's role is in DESIGN-DETAILS.md.
- **Adding a template:** one file in `templates/` plus a registry entry. The engine, store, API and web page don't change; the form is built from the template's settings schema.
- **Validation at the boundary:** a rule is validated whole on every write, and every invalid request returns 422 with one `{field, reason}` shape. A bug where an edit skipped validation and could store a rule that broke listing for everyone was caught in review and fixed with a test.
- **Data model:** SQLite tables for rules, entity state, alarms, deadlines, outbox, processed event ids, and stream position. Alarms have a partial unique index guaranteeing one open alarm per rule and entity.

### Testing

173 tests run in about 6 seconds. What I chose to test, and why:

- **A hand-derived golden replay.** I worked out the 28 notifications `events.jsonl` should produce by hand, then asserted the system produces exactly those. That checks behaviour against an independent derivation, not against the code's own output.
- **Restart and resume**, because durability is a headline claim.
- **Rule changes**: create, edit, pause, resume and delete, including edits that keep, resolve or reschedule alarms, and a failure mid-change rolling everything back.
- **Messy data**: duplicates, out-of-order events, missing fields, unparseable lines.
- **The API and replay controls**: stepping one event at a time matches the golden replay, a rule paused mid-replay closes its alarms at that stream time, and starting over replays identically.

Not covered by automated tests: the page's JavaScript. It was checked by exercising the API calls it makes against a running server. [Your notes: whether you clicked through it in a browser.]

## Limitations

- **No live clock.** Time-based alarms fire on the next event after they're due.
- **Single process.** The API serialises everything behind one lock. That's fine for a demo, and the partitioning above is the production path.
- **No schema migrations.** A database from an older build must be deleted and replayed.
- **Two browser tabs pressing Play** advance the replay twice as fast. It stays correct, because every event is processed exactly once.

## How I used AI

I used **Claude Code** throughout, on Claude Opus with Sonnet and Haiku subagents for smaller tasks.

- **Requirements and design.** I brainstormed requirements with Claude but made the calls myself: the audience, templates over a rule language, and keeping the requirements generic rather than detailed. I rewrote and trimmed its requirement lists. I then had two separate agents review the design: one audited feasibility and requirement coverage, the other researched how production systems (Prometheus, Alertmanager, PagerDuty, CloudWatch, Flink) handle the same problems. From those I decided to drop the live clock, add hysteresis, and send a notification when a rule is paused.
- **Implementation.** I had Claude write a plan of ten tasks, then build it task by task. A fresh agent implemented each task with tests first, a separate agent reviewed it against the spec, and each agent added its interfaces and decisions to a shared handoff log for the next one (a working file, not kept in the repo). After all tasks, a final review covered the whole branch.
- **Verifying what it produced.**
  - The golden replay was derived by hand, independently of the code. The AI's own derivation was wrong in one place (it used the adherence threshold as the reminder interval), and the test caught it.
  - Reviews caught real bugs: alarm ids that collided when an alarm reopened, overdue reminders arriving in a burst, notifications delivered out of order, and the edit that could store an invalid rule.
  - The agent coordinating the build rejected a reviewer's suggestion to install an unfamiliar package to silence a test warning, as a supply-chain risk for no real benefit, and silenced the one warning in config instead. Every decision like that was logged with its cost if wrong, for me to review.
  - [Your notes: how you checked the running system yourself, e.g. replaying, restarting midway, using the web page.]
- **Where I didn't lean on it.** [Your notes: decisions you made against its suggestions, parts you wrote or reworked by hand, and what you would do differently.]
