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


def make_alarm(rule_id, entity_id, condition_hhmmss, seq=0, **overrides):
    from datetime import timedelta

    from notifications.alarms import Alarm, alarm_id_for
    from notifications.entity import DEFAULT_CUSTOMER, EntityKey

    condition_at = ts(condition_hhmmss)
    fields = dict(
        alarm_id=alarm_id_for(rule_id, entity_id, seq), rule_id=rule_id, owner_id="lead_maria",
        key=EntityKey(DEFAULT_CUSTOMER, entity_id), status="open", condition_at=condition_at,
        opened_at=condition_at, last_notified_at=condition_at,
        next_reminder_at=condition_at + timedelta(minutes=15))
    fields.update(overrides)
    return Alarm(**fields)


@pytest.fixture
def engine(org):
    from notifications.engine import Engine
    from notifications.store import SqliteStateStore

    return Engine(SqliteStateStore(":memory:"), org)


def add_rule(engine, rule_id, template, *, queues=None, agents=None, group=None, params=None,
             owner="lead_maria", remind_every_min=15):
    from notifications.rules import Rule, Scope

    rule = Rule(rule_id=rule_id, owner_id=owner, template=template,
                scope=Scope(queues=queues, agents=agents, group=group),
                params=params or {}, remind_every_min=remind_every_min)
    return engine.upsert_rule(rule)


def kinds(notifs):
    return [(n.rule_id, n.entity_id, n.kind, n.condition_at) for n in notifs]


_notification_ids = itertools.count(1)


def make_notification(**overrides):
    from notifications.alarms import Notification

    fields = dict(
        notification_id=f"n_{next(_notification_ids)}", alarm_id="r:billing:0", owner_id="lead_maria",
        rule_id="r", entity_id="billing", kind="opened", title="billing SLA ≥ 100%", observed={},
        observed_at=None, condition_at=ts("09:30:00"), emitted_at=ts("09:30:00"))
    fields.update(overrides)
    return Notification(**fields)


class FakeNotifier:
    def __init__(self, sent: list):
        self.sent = sent

    def send(self, n, text):
        self.sent.append((n, text))
