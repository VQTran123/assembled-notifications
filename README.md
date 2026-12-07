# assembled-notifications

Service that alarms on queue and agent states based off user-defined rules. The service evaluates rules on event time and emits opened / reminder / resolved / closed notifications, exposed over a small HTTP API and a web page.

For how it works, start with the design doc: [docs/DESIGN.md](docs/DESIGN.md) (requirements, glossary, architecture, key decisions). More detail is in [docs/DESIGN-DETAILS.md](docs/DESIGN-DETAILS.md).

## Setup

```
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

Run everything from the repo root.

## Replay

Feed the sample event stream through the engine and print notifications:

```
.venv/bin/python -m notifications replay events.jsonl \
    --rules seed/seed_rules.json --org seed/org.json --db demo.db
```
Add `--log out.txt` to also append the lines to a file.

## Web page and API

```
.venv/bin/python -m notifications serve --db live.db
```

This serves the web page and API, with replay controls for `events.jsonl`, and seeds the rules from `seed/seed_rules.json` if the database doesn't have them. A new database starts at the first event. A database that was already replayed, such as `demo.db` above, opens showing everything in it, with the replay marked finished.

Open http://127.0.0.1:8000/ for the web page. Pick who you are signed in as, then:

- **Open alarms:** what is breaching now, with the latest value in plain English.
- **Rules:** pause or resume, edit, or delete each rule. Pausing or deleting closes the rule's open alarms.
- **New rule:** choose a template; the form shows that template's settings and scope choices (queues, a group you lead, or specific agents). Invalid input is shown under the form.
- **Recent activity:** the latest 15 notifications, including `closed` ones from pausing a rule.

## Where things live

- Design doc: [`docs/DESIGN.md`](docs/DESIGN.md), with details in [`docs/DESIGN-DETAILS.md`](docs/DESIGN-DETAILS.md)

## Write-up

A summary; the full write-up is in [docs/WRITEUP.md](docs/WRITEUP.md).

**Product and scope.** Built for team leads, who own queues and agents, so every example in the prompt applies to them. Agents (one self-scoped rule) and heads of support (digests) were left for later. Rules come from four templates rather than a rule language, so they're easy to understand, validated on save and can't be nonsense. Each template exercises a different engine capability; volume vs. forecast was cut because it duplicates the backlog template. To avoid noise, each ongoing problem is one alarm, queue rules have separate open and clear thresholds, reminders come at most every 15 minutes, and pausing or deleting a rule closes its alarms. Next would be acknowledge/snooze, per-owner digests, and alarms for feeds that go quiet.

**System design.** A pure engine decides alarm changes; storage, delivery, replay and the API sit at the edges. The system runs on event time, and time-based conditions are stored as deadlines, so replays and restarts are deterministic. The cost is that a time-based alarm fires on the next event after it's due; a wall-clock ticker is the production fix. Each event commits in one transaction with its notifications (an outbox) and stream position, so a crash loses or duplicates nothing. Keys include customer and entity, so the stream can be partitioned by entity: Kafka, Flink or Kafka Streams, Postgres, and a separate delivery stage. That handles roughly 290M events a day; the accepted constraint is that each rule depends on one entity's events.

**Code quality.** About 1,700 lines of Python in clear modules; adding a template is one file. Rules are validated whole, and every invalid request gets one error shape. 173 tests, led by a replay checked against 28 notifications derived by hand, plus restart, rule changes, messy data, the API and the replay controls.

**AI usage.** Built with Claude Code (Opus, with Sonnet and Haiku subagents). I made the product calls and fundamental design decisions during brainstorming, had separate agents audit the design and research production alerting systems, then had it build ten planned tasks, each implemented and reviewed by fresh agents. Output was verified against the hand-derived replay, which caught an error in the AI's own expectations, and reviews caught several real bugs before they shipped.
