import pytest
import itertools
from datetime import datetime

from notifications.events import AdherenceCheck, AgentStateChange, QueueSnapshot
from notifications.rules import Group, OrgConfig

_ids = itertools.count(1)


def _id() -> str:
    return f"evt_test_{next(_ids)}"


def ts(hhmmss: str) -> datetime:
    return datetime.fromisoformat(f"2026-05-26T{hhmmss}+00:00")


def snapshot(t, queue, waiting, wait, sla):
    return QueueSnapshot(event_id=_id(), ts=t, type="queue_snapshot", queue_id=queue,
                         tickets_waiting=waiting, longest_wait_sec=wait, sla_target_sec=sla)


def state_change(t, agent, new_state):
    return AgentStateChange(event_id=_id(), ts=t, type="agent_state_change", agent_id=agent,
                            previous_state=None, new_state=new_state)


def check(t, agent, in_violation, started=None):
    return AdherenceCheck(event_id=_id(), ts=t, type="adherence_check", agent_id=agent,
                          scheduled_state="available",
                          actual_state="on_call" if in_violation else "available",
                          in_violation=in_violation, violation_started_at=started)


@pytest.fixture
def org():
    return OrgConfig(
        queues=["billing", "tier_2", "vip"],
        groups={
            "team_maria": Group(lead_id="lead_maria", agent_ids=[
                "a_05", "a_07", "a_11", "a_19", "a_23", "a_31", "a_42", "a_88"]),
            "team_sam": Group(lead_id="lead_sam", agent_ids=["a_99"]),
        },
    )
