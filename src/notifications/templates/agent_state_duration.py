from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation, clock


class StateDurationParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: str = Field(
        title="State", description="The agent state to watch.",
        json_schema_extra={"examples": ["on_call", "on_break", "in_meeting", "available"]})
    min_minutes: int = Field(
        gt=0, title="Alert after", description="How long an agent can stay in that state before you hear about it.",
        json_schema_extra={"unit": "minutes"})


class AgentStateDurationTemplate:
    name = "agent_state_duration"
    label = "Agent in a state too long"
    description = "An agent has stayed in one state, such as on a call, for too long."
    params_schema = StateDurationParams
    entity_kind: Literal["queue", "agent"] = "agent"
    watches = frozenset({"agent_state_change"})

    def evaluate(self, params: StateDurationParams, entity: EntityState, now: datetime) -> Evaluation:
        current = entity.fields.get("current_state")
        since = entity.state_since
        at = observed_at(entity, "agent_state_change")
        if current is None or since is None:
            return NO_OPINION
        observed = {"current_state": current, "state_since": since,
                    "state": params.state, "min_minutes": params.min_minutes}
        if current != params.state:
            return Evaluation(clear=True, observed=observed, observed_at=at)
        due = since + timedelta(minutes=params.min_minutes)
        if now >= due:
            return Evaluation(open=True, condition_at=due, observed=observed, observed_at=at)
        return Evaluation(deadline=due, observed=observed, observed_at=at)

    def describe(self, params: StateDurationParams, entity_id: str) -> str:
        return f"{entity_id} {params.state} ≥ {params.min_minutes} min"

    def explain(self, params: StateDurationParams) -> str:
        return (f"Alert when an agent is {params.state} for {params.min_minutes} minutes or more;"
                f" clear when they leave {params.state}.")

    def summarize(self, params: StateDurationParams, observed: dict[str, Any]) -> str:
        current, since = observed.get("current_state"), observed.get("state_since")
        if current is None or since is None:
            return ""
        return f"{current} since {clock(since)}" if current == params.state else f"now {current}"

    def at_open(self, observed: dict[str, Any]) -> str | None:
        return None  # the opening value (a start time) never changes while the alarm is open
