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
    label: str  # short name shown to users
    description: str  # one line on what the template watches for
    params_schema: type[BaseModel]
    entity_kind: Literal["queue", "agent"]
    watches: frozenset[str]

    def evaluate(self, params: BaseModel, entity: EntityState, now: datetime) -> Evaluation: ...

    def describe(self, params: BaseModel, entity_id: str) -> str: ...

    def explain(self, params: BaseModel) -> str:
        """The rule's settings as one plain-English sentence, for listing rules."""
        ...

    def summarize(self, params: BaseModel, observed: dict[str, Any]) -> str:
        """One plain-English line about `observed` (an evaluation's values); "" if empty."""
        ...

    def at_open(self, observed: dict[str, Any]) -> str | None:
        """Short headline value for "was <value> at open" on reminders; None if not meaningful."""
        ...


def clock(t: datetime) -> str:
    """HH:MM, or HH:MM:SS when the seconds are not zero."""
    return t.strftime("%H:%M:%S" if t.second else "%H:%M")


def number(x: float) -> str:
    return f"{x:g}"
