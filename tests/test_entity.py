from notifications.entity import DEFAULT_CUSTOMER, EntityKey, apply_event, is_stale, new_entity, observed_at
from tests.conftest import check, snapshot, state_change, ts


def test_state_change_sets_current_state_and_since():
    e = apply_event(new_entity(state_change(ts("09:10:00"), "a_11", "on_call")), state_change(ts("09:10:00"), "a_11", "on_call"))
    assert e.fields["current_state"] == "on_call" and e.state_since == ts("09:10:00")


def test_null_violation_start_falls_back_to_first_seen():
    e = new_entity(check(ts("10:15:30"), "a_23", True))
    e = apply_event(e, check(ts("10:15:30"), "a_23", True, started=None))
    e = apply_event(e, check(ts("10:16:30"), "a_23", True, started=None))
    assert e.fields["violation_start"] == ts("10:15:30")


def test_explicit_violation_start_wins():
    e = apply_event(new_entity(check(ts("09:36:00"), "a_19", True)), check(ts("09:36:00"), "a_19", True, started=ts("09:35:00")))
    assert e.fields["violation_start"] == ts("09:35:00")


def test_violation_first_seen_resets_when_violation_ends():
    e = new_entity(check(ts("10:00:00"), "a_9", True))
    for ev in [check(ts("10:00:00"), "a_9", True), check(ts("10:01:00"), "a_9", False), check(ts("10:20:00"), "a_9", True)]:
        e = apply_event(e, ev)
    assert e.fields["violation_start"] == ts("10:20:00")


def test_staleness_is_per_event_type():
    e = apply_event(new_entity(check(ts("10:00:30"), "a_1", False)), check(ts("10:00:30"), "a_1", False))
    assert is_stale(e, check(ts("10:00:00"), "a_1", False))
    assert not is_stale(e, state_change(ts("10:00:00"), "a_1", "on_call"))


def test_queue_snapshot_fields_key_and_observed_at():
    ev = snapshot(ts("09:00:00"), "billing", 14, 200, 120)
    e = new_entity(ev)
    assert e.key == EntityKey(DEFAULT_CUSTOMER, "billing") and e.kind == "queue"
    e = apply_event(e, ev)
    assert (e.fields["tickets_waiting"], e.fields["longest_wait_sec"], e.fields["sla_target_sec"]) == (14, 200, 120)
    assert observed_at(e, "queue_snapshot") == ts("09:00:00") and observed_at(e, "adherence_check") is None


def test_apply_event_does_not_mutate_input():
    ev = check(ts("10:00:00"), "a_1", True)
    e = new_entity(ev)
    apply_event(e, ev)
    assert e.fields == {} and e.last_ts_by_type == {} and e.violation_first_seen is None
