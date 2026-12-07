import pytest
from pydantic import ValidationError

from notifications.entity import apply_event, new_entity
from notifications.templates import (NO_OPINION, REGISTRY, AdherenceParams, QueueBacklogParams,
                                     QueueSlaParams, StateDurationParams)
from tests.conftest import check, snapshot, state_change, ts


def _build(event):
    return apply_event(new_entity(event), event)


def queue(wait, sla, at, waiting=0):
    return _build(snapshot(ts(at), "billing", waiting, wait, sla))


def queue_tix(n, at="09:00:00"):
    return _build(snapshot(ts(at), "billing", n, 0, 120))


def agent_violating(start, at):
    return _build(check(ts(at), "a_19", True, started=ts(start)))


def agent_in(state, since):
    return _build(state_change(ts(since), "a_11", state))


def agent_unknown():
    return new_entity(state_change(ts("09:00:00"), "a_11", "x"))


def test_sla_opens_at_threshold_inclusive():
    ev = REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=100), queue(130, 120, at="09:30:00"), ts("09:30:00"))
    assert ev.open and ev.condition_at == ts("09:30:00")
    assert ev.observed["longest_wait_sec"] == 130 and ev.observed_at == ts("09:30:00")


def test_sla_hysteresis_band_is_no_change():
    ev = REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=80), queue(90, 120, at="10:15:00"), ts("10:15:00"))
    assert not ev.open and not ev.clear


def test_sla_clears_below_clear_pct():
    ev = REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=80), queue(30, 120, at="10:30:00"), ts("10:30:00"))
    assert ev.clear


def test_queue_templates_no_snapshot_no_opinion():
    e = new_entity(snapshot(ts("09:00:00"), "billing", 1, 1, 1))
    assert REGISTRY["queue_sla"].evaluate(QueueSlaParams(threshold_pct=80), e, ts("09:00:00")) == NO_OPINION
    assert REGISTRY["queue_backlog"].evaluate(QueueBacklogParams(max_waiting=20), e, ts("09:00:00")) == NO_OPINION


def test_backlog_open_band_clear():
    p = QueueBacklogParams(max_waiting=20)
    assert REGISTRY["queue_backlog"].evaluate(p, queue_tix(22), ts("09:36:00")).open
    band = REGISTRY["queue_backlog"].evaluate(p, queue_tix(17), ts("09:50:00"))
    assert not band.open and not band.clear
    assert REGISTRY["queue_backlog"].evaluate(p, queue_tix(14), ts("10:00:00")).clear


def test_params_reject_clear_not_below_open():
    with pytest.raises(ValidationError):
        QueueSlaParams(threshold_pct=80, clear_pct=80)
    with pytest.raises(ValidationError):
        QueueBacklogParams(max_waiting=20, clear_at=20)


def test_params_derived_defaults():
    assert QueueSlaParams(threshold_pct=80).model_dump() == {"threshold_pct": 80, "clear_pct": 70}
    assert QueueSlaParams(threshold_pct=2).clear_pct == 1
    with pytest.raises(ValidationError):
        QueueSlaParams(threshold_pct=1)  # no clear level below 1% exists
    assert QueueBacklogParams(max_waiting=20).model_dump() == {"max_waiting": 20, "clear_at": 15}
    assert QueueBacklogParams(max_waiting=3).clear_at == 0


def test_adherence_deadline_then_open():
    e = agent_violating(start="09:35:00", at="09:36:00")
    assert REGISTRY["agent_adherence"].evaluate(AdherenceParams(min_minutes=10), e, ts("09:36:00")).deadline == ts("09:45:00")
    ev = REGISTRY["agent_adherence"].evaluate(AdherenceParams(min_minutes=10), e, ts("09:45:00"))
    assert ev.open and ev.condition_at == ts("09:45:00")


def test_adherence_clear_and_no_data():
    p = AdherenceParams(min_minutes=10)
    ok = _build(check(ts("09:50:00"), "a_19", False))
    assert REGISTRY["agent_adherence"].evaluate(p, ok, ts("09:50:00")).clear
    none = new_entity(check(ts("09:50:00"), "a_19", False))
    assert REGISTRY["agent_adherence"].evaluate(p, none, ts("09:50:00")) == NO_OPINION


def test_state_duration_deadline_open_clear():
    p, e = StateDurationParams(state="on_call", min_minutes=45), agent_in("on_call", since="09:10:00")
    assert REGISTRY["agent_state_duration"].evaluate(p, e, ts("09:20:00")).deadline == ts("09:55:00")
    assert REGISTRY["agent_state_duration"].evaluate(p, e, ts("09:55:00")).open
    assert REGISTRY["agent_state_duration"].evaluate(p, agent_in("available", since="10:20:00"), ts("10:20:00")).clear


def test_state_duration_unknown_state_no_opinion():
    assert REGISTRY["agent_state_duration"].evaluate(StateDurationParams(state="on_call", min_minutes=45), agent_unknown(), ts("10:00:00")) == NO_OPINION


