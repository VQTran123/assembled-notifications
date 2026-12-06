import sqlite3
import pytest

from notifications.alarms import Notification, notification_id_for
from notifications.entity import DEFAULT_CUSTOMER, EntityKey, EntityState
from notifications.rules import Rule, Scope
from notifications.store import SqliteStateStore
from tests.conftest import make_alarm, ts


@pytest.fixture
def store():
    return SqliteStateStore(":memory:")


def make_notification(alarm_id, kind, seq, emitted, **kw):
    return Notification(
        notification_id=notification_id_for(alarm_id, kind, seq), alarm_id=alarm_id, owner_id="lead_maria",
        rule_id="r", entity_id="billing", kind=kind, title="t", observed={"x": 1}, observed_at=None,
        condition_at=ts("09:30:00"), emitted_at=ts(emitted), **kw)


def test_transaction_rolls_back_everything(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.mark_processed("e1")
            store.set_position("replay", 1, ts("09:00:00"))
            raise RuntimeError
    assert store.mark_processed("e1") is True
    assert store.get_position("replay") == (None, None)


def test_nested_transaction_joins_outer(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            with store.transaction():
                store.mark_processed("e1")
            raise RuntimeError
    assert store.mark_processed("e1") is True
    with store.transaction():
        with store.transaction():
            store.mark_processed("e2")
    assert store.mark_processed("e2") is False


def test_mark_processed_duplicate(store):
    assert store.mark_processed("e1") is True
    assert store.mark_processed("e1") is False


def test_one_open_alarm_per_rule_entity(store):
    store.put_alarm(make_alarm("r", "billing", "09:30:00"))
    with pytest.raises(sqlite3.IntegrityError):
        store.put_alarm(make_alarm("r", "billing", "09:40:00", seq=1))
    assert len(store.list_alarms()) == 1


def test_put_alarm_upserts_and_allows_reopen_after_resolve(store):
    a = make_alarm("r", "billing", "09:30:00")
    store.put_alarm(a)
    a.status, a.resolved_at, a.resolve_reason, a.next_reminder_at = "resolved", ts("10:00:00"), "ok", None
    store.put_alarm(a)
    assert store.get_open_alarm("r", a.key) is None
    store.put_alarm(make_alarm("r", "billing", "10:10:00", seq=1))
    assert store.get_open_alarm("r", a.key).condition_at == ts("10:10:00")
    assert store.get_open_alarm("r", a.key) is not None
    assert [x.status for x in store.list_alarms()] == ["resolved", "open"]
    assert len(store.open_alarms_for_rule("r")) == 1
    assert store.list_alarms(status="open")[0].condition_at == ts("10:10:00")
    assert store.list_alarms(owner_id="nobody") == []


def test_due_reminders_strict_vs_inclusive(store):
    store.put_alarm(make_alarm("r", "billing", "09:30:00"))
    store.put_alarm(make_alarm("r", "tier_2", "09:20:00"))
    assert store.due_reminders(ts("09:45:00"), inclusive=False)[0].key.entity_id == "tier_2"
    assert len(store.due_reminders(ts("09:45:00"), inclusive=False)) == 1
    assert [a.key.entity_id for a in store.due_reminders(ts("09:45:00"), inclusive=True)] == ["tier_2", "billing"]


def test_due_deadlines_strict_vs_inclusive(store):
    store.set_deadline("r", EntityKey("default", "a_11"), ts("09:55:00"))
    assert store.due_deadlines(ts("09:55:00"), inclusive=False) == []
    assert len(store.due_deadlines(ts("09:55:00"), inclusive=True)) == 1


def test_deadline_set_replaces_and_clears(store):
    k = EntityKey("default", "a_11")
    store.set_deadline("r", k, ts("09:55:00"))
    store.set_deadline("r", k, ts("10:05:00"))
    store.set_deadline("r2", k, ts("10:00:00"))
    assert store.due_deadlines(ts("11:00:00"), True) == [("r2", k, ts("10:00:00")), ("r", k, ts("10:05:00"))]
    store.clear_deadline("r", k)
    store.clear_deadlines_for_rule("r2")
    assert store.due_deadlines(ts("11:00:00"), True) == []


def test_roundtrips_entity_rule_alarm_notification(store):
    key = EntityKey(DEFAULT_CUSTOMER, "a_11")
    entity = EntityState(
        key=key, kind="agent",
        fields={"in_violation": True, "violation_start": ts("09:10:00"), "current_state": "on_call"},
        state_since=ts("09:10:00"), violation_first_seen=ts("09:11:00"),
        last_ts_by_type={"adherence_check": ts("09:55:00")})
    store.put_entity(entity)
    got = store.get_entity(key)
    assert got == entity
    assert got.fields["violation_start"].tzinfo is not None
    assert store.list_entities("agent") == [entity] and store.list_entities("queue") == []
    assert store.get_entity(EntityKey("default", "zzz")) is None

    rule = Rule(rule_id="r", owner_id="lead_maria", template="queue_backlog",
                scope=Scope(queues=["billing"]), params={"max_waiting": 20, "clear_at": 15})
    store.put_rule(rule)
    assert store.get_rule("r") == rule
    store.put_rule(rule.model_copy(update={"enabled": False}))
    assert store.get_rule("r").enabled is False
    assert store.list_rules(enabled_only=True) == []
    assert len(store.list_rules(owner_id="lead_maria")) == 1 and store.list_rules(owner_id="x") == []
    store.delete_rule("r")
    assert store.get_rule("r") is None

    alarm = make_alarm("r", "a_11", "09:55:00", last_observed={"violation_start": ts("09:10:00"), "n": 2},
                       last_observed_at=ts("09:55:00"), resolve_reason=None)
    store.put_alarm(alarm)
    assert store.get_open_alarm("r", key) == alarm

    n = Notification(
        notification_id=notification_id_for(alarm.alarm_id, "opened", 0), alarm_id=alarm.alarm_id,
        owner_id="lead_maria", rule_id="r", entity_id="a_11", kind="opened", title="t",
        observed={"violation_start": ts("09:10:00")}, observed_at=ts("09:55:00"),
        condition_at=ts("09:55:00"), emitted_at=ts("09:55:00"), reason="because")
    store.add_notification(n)
    assert store.list_notifications() == [n]
    assert store.get_position("s") == (None, None)
    store.set_position("s", 7, ts("09:55:00"))
    store.set_position("s", 8, None)
    assert store.get_position("s") == (8, None)


def test_notification_outbox_ordering_and_sent(store):
    a = make_notification("a", "opened", 0, "09:30:00")
    b = make_notification("a", "reminder", 1, "09:45:00")
    c = make_notification("a", "reminder", 2, "09:45:00")
    d = make_notification("z", "opened", 0, "09:50:00")
    d.owner_id = "lead_sam"
    for n in (b, a, c, d):
        store.add_notification(n)
    assert [n.notification_id for n in store.list_notifications()] == [
        d.notification_id, c.notification_id, b.notification_id, a.notification_id]
    assert [n.notification_id for n in store.unsent_notifications()] == [
        a.notification_id, b.notification_id, c.notification_id, d.notification_id]
    assert store.list_notifications(owner_id="lead_sam") == [d]
    assert len(store.list_notifications(limit=2)) == 2
    assert store.count_notifications("a") == 3 and store.count_notifications("none") == 0
    store.mark_sent(a.notification_id, ts("09:31:00"))
    assert a.notification_id not in [n.notification_id for n in store.unsent_notifications()]
    assert [n for n in store.list_notifications() if n.notification_id == a.notification_id][0].sent_at == ts("09:31:00")


def test_savepoint_rolls_back_only_its_own_writes(store):
    with store.transaction():
        store.mark_processed("outer")
        with pytest.raises(RuntimeError):
            with store.savepoint():
                store.mark_processed("inner")
                raise RuntimeError
        with store.savepoint():
            store.mark_processed("kept")
    assert store.mark_processed("outer") is False
    assert store.mark_processed("kept") is False
    assert store.mark_processed("inner") is True


def test_count_alarms_per_rule_and_entity(store):
    key = EntityKey(DEFAULT_CUSTOMER, "billing")
    assert store.count_alarms("r", key) == 0
    a = make_alarm("r", "billing", "09:30:00", status="resolved")
    store.put_alarm(a)
    store.put_alarm(make_alarm("r", "billing", "09:30:00", seq=1))
    store.put_alarm(make_alarm("other", "billing", "09:30:00"))
    store.put_alarm(make_alarm("r", "vip", "09:30:00"))
    assert store.count_alarms("r", key) == 2
    assert a.alarm_id == "r:billing:0"
