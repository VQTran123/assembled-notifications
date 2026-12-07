from typing import Annotated, Any

from pydantic import BaseModel, Field, ValidationError, model_validator

from notifications.templates import REGISTRY


class Group(BaseModel):
    lead_id: str
    agent_ids: list[str]


class OrgConfig(BaseModel):
    queues: list[str]
    groups: dict[str, Group]


def load_org(path: str) -> OrgConfig:
    with open(path) as f:
        return OrgConfig.model_validate_json(f.read())


NonEmptyList = Annotated[list[str], Field(min_length=1)]


class Scope(BaseModel):
    queues: NonEmptyList | None = None
    agents: NonEmptyList | None = None
    group: Annotated[str, Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "Scope":
        if sum(v is not None for v in (self.queues, self.agents, self.group)) != 1:
            raise ValueError("exactly one of queues, agents, group must be set")
        return self


class Rule(BaseModel):
    # Used in URL paths and as the first part of alarm ids ("rule:entity:n"), so no "/" or ":".
    rule_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    owner_id: str
    template: str
    scope: Scope
    params: dict[str, Any] = {}
    remind_every_min: int = Field(15, ge=5)
    enabled: bool = True


class RuleValidationError(ValueError):
    def __init__(self, field: str, reason: str):
        super().__init__(field, reason)
        self.field = field
        self.reason = reason

    def __str__(self) -> str:
        return f"{self.field}: {self.reason}"


def parse_rule(data: dict[str, Any]) -> Rule:
    """Build a Rule from plain data, reporting pydantic errors as a RuleValidationError."""
    try:
        return Rule.model_validate(data)
    except ValidationError as exc:
        e = exc.errors()[0]
        loc = e["loc"]
        rest = ".".join(str(p) for p in loc[1:])
        raise RuleValidationError(str(loc[0]) if loc else "rule",
                                  f"{rest}: {e['msg']}" if rest else e["msg"]) from exc


def _params_reason(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}" for e in exc.errors()
    )


def _check_scope(rule: Rule, org: OrgConfig, kind: str) -> None:
    scope = rule.scope
    err = lambda reason: RuleValidationError("scope", reason)  # noqa: E731
    if kind == "queue":
        if scope.queues is None:
            raise err(f"template {rule.template} requires a queues scope")
        unknown = [q for q in scope.queues if q not in org.queues]
        if unknown:
            raise err(f"unknown queues: {', '.join(unknown)}")
        return
    if scope.queues is not None:
        raise err(f"template {rule.template} cannot use a queues scope")
    led = {n: g for n, g in org.groups.items() if g.lead_id == rule.owner_id}
    if scope.group is not None:
        if scope.group not in org.groups:
            raise err(f"unknown group: {scope.group}")
        if scope.group not in led:
            raise err(f"group {scope.group} is not led by {rule.owner_id}")
        return
    known = {a for g in org.groups.values() for a in g.agent_ids}
    unknown = [a for a in scope.agents if a not in known]
    if unknown:
        raise err(f"unknown agents: {', '.join(unknown)}")
    owned = {a for g in led.values() for a in g.agent_ids}
    foreign = [a for a in scope.agents if a not in owned]
    if foreign:
        raise err(f"agents not in a group led by {rule.owner_id}: {', '.join(foreign)}")


def validate_rule(rule: Rule, org: OrgConfig) -> Rule:
    rule = parse_rule(rule.model_dump())  # model_copy(update=...) skips field validation
    template = REGISTRY.get(rule.template)
    if template is None:
        raise RuleValidationError("template", f"unknown template: {rule.template}")
    try:
        params = template.params_schema(**rule.params).model_dump()
    except ValidationError as exc:
        raise RuleValidationError("params", _params_reason(exc)) from exc
    _check_scope(rule, org, template.entity_kind)
    return rule.model_copy(update={"params": params})


def resolve_scope(rule: Rule, org: OrgConfig) -> set[str]:
    scope = rule.scope
    if scope.queues is not None:
        return set(scope.queues)
    if scope.agents is not None:
        return set(scope.agents)
    return set(org.groups[scope.group].agent_ids)


def params_model(rule: Rule) -> BaseModel:
    return REGISTRY[rule.template].params_schema(**rule.params)


def params_problem(rule: Rule) -> str | None:
    """Why a stored rule's params no longer validate (e.g. saved before a limit was tightened), or None."""
    try:
        params_model(rule)
    except ValidationError as exc:
        return _params_reason(exc)
    return None


def display_params(rule: Rule) -> BaseModel:
    """Params for wording only (titles, summaries). Never validates, so a stored rule that is no longer
    valid can still be listed, paused or deleted. Never use these to evaluate."""
    try:
        return params_model(rule)
    except ValidationError:
        return REGISTRY[rule.template].params_schema.model_construct(**rule.params)