def test_describe_strings():
    r = REGISTRY
    assert r["queue_sla"].describe(QueueSlaParams(threshold_pct=100), "billing") == "billing SLA ≥ 100%"
    assert r["queue_backlog"].describe(QueueBacklogParams(max_waiting=20), "billing") == "billing backlog > 20"
    assert r["agent_adherence"].describe(AdherenceParams(min_minutes=10), "a_19") == "a_19 out of adherence ≥ 10 min"
    assert r["agent_state_duration"].describe(StateDurationParams(state="on_call", min_minutes=45), "a_11") == "a_11 on_call ≥ 45 min"


def test_param_ranges_and_defaults():
    for bad in (0, 201, -5):
        with pytest.raises(ValidationError):
            QueueSlaParams(threshold_pct=bad)
    for bad in (0, -3):
        with pytest.raises(ValidationError):
            QueueBacklogParams(max_waiting=bad)
    assert QueueSlaParams().threshold_pct == 100
    assert QueueSlaParams().model_dump() == {"threshold_pct": 100, "clear_pct": 90}


def test_params_models_forbid_unknown_keys():
    from pydantic import ValidationError
    from notifications.templates import QueueSlaParams
    with pytest.raises(ValidationError):
        QueueSlaParams(thresold_pct=50)


def _observed(name, params, entity, now):
    return REGISTRY[name].evaluate(params, entity, ts(now)).observed


def test_summarize_queue_sla():
    p = QueueSlaParams(threshold_pct=80)
    obs = _observed("queue_sla", p, queue(90, 120, at="10:15:00"), "10:15:00")
    assert REGISTRY["queue_sla"].summarize(p, obs) == "oldest wait 90s vs SLA 120s (opens ≥ 96s, clears < 84s)"
    assert REGISTRY["queue_sla"].at_open(obs) == "90s"


def test_summarize_queue_sla_fractional_thresholds():
    p = QueueSlaParams(threshold_pct=90)
    obs = _observed("queue_sla", p, queue(130, 125, at="10:15:00"), "10:15:00")
    assert REGISTRY["queue_sla"].summarize(p, obs) == "oldest wait 130s vs SLA 125s (opens ≥ 112.5s, clears < 100s)"


def test_summarize_queue_backlog():
    p = QueueBacklogParams(max_waiting=20)
    obs = _observed("queue_backlog", p, queue_tix(17), "09:50:00")
    assert REGISTRY["queue_backlog"].summarize(p, obs) == "17 waiting (opens > 20, clears ≤ 15)"
    assert REGISTRY["queue_backlog"].at_open(obs) == "17 waiting"


def test_summarize_adherence_open_and_resolved():
    p, t = AdherenceParams(min_minutes=10), REGISTRY["agent_adherence"]
    obs = _observed("agent_adherence", p, agent_violating(start="09:35:00", at="09:45:00"), "09:45:00")
    assert t.summarize(p, obs) == "out of adherence since 09:35"
    assert t.summarize(p, _observed("agent_adherence", p, _build(check(ts("10:10:30"), "a_19", False)),
                                    "10:10:30")) == "back in adherence"
    assert t.at_open(obs) is None


def test_summarize_adherence_keeps_seconds_when_present():
    p = AdherenceParams(min_minutes=10)
    obs = _observed("agent_adherence", p, agent_violating(start="10:15:30", at="10:25:30"), "10:25:30")
    assert REGISTRY["agent_adherence"].summarize(p, obs) == "out of adherence since 10:15:30"


def test_summarize_state_duration_open_and_resolved():
    p, t = StateDurationParams(state="on_call", min_minutes=45), REGISTRY["agent_state_duration"]
    obs = _observed("agent_state_duration", p, agent_in("on_call", since="09:10:00"), "09:55:00")
    assert t.summarize(p, obs) == "on_call since 09:10"
    done = _observed("agent_state_duration", p, agent_in("available", since="10:20:00"), "10:20:00")
    assert t.summarize(p, done) == "now available"
    assert t.at_open(obs) is None


@pytest.mark.parametrize("name,params", [
    ("queue_sla", QueueSlaParams()), ("queue_backlog", QueueBacklogParams(max_waiting=20)),
    ("agent_adherence", AdherenceParams(min_minutes=10)),
    ("agent_state_duration", StateDurationParams(state="on_call", min_minutes=45))])
def test_summarize_empty_observed_is_empty(name, params):
    assert REGISTRY[name].summarize(params, {}) == "" and REGISTRY[name].at_open({}) is None


def test_explain_sentences():
    r = REGISTRY
    assert r["queue_sla"].explain(QueueSlaParams(threshold_pct=80)) == (
        "Alert when the longest wait reaches 80% of the SLA target; clear once it drops below 70%.")
    assert r["agent_state_duration"].explain(StateDurationParams(state="on_call", min_minutes=45)) == (
        "Alert when an agent is on_call for 45 minutes or more; clear when they leave on_call.")
    assert all(t.label and t.description for t in r.values())


@pytest.mark.parametrize("params", [{"threshold_pct": 10, "clear_pct": 0}, {"threshold_pct": 50, "clear_pct": 0}])
def test_sla_clear_level_of_zero_is_rejected(params):
    # wait * 100 < sla * 0 is never true, so the alarm could never clear
    with pytest.raises(ValidationError):
        QueueSlaParams(**params)


def test_sla_low_threshold_defaults_to_a_reachable_clear_level():
    assert QueueSlaParams(threshold_pct=10).clear_pct == 1
