import pytest
from fastapi.testclient import TestClient

from notifications.api import create_app
from notifications.replay import run_replay
from notifications.rules import load_org
from tests.conftest import FakeNotifier


@pytest.fixture
def client(tmp_path):
    store = run_replay("events.jsonl", "seed/seed_rules.json", "seed/org.json",
                       str(tmp_path / "api.db"), FakeNotifier([]))
    return TestClient(create_app(store, load_org("seed/org.json"), FakeNotifier([])))


def test_list_open_alarms_for_owner(client):
    body = client.get("/alarms", params={"status": "open", "owner_id": "lead_maria"}).json()
    assert {(a["rule_id"], a["entity_id"]) for a in body} >= {("r_team_adherence", "a_88"), ("r_team_long_call", "a_07")}
    assert all(a["customer_id"] == "default" and "key" not in a for a in body)


def test_pause_via_patch_emits_closed(client):
    r = client.patch("/rules/r_team_long_call", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    kinds = [n["kind"] for n in client.get("/notifications").json()[:2]]
    assert kinds == ["closed", "closed"]


def test_patch_invalid_params_rejected_and_rule_unchanged(client):
    r = client.patch("/rules/r_billing_at_risk", json={"params": {"threshold_pct": 80, "clear_pct": 90}})
    assert r.status_code == 422 and r.json()["field"] == "params"
    assert client.get("/rules/r_billing_at_risk").json()["params"]["clear_pct"] == 70


def test_create_and_delete_rule(client):
    r = client.post("/rules", json={"rule_id": "r_vip", "owner_id": "lead_maria", "template": "queue_backlog",
                                    "scope": {"queues": ["vip"]}, "params": {"max_waiting": 5}})
    assert r.status_code == 201 and r.json()["params"]["clear_at"] == 0
    assert client.delete("/rules/r_vip").status_code == 204 and client.get("/rules/r_vip").status_code == 404


def test_create_existing_rule_conflicts(client):
    body = client.get("/rules/r_team_long_call").json()
    assert client.post("/rules", json=body).status_code == 409


def test_missing_rule_is_404(client):
    assert client.get("/rules/nope").status_code == 404
    assert client.patch("/rules/nope", json={"enabled": False}).status_code == 404
    assert client.delete("/rules/nope").status_code == 404


def test_patch_unknown_field_is_422(client):
    assert client.patch("/rules/r_team_long_call", json={"bogus": 1}).status_code == 422


def test_patch_params_replaces_whole(client):
    r = client.patch("/rules/r_billing_at_risk", json={"params": {"threshold_pct": 90}})
    assert r.status_code == 200
    assert r.json()["params"] == {"threshold_pct": 90, "clear_pct": 80}


def test_list_rules_by_owner(client):
    rules = client.get("/rules", params={"owner_id": "lead_maria"}).json()
    assert rules and all(r["owner_id"] == "lead_maria" for r in rules)


def test_notifications_json_newest_first_with_iso_times(client):
    body = client.get("/notifications").json()
    assert len(body) == 28
    assert isinstance(body[0]["condition_at"], str) and "T" in body[0]["condition_at"]
    assert [n["emitted_at"] for n in body] == sorted((n["emitted_at"] for n in body), reverse=True)


def test_index_serves_the_rules_and_alarms_page(client):
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert 'id="rule-form"' in r.text and 'id="alarms"' in r.text and 'id="replay"' in r.text


def test_templates_describe_their_params(client):
    templates = {t["name"]: t for t in client.get("/templates").json()}
    assert set(templates) == {"queue_sla", "queue_backlog", "agent_adherence", "agent_state_duration"}
    assert templates["queue_sla"]["entity_kind"] == "queue"
    assert templates["queue_sla"]["label"] == "Queue SLA at risk" and templates["queue_sla"]["description"]
    threshold = templates["queue_sla"]["params"]["properties"]["threshold_pct"]
    assert threshold["title"] == "Alert at" and threshold["unit"] == "% of SLA"
    assert templates["queue_sla"]["params"]["properties"]["threshold_pct"]["default"] == 100
    assert templates["agent_state_duration"]["params"]["required"] == ["state", "min_minutes"]


def test_org_lists_queues_and_groups(client):
    org = client.get("/org").json()
    assert "billing" in org["queues"] and org["groups"]["team_maria"]["lead_id"] == "lead_maria"


def test_open_alarms_carry_title_and_detail(client):
    alarms = client.get("/alarms", params={"status": "open"}).json()
    long_call = next(a for a in alarms if a["rule_id"] == "r_team_long_call" and a["entity_id"] == "a_07")
    assert long_call["title"] == "a_07 on_call ≥ 45 min"
    assert long_call["detail"] and "current_state" not in long_call["detail"]


def test_alarm_of_deleted_rule_has_empty_title(client):
    client.delete("/rules/r_team_long_call")
    closed = [a for a in client.get("/alarms").json() if a["rule_id"] == "r_team_long_call"]
    assert closed and all(a["title"] == "" and a["status"] == "resolved" for a in closed)


@pytest.mark.parametrize("value", [1, 0, -5])
def test_patch_remind_below_minimum_rejected_and_rules_still_list(client, value):
    r = client.patch("/rules/r_team_long_call", json={"remind_every_min": value})
    assert r.status_code == 422
    assert client.get("/rules").status_code == 200
    assert client.get("/rules/r_team_long_call").json()["remind_every_min"] == 15


@pytest.mark.parametrize("scope", [{"agents": []}, {"queues": []}, {"group": ""}])
def test_patch_empty_scope_rejected(client, scope):
    r = client.patch("/rules/r_team_long_call", json={"scope": scope})
    assert r.status_code == 422
    assert client.get("/rules/r_team_long_call").json()["scope"]["group"] == "team_maria"
    assert client.get("/alarms", params={"status": "open", "owner_id": "lead_maria"}).json()


def test_notifications_carry_detail_and_observed(client):
    body = client.get("/notifications").json()
    reminder = next(n for n in body if n["kind"] == "reminder" and n["rule_id"] == "r_billing_at_risk"
                    and n["condition_at"].startswith("2026-05-26T10:15"))
    assert reminder["detail"].startswith("oldest wait 90s vs SLA 120s (opens ≥ 96s, clears < 84s)")
    assert reminder["detail"].endswith("; was 130s at open") and reminder["observed"]["longest_wait_sec"] == 90


def test_notifications_carry_plain_detail(client):
    details = [n["detail"] for n in client.get("/notifications").json()]
    assert "on_call since 09:25" in details and not any("longest_wait_sec" in d for d in details)


def test_body_validation_error_has_field_and_reason(client):
    r = client.post("/rules", json={"rule_id": "r_x", "owner_id": "lead_maria", "template": "queue_backlog",
                                    "scope": {"queues": ["vip"]}, "remind_every_min": "soon"})
    assert r.status_code == 422
    assert set(r.json()) == {"field", "reason"} and r.json()["field"] == "remind_every_min"


def test_patch_remind_error_names_field(client):
    r = client.patch("/rules/r_team_long_call", json={"remind_every_min": 1})
    assert r.json()["field"] == "remind_every_min" and "5" in r.json()["reason"]


def test_rules_carry_a_plain_english_summary(client):
    rule = client.get("/rules/r_billing_backlog").json()
    assert rule["summary"] == "Alert when more than 20 contacts are waiting; clear once 15 or fewer are waiting."
    assert all(r["summary"] for r in client.get("/rules").json())


@pytest.mark.parametrize("rule_id", ["team/a", "q:support", "", "has space"])
def test_rule_id_must_be_url_and_alarm_id_safe(client, rule_id):
    r = client.post("/rules", json={"rule_id": rule_id, "owner_id": "lead_maria", "template": "queue_backlog",
                                    "scope": {"queues": ["vip"]}, "params": {"max_waiting": 5}})
    assert r.status_code == 422 and r.json()["field"] == "rule_id"


def test_deleted_seed_rule_stays_deleted_after_restart(tmp_path):
    from notifications.store import SqliteStateStore
    db = str(tmp_path / "seed.db")

    def app():
        return TestClient(create_app(SqliteStateStore(db), load_org("seed/org.json"), FakeNotifier([]),
                                     events_path="events.jsonl", rules_path="seed/seed_rules.json"))
    first = app()
    assert first.delete("/rules/r_team_long_call").status_code == 204
    restarted = app()
    assert restarted.get("/rules/r_team_long_call").status_code == 404
    assert len(restarted.get("/rules").json()) == 4


def _store_outdated_rule(client):
    """A rule saved before a limit was tightened: clear_pct 0 is no longer allowed."""
    from notifications.rules import Rule, Scope
    store = client.app.state.store
    store.put_rule(Rule(rule_id="r_old", owner_id="lead_maria", template="queue_sla",
                        scope=Scope(queues=["billing"]), params={"threshold_pct": 10, "clear_pct": 0}))


def test_outdated_rule_is_listed_with_its_problem_and_lists_still_work(client):
    _store_outdated_rule(client)
    rules = {r["rule_id"]: r for r in client.get("/rules").json()}
    assert "clear_pct" in rules["r_old"]["problem"] and rules["r_old"]["summary"] == ""
    assert rules["r_sla_breach"]["problem"] is None
    assert client.get("/alarms").status_code == 200


def test_outdated_rule_can_be_fixed_or_deleted(client):
    _store_outdated_rule(client)
    fixed = client.patch("/rules/r_old", json={"params": {"threshold_pct": 10, "clear_pct": 5}})
    assert fixed.status_code == 200 and fixed.json()["problem"] is None
    _store_outdated_rule(client)
    assert client.delete("/rules/r_old").status_code == 204


def test_emptied_rule_list_stays_empty_after_restart(tmp_path):
    from notifications.store import SqliteStateStore
    db = str(tmp_path / "empty.db")

    def app():
        return TestClient(create_app(SqliteStateStore(db), load_org("seed/org.json"), FakeNotifier([]),
                                     events_path="events.jsonl", rules_path="seed/seed_rules.json"))
    first = app()
    for r in first.get("/rules").json():
        assert first.delete(f"/rules/{r['rule_id']}").status_code == 204
    assert app().get("/rules").json() == []
