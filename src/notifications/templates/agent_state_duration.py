from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation


class StateDurationParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: str
    min_minutes: int = Field(gt=0)


class AgentStateDurationTemplate:
    name = "agent_state_duration"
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
