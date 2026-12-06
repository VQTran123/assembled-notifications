import logging

import pytest

from notifications.entity import DEFAULT_CUSTOMER, EntityKey
from notifications.templates import REGISTRY
from tests.conftest import add_rule, kinds, snapshot, state_change, ts


def test_opens_once_and_not_again_while_open(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    n1 = engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n2 = engine.handle_event(snapshot(ts("09:36:00"), "billing", 22, 180, 120), 2)
    assert kinds(n1) == [("r", "billing", "opened", ts("09:30:00"))] and n2 == []


def test_opened_notification_is_written_to_outbox(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    [n] = engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert n.notification_id == f"{n.alarm_id}:opened:0"
    assert n.owner_id == "lead_maria" and n.title == "billing SLA ≥ 100%"
    assert n.observed["longest_wait_sec"] == 130 and n.observed_at == ts("09:30:00")
    assert [x.notification_id for x in engine.store.unsent_notifications()] == [n.notification_id]


def test_reminder_every_15_min_with_observed_age(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    engine.handle_event(snapshot(ts("09:40:00"), "billing", 20, 240, 120), 2)
    n = engine.handle_event(state_change(ts("09:46:00"), "a_1", "available"), 3)
    assert kinds(n) == [("r", "billing", "reminder", ts("09:45:00"))]
    assert n[0].observed_at == ts("09:40:00") and n[0].observed["longest_wait_sec"] == 240
    [alarm] = engine.store.list_alarms(status="open")
    assert alarm.last_notified_at == ts("09:45:00") and alarm.next_reminder_at == ts("10:00:00")


def test_resolves_with_clearing_values(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    [n] = engine.handle_event(snapshot(ts("09:38:00"), "billing", 2, 20, 120), 2)
    assert kinds([n]) == [("r", "billing", "resolved", ts("09:38:00"))]
    assert n.observed["longest_wait_sec"] == 20 and n.reason == "cleared"
    [alarm] = engine.store.list_alarms()
    assert alarm.status == "resolved" and alarm.resolved_at == ts("09:38:00")


@pytest.mark.parametrize("order", ["snapshot_first", "other_first"])
def test_event_at_reminder_time_resolves_without_reminder_either_order(engine, order):  # Review Focus #1
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    evs = [snapshot(ts("09:45:00"), "billing", 1, 10, 120), state_change(ts("09:45:00"), "a_1", "available")]
    if order == "other_first":
        evs.reverse()
    out = [n for i, e in enumerate(evs) for n in engine.handle_event(e, 2 + i)] + engine.finish()
    assert [n.kind for n in out] == ["resolved"]


def test_deadline_fires_without_event_about_entity(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    n = engine.handle_event(state_change(ts("09:56:00"), "a_07", "available"), 2)
    assert kinds(n) == [("r", "a_11", "opened", ts("09:55:00"))] and n[0].emitted_at == ts("09:56:00")


def test_event_cancels_deadline(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    engine.handle_event(state_change(ts("09:30:00"), "a_11", "available"), 2)
    assert engine.handle_event(state_change(ts("10:00:00"), "a_07", "available"), 3) == []


def test_finish_fires_deadline_due_exactly_at_last_ts(engine):    # a_23 at 10:30
    add_rule(engine, "r", "agent_state_duration", agents=["a_23"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:45:00"), "a_23", "on_call"), 1)
    assert engine.handle_event(state_change(ts("10:30:00"), "a_07", "available"), 2) == []
    assert kinds(engine.finish()) == [("r", "a_23", "opened", ts("10:30:00"))]


def test_deadline_due_after_last_event_does_not_fire(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_42"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:48:00"), "a_42", "on_call"), 1)
    assert engine.handle_event(state_change(ts("10:30:00"), "a_07", "available"), 2) == []
    assert engine.finish() == []


def test_duplicate_and_stale_events_ignored(engine):
    add_rule(engine, "r", "queue_backlog", queues=["vip"], params={"max_waiting": 1})
    engine.handle_event(snapshot(ts("10:30:00"), "vip", 0, 0, 60), 1)
    assert engine.handle_event(snapshot(ts("09:49:00"), "vip", 5, 35, 60), 2) == []   # stale (evt_096 shape); would open if applied
    e = snapshot(ts("10:31:00"), "vip", 0, 0, 60)
    engine.handle_event(e, 3)
    assert engine.handle_event(e, 4) == []                                           # duplicate id
    assert engine.store.get_position("replay")[0] == 4


def test_watermark_never_moves_backwards_and_is_persisted(engine):
    engine.handle_event(state_change(ts("10:00:00"), "a_07", "available"), 1)
    engine.handle_event(state_change(ts("09:50:00"), "a_11", "available"), 2)
    assert engine.watermark == ts("10:00:00")
    assert engine.store.get_position("replay") == (2, ts("10:00:00"))
    from notifications.engine import Engine
    assert Engine(engine.store, engine.org).watermark == ts("10:00:00")


def test_skip_records_position(engine):
    engine.skip(7)
    assert engine.store.get_position("replay") == (7, None)


def test_routing_respects_scope_kind_and_enabled(engine):
    add_rule(engine, "in_scope", "queue_sla", queues=["billing"])
    add_rule(engine, "other_queue", "queue_sla", queues=["vip"])
    add_rule(engine, "paused", "queue_sla", queues=["billing"])
    engine.store.put_rule(engine.store.get_rule("paused").model_copy(update={"enabled": False}))
    n = engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert [x.rule_id for x in n] == ["in_scope"]


class _Boom:
    def __init__(self, base):
        self._base = base
        self.name, self.params_schema = "boom", base.params_schema
        self.entity_kind, self.watches = base.entity_kind, base.watches

    def evaluate(self, params, entity, now):
        raise RuntimeError("boom")

    def describe(self, params, entity_id):
        return self._base.describe(params, entity_id)


def test_failing_template_does_not_block_other_rules(engine, monkeypatch, caplog):
    monkeypatch.setitem(REGISTRY, "boom", _Boom(REGISTRY["queue_sla"]))
    add_rule(engine, "a_boom", "boom", queues=["billing"])
    add_rule(engine, "b_ok", "queue_sla", queues=["billing"])
    with caplog.at_level(logging.ERROR, logger="notifications.engine"):
        n = engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert kinds(n) == [("b_ok", "billing", "opened", ts("09:30:00"))]
    assert any("a_boom" in r.getMessage() for r in caplog.records)


def test_rule_failure_rolls_back_its_partial_writes(engine, monkeypatch, caplog):
    add_rule(engine, "a", "queue_sla", queues=["billing"])
    add_rule(engine, "b", "queue_sla", queues=["billing"])
    real_emit = engine._emit

    def emit(rule, alarm, *args, **kwargs):
        if rule.rule_id == "a":
            raise RuntimeError("outbox down")       # after put_alarm already ran
        return real_emit(rule, alarm, *args, **kwargs)

    monkeypatch.setattr(engine, "_emit", emit)
    with caplog.at_level(logging.ERROR, logger="notifications.engine"):
        n = engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    assert [x.rule_id for x in n] == ["b"]
    key = EntityKey(DEFAULT_CUSTOMER, "billing")
    assert engine.store.get_open_alarm("a", key) is None
    assert engine.store.get_open_alarm("b", key) is not None
    assert engine.store.get_position("replay")[0] == 1
