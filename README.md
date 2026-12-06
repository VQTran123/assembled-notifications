# assembled-notifications

A rule-driven alarm engine over a contact-center event stream. Leads define rules (queue SLA, queue backlog, adherence, long state); the engine evaluates them on event time and emits opened / reminder / resolved / closed notifications, exposed over a small HTTP API.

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

Expected: 28 notification lines, plus two warnings: one duplicate event (`evt_01HXYZ050`, skipped) and one stale snapshot (`evt_01HXYZ096`, dropped). Add `--log out.txt` to also append the lines to a file.

## Serve the API

`serve` reads an existing database; it does not ingest events, so replay first.

```
.venv/bin/python -m notifications serve --db demo.db --org seed/org.json --port 8000
```

Open http://127.0.0.1:8000/ for a table of notifications (newest first). Example calls:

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
```

Endpoints: `POST/GET /rules`, `GET/PATCH/DELETE /rules/{id}`, `GET /alarms`, `GET /notifications`, `GET /`. Invalid rules return 422 `{"field", "reason"}`; PATCH `params` replaces the stored params. Every rule change drains the outbox to the console.

## Restart demo

Stop partway, then rerun the same command; nothing is lost or duplicated.

```
rm -f restart.db
.venv/bin/python -m notifications replay events.jsonl --rules seed/seed_rules.json --org seed/org.json --db restart.db --stop-after 45
.venv/bin/python -m notifications replay events.jsonl --rules seed/seed_rules.json --org seed/org.json --db restart.db
```

The two runs together print the same 28 notifications as one uninterrupted replay. Rerunning on a finished database prints nothing.

## Where things live

- Spec: `docs/superpowers/specs/2026-12-06-intraday-notifications-design.md`
- Plan: `docs/superpowers/plans/2026-12-06-intraday-notifications.md`
- Handoff log (interfaces, decisions, gotchas per task): `docs/HANDOFF.md`

## Write-up

See spec section 19 for what the write-up should cover. (To be written by the author.)
