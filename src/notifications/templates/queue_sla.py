from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation, number


class QueueSlaParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    threshold_pct: int = Field(
        default=100, ge=2, le=200, title="Alert at",
        description="Opens when the longest wait reaches this share of the queue's SLA target. 100 means the SLA is breached.",
        json_schema_extra={"unit": "% of SLA"})
    clear_pct: int | None = Field(
        default=None, ge=1, title="Clear below",
        description="Resolves once the longest wait drops below this. Leave blank for 10 points under the alert level.",
        json_schema_extra={"unit": "% of SLA"})

    @model_validator(mode="after")
    def _derive_and_check(self) -> "QueueSlaParams":
        if self.clear_pct is None:
            self.clear_pct = max(1, self.threshold_pct - 10)
        if self.clear_pct >= self.threshold_pct:
            raise ValueError("clear_pct must be < threshold_pct")
        return self


class QueueSlaTemplate:
    name = "queue_sla"
    label = "Queue SLA at risk"
    description = "The oldest waiting contact is close to, or past, the queue's SLA target."
    params_schema = QueueSlaParams
    entity_kind: Literal["queue", "agent"] = "queue"
    watches = frozenset({"queue_snapshot"})

    def evaluate(self, params: QueueSlaParams, entity: EntityState, now: datetime) -> Evaluation:
        at = observed_at(entity, "queue_snapshot")
        if at is None:
            return NO_OPINION
        wait = entity.fields["longest_wait_sec"]
        sla = entity.fields["sla_target_sec"]
        observed = {"longest_wait_sec": wait, "sla_target_sec": sla,
                    "threshold_pct": params.threshold_pct, "clear_pct": params.clear_pct}
        return Evaluation(open=wait * 100 >= sla * params.threshold_pct,
                          clear=wait * 100 < sla * params.clear_pct,
                          condition_at=at, observed=observed, observed_at=at)

    def describe(self, params: QueueSlaParams, entity_id: str) -> str:
        return f"{entity_id} SLA ≥ {params.threshold_pct}%"

    def explain(self, params: QueueSlaParams) -> str:
        return (f"Alert when the longest wait reaches {params.threshold_pct}% of the SLA target;"
                f" clear once it drops below {params.clear_pct}%.")

    def summarize(self, params: QueueSlaParams, observed: dict[str, Any]) -> str:
        if "longest_wait_sec" not in observed:
            return ""
        sla = observed["sla_target_sec"]
        return (f"oldest wait {observed['longest_wait_sec']}s vs SLA {sla}s"
                f" (opens ≥ {number(sla * params.threshold_pct / 100)}s,"
                f" clears < {number(sla * params.clear_pct / 100)}s)")

    def at_open(self, observed: dict[str, Any]) -> str | None:
        return f"{observed['longest_wait_sec']}s" if "longest_wait_sec" in observed else None
