import pytest

from notifications.entity import DEFAULT_CUSTOMER, EntityKey
from notifications.rules import RuleValidationError
from tests.conftest import add_rule, kinds, snapshot, state_change, ts


def test_create_rule_mid_call_sets_deadline(engine):          # Review Focus #2
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    engine.handle_event(state_change(ts("09:40:00"), "a_07", "available"), 2)
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    n = engine.handle_event(state_change(ts("09:56:00"), "a_07", "on_call"), 3)
    assert kinds(n) == [("r", "a_11", "opened", ts("09:55:00"))]


def test_create_rule_for_unseen_agent_is_noop(engine):        # Review Focus #5
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    assert add_rule(engine, "r", "agent_adherence", agents=["a_31"], params={"min_minutes": 10}) == []


def test_pause_closes_open_alarms_with_notification(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n = engine.upsert_rule(engine.store.get_rule("r").model_copy(update={"enabled": False}))
    assert [(x.kind, x.reason) for x in n] == [("closed", "rule_paused")]


def test_edit_keeps_still_true_alarm_silently(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert add_rule(engine, "r", "queue_sla", queues=["billing"], params={"threshold_pct": 90}) == []


def test_edit_resolves_alarm_no_longer_true(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n = add_rule(engine, "r", "queue_sla", queues=["billing"], params={"threshold_pct": 150, "clear_pct": 140})
    assert [(x.kind, x.reason) for x in n] == [("resolved", "rule_edited")]


def test_delete_closes_and_keeps_history(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert [(x.kind, x.reason) for x in engine.delete_rule("r")] == [("closed", "rule_deleted")]
    assert engine.store.get_rule("r") is None
    assert engine.store.list_alarms(owner_id="lead_maria")[0].status == "resolved"


# beyond the brief's examples

def test_create_rule_already_past_threshold_opens_immediately(engine):
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n = add_rule(engine, "r", "queue_sla", queues=["billing"])
    assert kinds(n) == [("r", "billing", "opened", ts("09:30:00"))]


def test_closing_notifications_carry_watermark_as_condition_at(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    engine.handle_event(state_change(ts("09:37:00"), "a_11", "on_call"), 2)
    n = engine.upsert_rule(engine.store.get_rule("r").model_copy(update={"enabled": False}))
    assert kinds(n) == [("r", "billing", "closed", ts("09:37:00"))]
    [alarm] = engine.store.list_alarms()
    assert alarm.resolve_reason == "rule_paused" and alarm.resolved_at == ts("09:37:00")


def test_edit_scope_resolves_alarms_out_of_scope(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing", "tier_2"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    engine.handle_event(snapshot(ts("09:31:00"), "tier_2", 18, 130, 120), 2)
    n = add_rule(engine, "r", "queue_sla", queues=["tier_2"])
    assert [(x.entity_id, x.kind, x.reason) for x in n] == [("billing", "resolved", "rule_edited")]
    assert [a.key.entity_id for a in engine.store.list_alarms(status="open")] == ["tier_2"]


def test_edit_that_unmeets_a_duration_resolves_and_sets_new_deadline(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    engine.handle_event(state_change(ts("10:00:00"), "a_07", "available"), 2)  # a_11 opens at 09:55
    n = add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 60})
    assert [(x.kind, x.reason) for x in n] == [("resolved", "rule_edited")]
    n = engine.handle_event(state_change(ts("10:11:00"), "a_07", "on_call"), 3)
    assert kinds(n) == [("r", "a_11", "opened", ts("10:10:00"))]


def test_edit_remind_interval_reanchors_on_condition_at(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    engine.handle_event(state_change(ts("09:41:00"), "a_11", "on_call"), 2)
    assert add_rule(engine, "r", "queue_sla", queues=["billing"], remind_every_min=5) == []
    [alarm] = engine.store.list_alarms(status="open")
    assert alarm.next_reminder_at == ts("09:45:00")


def test_edit_without_remind_change_leaves_reminder_alone(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    add_rule(engine, "r", "queue_sla", queues=["billing"], params={"threshold_pct": 90})
    [alarm] = engine.store.list_alarms(status="open")
    assert alarm.next_reminder_at == ts("09:45:00") and alarm.last_notified_at == ts("09:30:00")


def test_pause_drops_deadlines_and_reenable_restores_them(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    rule = engine.store.get_rule("r")
    assert engine.upsert_rule(rule.model_copy(update={"enabled": False})) == []
    assert engine.store.due_deadlines(ts("23:00:00"), inclusive=True) == []
    assert engine.upsert_rule(rule) == []
    key = EntityKey(DEFAULT_CUSTOMER, "a_11")
    assert engine.store.due_deadlines(ts("23:00:00"), inclusive=True) == [("r", key, ts("09:55:00"))]


def test_invalid_rule_writes_nothing(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    with pytest.raises(RuleValidationError):
        add_rule(engine, "r", "queue_sla", queues=["nowhere"])
    assert engine.store.get_rule("r").scope.queues == ["billing"]
    assert [a.status for a in engine.store.list_alarms()] == ["open"]


def test_failure_during_reconcile_rolls_back_everything(engine, monkeypatch):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    watermark = engine.watermark
    add_notification = engine.store.add_notification

    def add_then_fail(n):  # fails after the alarm is resolved and the outbox row written
        add_notification(n)
        raise RuntimeError("boom")

    monkeypatch.setattr(engine.store, "add_notification", add_then_fail)
    with pytest.raises(RuntimeError):
        engine.upsert_rule(engine.store.get_rule("r").model_copy(update={"enabled": False}))
    assert engine.store.get_rule("r").enabled
    assert [a.status for a in engine.store.list_alarms()] == ["open"]
    assert engine.store.count_notifications(engine.store.list_alarms()[0].alarm_id) == 1
    assert engine.watermark == watermark


def test_delete_unknown_rule_raises_key_error(engine):
    with pytest.raises(KeyError):
        engine.delete_rule("nope")
