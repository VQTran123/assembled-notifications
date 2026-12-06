"""Alarm and notification records persisted by the state store."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from notifications.entity import EntityKey


@dataclass
class Alarm:
    alarm_id: str
    rule_id: str
    owner_id: str
    key: EntityKey
    status: Literal["open", "resolved"]
    condition_at: datetime
    opened_at: datetime
    last_notified_at: datetime
    next_reminder_at: datetime | None
    resolved_at: datetime | None = None
    resolve_reason: str | None = None
    last_observed: dict[str, Any] = field(default_factory=dict)
    last_observed_at: datetime | None = None
    opened_observed: dict[str, Any] = field(default_factory=dict)


def alarm_id_for(rule_id: str, entity_id: str, seq: int) -> str:
    """`seq` = alarms already stored for (rule, entity): unique per lifecycle, deterministic on replay."""
    return f"{rule_id}:{entity_id}:{seq}"


@dataclass
class Notification:
    notification_id: str
    alarm_id: str
    owner_id: str
    rule_id: str
    entity_id: str
    kind: Literal["opened", "reminder", "resolved", "closed"]
    title: str
    observed: dict[str, Any]
    observed_at: datetime | None
    condition_at: datetime
    emitted_at: datetime
    detail: str = ""  # plain-English line from the template, rendered by the notifier
    reason: str | None = None
    sent_at: datetime | None = None


def notification_id_for(alarm_id: str, kind: str, seq: int) -> str:
    return f"{alarm_id}:{kind}:{seq}"
