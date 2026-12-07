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

## Serve the API

There are two ways to run it.

**Step through the events on the web page** (recommended for a demo). Start from a fresh database and give `serve` the events and rules:

```
rm -f live.db
.venv/bin/python -m notifications serve --db live.db --events events.jsonl --rules seed/seed_rules.json
```

The page gets a replay bar: **Play**/**Pause**, **Next event**, **Play to end**, a speed setting, the stream time, and the latest events. The browser drives it, one request per event, so pausing simply stops sending requests. Rule changes made while paused apply at the current stream time. For example, play to about 10:10, pause "Agent in a state too long", then resume: its alarms close at 10:10 and no new ones open. Progress is saved after every event, so restarting the server picks up where it stopped.

**Or serve a database you already replayed.** Without `--events`, `serve` only reads what is there; alarms then change only when you change a rule.

```
.venv/bin/python -m notifications serve --db demo.db --org seed/org.json --port 8000
```

Open http://127.0.0.1:8000/ for the web page. Pick who you are signed in as, then:

- **Open alarms:** what is breaching now, with the latest value in plain English.
- **Rules:** pause or resume, edit, or delete each rule. Pausing or deleting closes the rule's open alarms.
- **New rule:** choose a template; the form shows that template's settings and scope choices (queues, a group you lead, or specific agents). Invalid input is shown under the form.
- **Recent notifications:** the latest 20, including `closed` ones from pausing a rule.

The page is a thin client over the JSON API below, plus `GET /templates` (each template's settings schema) and `GET /org` (queues and groups). Alarms change on the page only when you change a rule; new events arrive only through `replay`.

Example calls:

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

Endpoints: `POST/GET /rules`, `GET/PATCH/DELETE /rules/{id}`, `GET /alarms`, `GET /notifications`, `GET /templates`, `GET /org`, `GET /replay`, `POST /replay/step` (`{"count": n}`, with `--events`), `GET /` (the page). Invalid rules return 422 `{"field", "reason"}`; PATCH `params` replaces the stored params. Every rule change drains the outbox to the console.

## Restart demo

Stop partway, then rerun the same command; nothing is lost or duplicated.

```
rm -f restart.db
.venv/bin/python -m notifications replay events.jsonl --rules seed/seed_rules.json --org seed/org.json --db restart.db --stop-after 45
.venv/bin/python -m notifications replay events.jsonl --rules seed/seed_rules.json --org seed/org.json --db restart.db
```

The two runs together print the same 28 notifications as one uninterrupted replay. Rerunning on a finished database prints nothing.

## Where things live

- Design doc: [`docs/DESIGN.md`](docs/DESIGN.md), with details in [`docs/DESIGN-DETAILS.md`](docs/DESIGN-DETAILS.md)
- Handoff log (interfaces, decisions, gotchas per task): `docs/HANDOFF.md`

## Write-up

(To be written by the author.)
