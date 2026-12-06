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


def test_index_page_lists_notifications(client):
    text = client.get("/").text
    assert "a_07 on_call ≥ 45 min" in text and "<table>" in text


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


def test_index_page_shows_plain_detail(client):
    text = client.get("/").text
    assert "<td>on_call since 09:25</td>" in text and "longest_wait_sec" not in text


def test_body_validation_error_has_field_and_reason(client):
    r = client.post("/rules", json={"rule_id": "r_x", "owner_id": "lead_maria", "template": "queue_backlog",
                                    "scope": {"queues": ["vip"]}, "remind_every_min": "soon"})
    assert r.status_code == 422
    assert set(r.json()) == {"field", "reason"} and r.json()["field"] == "remind_every_min"


def test_patch_remind_error_names_field(client):
    r = client.patch("/rules/r_team_long_call", json={"remind_every_min": 1})
    assert r.json()["field"] == "remind_every_min" and "5" in r.json()["reason"]
