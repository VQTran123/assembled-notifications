import pytest

from notifications.events import EventParseError, parse_event


def test_parses_all_three_types_from_sample_file():
    with open("events.jsonl") as f:
        events = [parse_event(l) for l in f if l.strip()]
    assert len(events) == 96
    assert {type(e).__name__ for e in events} == {"QueueSnapshot", "AgentStateChange", "AdherenceCheck"}


def test_null_queue_ids_is_accepted():  # evt_01HXYZ073
    e = parse_event('{"event_id":"e1","ts":"2026-05-26T10:01:40Z","type":"agent_state_change","agent_id":"a_05","queue_ids":null,"previous_state":"available","previous_state_duration_sec":3610,"new_state":"on_call"}')
    assert e.queue_ids is None and e.entity_kind == "agent" and e.entity_id == "a_05"


def test_null_forecast_is_accepted():  # evt_01HXYZ068
    e = parse_event('{"event_id":"e2","ts":"2026-05-26T10:00:00Z","type":"queue_snapshot","queue_id":"billing","tickets_waiting":14,"longest_wait_sec":200,"sla_target_sec":120,"volume_forecast_next_15m":null}')
    assert e.entity_id == "billing" and e.ts.tzinfo is not None


@pytest.mark.parametrize("line", ["not json", '{"type":"mystery","event_id":"x","ts":"2026-05-26T10:00:00Z"}',
                                  '{"event_id":"x","ts":"2026-05-26T10:00:00Z","type":"queue_snapshot","queue_id":"b"}'])
def test_malformed_lines_raise_parse_error(line):
    with pytest.raises(EventParseError):
        parse_event(line)


def test_non_utc_offsets_are_normalized_to_utc():
    from datetime import timedelta
    e = parse_event('{"event_id":"e3","ts":"2026-05-26T12:00:00+02:00","type":"adherence_check","agent_id":"a_1","scheduled_state":"available","actual_state":"on_call","in_violation":true,"violation_started_at":"2026-05-26T11:30:00+02:00"}')
    assert e.ts.isoformat() == "2026-05-26T10:00:00+00:00"
    assert e.violation_started_at.isoformat() == "2026-05-26T09:30:00+00:00"
    assert e.ts.utcoffset() == timedelta(0)
