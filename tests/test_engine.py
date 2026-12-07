import logging

import pytest

from notifications.entity import DEFAULT_CUSTOMER, EntityKey
from notifications.templates import REGISTRY
from tests.conftest import add_rule, check, kinds, snapshot, state_change, ts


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
    assert n[0].detail == ("oldest wait 240s vs SLA 120s (opens ≥ 120s, clears < 108s)"
                           " (as of 09:40:00, 5m ago); was 130s at open")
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
def test_event_at_reminder_time_resolves_without_reminder_either_order(engine, order):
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


@pytest.mark.parametrize("after, inclusive, expected", [
    ("09:20:00", False, "09:45:00"),   # before the anchor: first slot
    ("09:30:00", True, "09:45:00"),    # at the anchor: k >= 1
    ("09:45:00", False, "09:45:00"),   # strict: a slot at `after` has not passed yet
    ("09:45:00", True, "10:00:00"),    # inclusive: a slot at `after` has passed
    ("10:31:00", False, "10:45:00"),
])
def test_next_slot(after, inclusive, expected):
    from datetime import timedelta

    from notifications.engine import _next_slot
    assert _next_slot(ts("09:30:00"), timedelta(minutes=15), ts(after), inclusive) == ts(expected)


def test_long_gap_emits_one_reminder_for_latest_passed_slot(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    n = engine.handle_event(state_change(ts("10:31:00"), "a_1", "available"), 2)
    assert kinds(n) == [("r", "billing", "reminder", ts("10:30:00"))]
    for i, t in enumerate(["10:32:00", "10:33:00", "10:45:00"]):
        assert engine.handle_event(state_change(ts(t), "a_1", "available"), 3 + i) == []
    n = engine.handle_event(state_change(ts("10:46:00"), "a_1", "available"), 6)
    assert kinds(n) == [("r", "billing", "reminder", ts("10:45:00"))]


def test_finish_inclusive_reminder_schedules_next_slot(engine):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    engine.handle_event(state_change(ts("10:00:00"), "a_1", "available"), 2)
    assert kinds(engine.finish()) == [("r", "billing", "reminder", ts("10:00:00"))]
    assert engine.store.list_alarms()[0].next_reminder_at == ts("10:15:00")


def test_backdated_open_has_no_reminder_in_same_call(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    n = engine.handle_event(state_change(ts("10:20:00"), "a_07", "available"), 2)
    assert kinds(n) == [("r", "a_11", "opened", ts("09:55:00"))]
    assert engine.store.list_alarms()[0].next_reminder_at == ts("10:25:00")
    n = engine.handle_event(state_change(ts("10:26:00"), "a_07", "on_call"), 3)
    assert kinds(n) == [("r", "a_11", "reminder", ts("10:25:00"))]


def test_reopen_with_same_condition_at_creates_new_alarm(engine):
    from tests.conftest import check
    add_rule(engine, "r", "agent_adherence", agents=["a_31"], params={"min_minutes": 5})
    engine.handle_event(check(ts("09:00:00"), "a_31", True, ts("08:50:00")), 1)
    engine.handle_event(check(ts("09:01:00"), "a_31", False), 2)
    n = engine.handle_event(check(ts("09:02:00"), "a_31", True, ts("08:50:00")), 3)
    assert kinds(n) == [("r", "a_31", "opened", ts("08:55:00"))]
    alarms = engine.store.list_alarms()
    assert [(a.alarm_id, a.status) for a in alarms] == [("r:a_31:0", "resolved"), ("r:a_31:1", "open")]
    assert n[0].alarm_id == "r:a_31:1" and n[0].notification_id == "r:a_31:1:opened:0"


def test_upsert_rejects_rule_that_skipped_validation(engine):
    from notifications.rules import RuleValidationError

    add_rule(engine, "r", "queue_sla", queues=["billing"])
    with pytest.raises(RuleValidationError):
        engine.upsert_rule(engine.store.get_rule("r").model_copy(update={"remind_every_min": 1}))
    assert engine.store.get_rule("r").remind_every_min == 15


def test_detail_opened_and_resolved_texts(engine):
    add_rule(engine, "q", "queue_backlog", queues=["billing"], params={"max_waiting": 20})
    add_rule(engine, "s", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    [o] = engine.handle_event(snapshot(ts("09:36:00"), "billing", 22, 10, 120), 1)
    assert o.detail == "22 waiting (opens > 20, clears ≤ 15) (as of 09:36:00, 0m ago)"
    engine.handle_event(state_change(ts("09:40:00"), "a_11", "on_call"), 2)
    out = engine.handle_event(state_change(ts("10:26:00"), "a_05", "on_call"), 3)
    [a] = [n for n in out if n.rule_id == "s"]
    assert a.detail == "on_call since 09:40"  # agent templates: no data-age suffix
    [r] = engine.handle_event(state_change(ts("10:30:00"), "a_11", "available"), 4)
    assert r.kind == "resolved" and r.detail == "now available"
    [alarm] = [x for x in engine.store.list_alarms() if x.rule_id == "q"]
    assert alarm.opened_observed["tickets_waiting"] == 22


@pytest.mark.parametrize("a07_since,expected", [
    # reminder due 10:10 before a_07's deadline 10:11
    ("09:26:00", [("r", "a_11", "reminder", ts("10:10:00")), ("r", "a_07", "opened", ts("10:11:00"))]),
    # tie at 10:10: the deadline fires first
    ("09:25:00", [("r", "a_07", "opened", ts("10:10:00")), ("r", "a_11", "reminder", ts("10:10:00"))]),
])
def test_timers_fire_in_due_time_order(engine, a07_since, expected):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11", "a_07"],
             params={"state": "on_call", "min_minutes": 45})
    engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
    engine.handle_event(state_change(ts(a07_since), "a_07", "on_call"), 2)
    engine.handle_event(state_change(ts("09:56:00"), "a_05", "available"), 3)  # a_11 opens at 09:55
    assert kinds(engine.handle_event(state_change(ts("10:12:00"), "a_05", "on_call"), 4)) == expected


def test_reminder_skipped_if_alarm_resolved_earlier_in_same_advance(engine, monkeypatch):
    add_rule(engine, "r", "queue_sla", queues=["billing"])
    engine.handle_event(snapshot(ts("09:30:00"), "billing", 18, 130, 120), 1)
    [alarm] = engine.store.list_alarms(status="open")
    real = engine.store.due_reminders

    def due_then_resolved(now, inclusive):
        due = real(now, inclusive)
        alarm.status = "resolved"
        engine.store.put_alarm(alarm)  # as if an earlier timer in this advance resolved it
        return due
    monkeypatch.setattr(engine.store, "due_reminders", due_then_resolved)
    assert engine.handle_event(state_change(ts("09:46:00"), "a_1", "available"), 2) == []


def test_duplicate_event_logged_at_warning(engine, caplog):
    ev = state_change(ts("09:10:00"), "a_11", "on_call")
    engine.handle_event(ev, 1)
    with caplog.at_level(logging.WARNING, logger="notifications.engine"):
        engine.handle_event(ev, 2)
    assert [r.levelno for r in caplog.records if "duplicate" in r.getMessage()] == [logging.WARNING]


def test_rule_with_removed_group_is_skipped_not_fatal(engine, caplog):
    from notifications.rules import Rule, Scope

    add_rule(engine, "ok", "agent_state_duration", agents=["a_11"], params={"state": "on_call", "min_minutes": 45})
    engine.store.put_rule(Rule(rule_id="gone", owner_id="lead_maria", template="agent_state_duration",
                               scope=Scope(group="team_removed"), params={"state": "on_call", "min_minutes": 45}))
    with caplog.at_level(logging.WARNING, logger="notifications.engine"):
        engine.handle_event(state_change(ts("09:10:00"), "a_11", "on_call"), 1)
        out = engine.handle_event(state_change(ts("09:56:00"), "a_07", "available"), 2)
    assert kinds(out) == [("ok", "a_11", "opened", ts("09:55:00"))]
    assert any(r.levelno == logging.WARNING and "gone" in r.getMessage() for r in caplog.records)


def test_new_adherence_violation_not_yet_due_resolves_stale_alarm(engine):
    # The "back in adherence" check was lost: a fresh violation must not extend the old alarm.
    add_rule(engine, "r", "agent_adherence", agents=["a_19"], params={"min_minutes": 10})
    opened = engine.handle_event(check(ts("09:50:00"), "a_19", True, ts("09:35:00")), 1)
    assert kinds(opened) == [("r", "a_19", "opened", ts("09:45:00"))]
    n = engine.handle_event(check(ts("10:31:00"), "a_19", True, ts("10:30:00")), 2)
    assert [k[2] for k in kinds(n)] == ["reminder", "resolved"]  # one collapsed reminder for the gap, then resolve
    assert engine.store.get_open_alarm("r", EntityKey(DEFAULT_CUSTOMER, "a_19")) is None
    later = engine.handle_event(check(ts("10:41:00"), "a_19", True, ts("10:30:00")), 3)
    assert kinds(later) == [("r", "a_19", "opened", ts("10:40:00"))]


def test_same_state_again_restarts_the_clock_and_resolves(engine):
    add_rule(engine, "r", "agent_state_duration", agents=["a_11"], params={"state": "on_break", "min_minutes": 15})
    engine.handle_event(state_change(ts("09:00:00"), "a_11", "on_break"), 1)
    assert [k[2] for k in kinds(engine.handle_event(state_change(ts("09:20:00"), "a_07", "available"), 2))] == ["opened"]
    n = engine.handle_event(state_change(ts("09:21:00"), "a_11", "on_break"), 3)
    assert [k[2] for k in kinds(n)] == ["resolved"]
    again = engine.handle_event(state_change(ts("09:37:00"), "a_07", "available"), 4)
    assert kinds(again) == [("r", "a_11", "opened", ts("09:36:00"))]


def test_rule_whose_params_no_longer_validate_is_skipped_with_a_warning(engine, caplog):
    from notifications.rules import Rule, Scope
    add_rule(engine, "ok", "queue_backlog", queues=["billing"], params={"max_waiting": 5})
    engine.store.put_rule(Rule(rule_id="old", owner_id="lead_maria", template="queue_sla",
                               scope=Scope(queues=["billing"]), params={"threshold_pct": 10, "clear_pct": 0}))
    with caplog.at_level(logging.WARNING, logger="notifications.engine"):
        out = engine.handle_event(snapshot(ts("09:00:00"), "billing", 9, 300, 120), 1)
    assert [k[0] for k in kinds(out)] == ["ok"]
    assert any("old" in r.getMessage() and "no longer valid" in r.getMessage() for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)  # skipped, not crashed
