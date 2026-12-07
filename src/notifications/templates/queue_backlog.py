from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation


class QueueBacklogParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_waiting: int = Field(
        ge=1, title="Alert above", description="Opens when more than this many contacts are waiting.",
        json_schema_extra={"unit": "contacts waiting"})
    clear_at: int | None = Field(
        default=None, ge=0, title="Clear at or below",
        description="Resolves once the queue is down to this many. Leave blank for 5 fewer than the alert level.",
        json_schema_extra={"unit": "contacts waiting"})

    @model_validator(mode="after")
    def _derive_and_check(self) -> "QueueBacklogParams":
        if self.clear_at is None:
            self.clear_at = max(0, self.max_waiting - 5)
        if self.clear_at >= self.max_waiting:
            raise ValueError("clear_at must be < max_waiting")
        return self


class QueueBacklogTemplate:
    name = "queue_backlog"
    label = "Queue backlog"
    description = "Too many contacts are waiting in a queue."
    params_schema = QueueBacklogParams
    entity_kind: Literal["queue", "agent"] = "queue"
    watches = frozenset({"queue_snapshot"})

    def evaluate(self, params: QueueBacklogParams, entity: EntityState, now: datetime) -> Evaluation:
        at = observed_at(entity, "queue_snapshot")
        if at is None:
            return NO_OPINION
        waiting = entity.fields["tickets_waiting"]
        observed = {"tickets_waiting": waiting, "max_waiting": params.max_waiting,
                    "clear_at": params.clear_at}
        return Evaluation(open=waiting > params.max_waiting, clear=waiting <= params.clear_at,
                          condition_at=at, observed=observed, observed_at=at)

    def describe(self, params: QueueBacklogParams, entity_id: str) -> str:
        return f"{entity_id} backlog > {params.max_waiting}"

    def explain(self, params: QueueBacklogParams) -> str:
        return (f"Alert when more than {params.max_waiting} contacts are waiting;"
                f" clear once {params.clear_at} or fewer are waiting.")

    def summarize(self, params: QueueBacklogParams, observed: dict[str, Any]) -> str:
        if "tickets_waiting" not in observed:
            return ""
        return f"{observed['tickets_waiting']} waiting (opens > {params.max_waiting}, clears ≤ {params.clear_at})"

    def at_open(self, observed: dict[str, Any]) -> str | None:
        return f"{observed['tickets_waiting']} waiting" if "tickets_waiting" in observed else None
