"""Per-queue and per-agent entity state that rule templates evaluate against."""
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal, NamedTuple

from notifications.events import AdherenceCheck, AgentStateChange, Event, QueueSnapshot

DEFAULT_CUSTOMER = "default"


class EntityKey(NamedTuple):
    customer_id: str
    entity_id: str


@dataclass
class EntityState:
    key: EntityKey
    kind: Literal["queue", "agent"]
    fields: dict[str, Any] = field(default_factory=dict)
    state_since: datetime | None = None
    violation_first_seen: datetime | None = None
    last_ts_by_type: dict[str, datetime] = field(default_factory=dict)


def new_entity(event: Event) -> EntityState:
    return EntityState(key=EntityKey(DEFAULT_CUSTOMER, event.entity_id), kind=event.entity_kind)


def is_stale(entity: EntityState, event: Event) -> bool:
    last = entity.last_ts_by_type.get(event.type)
    return last is not None and event.ts < last


def observed_at(entity: EntityState, event_type: str) -> datetime | None:
    return entity.last_ts_by_type.get(event_type)


def apply_event(entity: EntityState, event: Event) -> EntityState:
    """Return an updated copy of `entity`; the input is never mutated."""
    fields = dict(entity.fields)
    state_since = entity.state_since
    first_seen = entity.violation_first_seen
    if isinstance(event, QueueSnapshot):
        fields.update(tickets_waiting=event.tickets_waiting,
                      longest_wait_sec=event.longest_wait_sec,
                      sla_target_sec=event.sla_target_sec)
    elif isinstance(event, AgentStateChange):
        fields["current_state"] = event.new_state
        state_since = event.ts
    elif isinstance(event, AdherenceCheck):
        if event.in_violation:
            if first_seen is None:
                first_seen = event.ts
            violation_start = event.violation_started_at or first_seen
        else:
            first_seen = None
            violation_start = None
        fields.update(in_violation=event.in_violation, violation_start=violation_start,
                      scheduled_state=event.scheduled_state, actual_state=event.actual_state)
    return replace(entity, fields=fields, state_since=state_since, violation_first_seen=first_seen,
                   last_ts_by_type={**entity.last_ts_by_type, event.type: event.ts})
