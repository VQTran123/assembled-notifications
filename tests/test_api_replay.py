"""Stepping through the events file from the API (the web page's replay controls)."""
import pytest
from fastapi.testclient import TestClient

from notifications.api import create_app
from notifications.replay import run_replay
from notifications.rules import load_org
from notifications.store import SqliteStateStore
from tests.conftest import FakeNotifier
from tests.test_replay_golden import EVENTS, EXPECTED, ORG, RULES


def _app(db, events=EVENTS):
    store = SqliteStateStore(str(db))
    return TestClient(create_app(store, load_org(ORG), FakeNotifier([]), events_path=events, rules_path=RULES))


@pytest.fixture
def client(tmp_path):
    return _app(tmp_path / "step.db")


def _all_notifications(client):
    return sorted((n["rule_id"], n["entity_id"], n["kind"], n["condition_at"][11:19])
                  for n in client.get("/notifications").json())


def test_status_before_any_step(client):
    status = client.get("/replay").json()
    assert status["enabled"] and status["position"] == 0 and status["total"] == 96
    assert status["done"] is False and status["stream_time"] is None and status["recent"] == []
    assert len(client.get("/rules").json()) == 5  # seeded from --rules


def test_step_processes_one_event_and_describes_it(client):
    body = client.post("/replay/step", json={"count": 1}).json()
    assert body["position"] == 1 and len(body["processed"]) == 1
    event = body["processed"][0]
    assert event["position"] == 1 and event["type"] and event["text"]
    assert body["stream_time"] == event["ts"] and body["recent"][0] == event


def test_stepping_one_at_a_time_matches_the_golden_replay(client):
    while not client.post("/replay/step", json={"count": 1}).json()["done"]:
        pass
    assert _all_notifications(client) == EXPECTED
    status = client.get("/replay").json()
    assert status["position"] == 96 and status["done"]
    assert client.post("/replay/step").json()["processed"] == []  # finished: nothing more to do


def test_pausing_a_rule_mid_replay_closes_its_alarms_at_stream_time(client):
    def long_call_open():
        return [a for a in client.get("/alarms", params={"status": "open"}).json()
                if a["rule_id"] == "r_team_long_call"]

    while not long_call_open():
        client.post("/replay/step", json={"count": 1})
    paused_at = client.get("/replay").json()["stream_time"]
    assert client.patch("/rules/r_team_long_call", json={"enabled": False}).status_code == 200

    closed = [n for n in client.get("/notifications").json()
              if n["rule_id"] == "r_team_long_call" and n["kind"] == "closed"]
    assert closed and all(n["condition_at"] == paused_at and n["reason"] == "rule_paused" for n in closed)

    while not client.post("/replay/step", json={"count": 10}).json()["done"]:
        pass
    later = [n for n in client.get("/notifications").json()
             if n["rule_id"] == "r_team_long_call" and n["condition_at"] > paused_at]
    assert later == [] and long_call_open() == []


def test_restarted_server_resumes_where_it_stopped(tmp_path):
    db = tmp_path / "resume.db"
    _app(db).post("/replay/step", json={"count": 30})
    resumed = _app(db)
    assert resumed.get("/replay").json()["position"] == 30
    while not resumed.post("/replay/step", json={"count": 50}).json()["done"]:
        pass
    assert _all_notifications(resumed) == EXPECTED


def test_step_count_is_validated(client):
    r = client.post("/replay/step", json={"count": 0})
    assert r.status_code == 422 and r.json()["field"] == "count"


def test_replay_off_without_events(tmp_path):
    client = TestClient(create_app(SqliteStateStore(str(tmp_path / "x.db")), load_org(ORG), FakeNotifier([])))
    assert client.get("/replay").json() == {"enabled": False}
    assert client.post("/replay/step").status_code == 404


def test_database_already_replayed_shows_as_finished(tmp_path):
    db = tmp_path / "done.db"
    run_replay(EVENTS, RULES, ORG, str(db), FakeNotifier([]))
    client = _app(db)
    status = client.get("/replay").json()
    assert status["done"] and status["position"] == 96
    assert client.post("/replay/step").json()["processed"] == []
    assert _all_notifications(client) == EXPECTED  # nothing replayed twice, nothing re-sent


def test_start_over_clears_state_keeps_rules_and_replays_identically(client):
    while not client.post("/replay/step", json={"count": 50}).json()["done"]:
        pass
    status = client.post("/replay/reset").json()
    assert status["position"] == 0 and not status["done"] and status["stream_time"] is None and status["recent"] == []
    assert client.get("/alarms").json() == [] and client.get("/notifications").json() == []
    assert len(client.get("/rules").json()) == 5
    while not client.post("/replay/step", json={"count": 50}).json()["done"]:
        pass
    assert _all_notifications(client) == EXPECTED


def test_start_over_mid_replay_uses_the_rules_as_edited(client):
    client.post("/replay/step", json={"count": 20})
    client.patch("/rules/r_team_long_call", json={"enabled": False})
    client.post("/replay/reset")
    while not client.post("/replay/step", json={"count": 50}).json()["done"]:
        pass
    got = _all_notifications(client)
    assert all(rule != "r_team_long_call" for rule, *_ in got)
    assert got == [n for n in EXPECTED if n[0] != "r_team_long_call"]


def test_start_over_needs_replay(tmp_path):
    client = TestClient(create_app(SqliteStateStore(str(tmp_path / "x.db")), load_org(ORG), FakeNotifier([])))
    assert client.post("/replay/reset").status_code == 404
