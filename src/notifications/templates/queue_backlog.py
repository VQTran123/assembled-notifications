from datetime import datetime
from typing import Literal

from pydantic import BaseModel, model_validator

from notifications.entity import EntityState, observed_at
from notifications.templates.base import NO_OPINION, Evaluation


class QueueBacklogParams(BaseModel):
    max_waiting: int
    clear_at: int | None = None

    @model_validator(mode="after")
    def _derive_and_check(self) -> "QueueBacklogParams":
        if self.clear_at is None:
            self.clear_at = max(0, self.max_waiting - 5)
        if self.clear_at < 0 or self.clear_at >= self.max_waiting:
            raise ValueError("clear_at must be >= 0 and < max_waiting")
        return self


class QueueBacklogTemplate:
    name = "queue_backlog"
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
