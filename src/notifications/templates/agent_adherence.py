from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation, clock


class AdherenceParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_minutes: int = Field(
        gt=0, title="Alert after", description="How long an agent can be out of adherence before you hear about it.",
        json_schema_extra={"unit": "minutes"})


class AgentAdherenceTemplate:
    name = "agent_adherence"
    label = "Agent out of adherence"
    description = "An agent has been off their schedule for too long."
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

    def explain(self, params: AdherenceParams) -> str:
        return (f"Alert when an agent is out of adherence for {params.min_minutes} minutes or more;"
                " clear when they are back in adherence.")

    def summarize(self, params: AdherenceParams, observed: dict[str, Any]) -> str:
        if observed.get("in_violation") is False:
            return "back in adherence"
        start = observed.get("violation_start")
        return f"out of adherence since {clock(start)}" if start is not None else ""

    def at_open(self, observed: dict[str, Any]) -> str | None:
        return None  # the opening value (a start time) never changes while the alarm is open
