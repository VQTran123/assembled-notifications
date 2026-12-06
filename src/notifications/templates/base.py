"""Template protocol and the Evaluation result shared by all rule templates."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from notifications.entity import EntityState


@dataclass(frozen=True)
class Evaluation:
    """`open`: condition true now. `clear`: past the clear threshold. Neither: no change
    (hysteresis band, waiting on `deadline`, or no data)."""
    open: bool = False
    clear: bool = False
    condition_at: datetime | None = None
    deadline: datetime | None = None
    observed: dict[str, Any] = field(default_factory=dict)
    observed_at: datetime | None = None


NO_OPINION = Evaluation()


class Template(Protocol):
    name: str
    params_schema: type[BaseModel]
    entity_kind: Literal["queue", "agent"]
    watches: frozenset[str]

    def evaluate(self, params: BaseModel, entity: EntityState, now: datetime) -> Evaluation: ...

    def describe(self, params: BaseModel, entity_id: str) -> str: ...
