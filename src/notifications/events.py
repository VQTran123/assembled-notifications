"""Event models and line parsing for the contact-center event stream."""
import json
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, ValidationError


class QueueSnapshot(BaseModel):
    event_id: str
    ts: AwareDatetime
    type: Literal["queue_snapshot"]
    queue_id: str
    tickets_waiting: int
    longest_wait_sec: int
    sla_target_sec: int
    agents_available: int | None = None
    agents_on_call: int | None = None
    volume_last_15m: int | None = None
    volume_forecast_next_15m: int | None = None

    @property
    def entity_kind(self) -> Literal["queue", "agent"]:
        return "queue"

    @property
    def entity_id(self) -> str:
        return self.queue_id


class AgentStateChange(BaseModel):
    event_id: str
    ts: AwareDatetime
    type: Literal["agent_state_change"]
    agent_id: str
    queue_ids: list[str] | None = None
    previous_state: str | None = None
    previous_state_duration_sec: int | None = None
    new_state: str

    @property
    def entity_kind(self) -> Literal["queue", "agent"]:
        return "agent"

    @property
    def entity_id(self) -> str:
        return self.agent_id


class AdherenceCheck(BaseModel):
    event_id: str
    ts: AwareDatetime
    type: Literal["adherence_check"]
    agent_id: str
    queue_ids: list[str] | None = None
    scheduled_state: str
    actual_state: str
    in_violation: bool
    violation_started_at: AwareDatetime | None = None

    @property
    def entity_kind(self) -> Literal["queue", "agent"]:
        return "agent"

    @property
    def entity_id(self) -> str:
        return self.agent_id


Event = Annotated[QueueSnapshot | AgentStateChange | AdherenceCheck, Field(discriminator="type")]

_adapter: TypeAdapter[Event] = TypeAdapter(Event)


class EventParseError(ValueError):
    """Raised when a line is not a valid event."""


def parse_event(line: str) -> Event:
    try:
        return _adapter.validate_json(line)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise EventParseError(str(exc)) from exc
