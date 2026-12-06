from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation


class AdherenceParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_minutes: int = Field(gt=0)


class AgentAdherenceTemplate:
    name = "agent_adherence"
    params_schema = AdherenceParams
    entity_kind: Literal["queue", "agent"] = "agent"
    watches = frozenset({"adherence_check"})

    def evaluate(self, params: AdherenceParams, entity: EntityState, now: datetime) -> Evaluation:
        at = observed_at(entity, "adherence_check")
        if at is None:
            return NO_OPINION
        start = entity.fields.get("violation_start")
        if not entity.fields.get("in_violation") or start is None:
            return Evaluation(clear=True, observed={"in_violation": False}, observed_at=at)
        due = start + timedelta(minutes=params.min_minutes)
        observed = {"violation_start": start, "min_minutes": params.min_minutes}
        if now >= due:
            return Evaluation(open=True, condition_at=due, observed=observed, observed_at=at)
        return Evaluation(deadline=due, observed=observed, observed_at=at)

    def describe(self, params: AdherenceParams, entity_id: str) -> str:
        return f"{entity_id} out of adherence ≥ {params.min_minutes} min"
