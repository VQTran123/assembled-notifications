import json

import pytest
from pydantic import ValidationError

from notifications.rules import (Rule, RuleValidationError, Scope, load_org,
                                 params_model, resolve_scope, validate_rule)


def test_valid_rule_gets_defaults_filled(org):
    r = validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="queue_sla", scope=Scope(queues=["billing"]), params={"threshold_pct": 80}), org)
    assert r.params == {"threshold_pct": 80, "clear_pct": 70}


@pytest.mark.parametrize("kwargs,field", [
    (dict(template="nope", scope=Scope(queues=["billing"])), "template"),
    (dict(template="queue_sla", scope=Scope(queues=["billing"]), params={"threshold_pct": 0}), "params"),
    (dict(template="queue_sla", scope=Scope(group="team_maria")), "scope"),
    (dict(template="queue_backlog", scope=Scope(queues=["refunds"]), params={"max_waiting": 5}), "scope"),
    (dict(template="agent_adherence", scope=Scope(group="team_sam"), params={"min_minutes": 10}), "scope"),
    (dict(template="agent_adherence", scope=Scope(agents=["a_99"]), params={"min_minutes": 10}), "scope"),
    (dict(template="agent_adherence", scope=Scope(group="nope"), params={"min_minutes": 10}), "scope"),
    (dict(template="agent_adherence", scope=Scope(agents=["a_00"]), params={"min_minutes": 10}), "scope"),
    (dict(template="agent_adherence", scope=Scope(queues=["billing"]), params={"min_minutes": 10}), "scope"),
])
def test_invalid_rules_rejected_with_field(org, kwargs, field):
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(Rule(rule_id="r", owner_id="lead_maria", **kwargs), org)
    assert exc.value.field == field


def test_error_str_includes_field_and_reason(org):
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="nope", scope=Scope(queues=["billing"])), org)
    assert str(exc.value) == f"template: {exc.value.reason}"


def test_params_error_reason_is_readable(org):
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="queue_sla", scope=Scope(queues=["billing"]), params={"threshold_pct": 0}), org)
    assert "threshold_pct" in exc.value.reason


def test_scope_must_set_exactly_one():
    with pytest.raises(ValidationError):
        Scope(queues=["billing"], group="team_maria")
    with pytest.raises(ValidationError):
        Scope()


def test_validate_returns_copy(org):
    r = Rule(rule_id="r", owner_id="lead_maria", template="queue_sla", scope=Scope(queues=["billing"]), params={"threshold_pct": 80})
    validate_rule(r, org)
    assert r.params == {"threshold_pct": 80}


def test_owned_agents_valid(org):
    validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="agent_adherence", scope=Scope(agents=["a_05"]), params={"min_minutes": 10}), org)


def test_resolve_group_scope(org):
    r = Rule(rule_id="r", owner_id="lead_maria", template="agent_adherence", scope=Scope(group="team_maria"), params={"min_minutes": 10})
    assert resolve_scope(r, org) == set(org.groups["team_maria"].agent_ids)


def test_resolve_queue_and_agent_scope(org):
    q = Rule(rule_id="r", owner_id="u", template="queue_sla", scope=Scope(queues=["billing", "vip"]))
    a = Rule(rule_id="r", owner_id="u", template="agent_adherence", scope=Scope(agents=["a_05"]), params={"min_minutes": 10})
    assert resolve_scope(q, org) == {"billing", "vip"}
    assert resolve_scope(a, org) == {"a_05"}


def test_params_model_normalizes(org):
    r = Rule(rule_id="r", owner_id="u", template="queue_backlog", scope=Scope(queues=["billing"]), params={"max_waiting": 20})
    assert params_model(r).clear_at == 15


def test_load_org(tmp_path):
    p = tmp_path / "org.json"
    p.write_text(json.dumps({"queues": ["billing"], "groups": {"t": {"lead_id": "l", "agent_ids": ["a_1"]}}}))
    o = load_org(str(p))
    assert o.queues == ["billing"] and o.groups["t"].lead_id == "l" and o.groups["t"].agent_ids == ["a_1"]


def test_unknown_param_key_rejected(org):
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="queue_sla", scope=Scope(queues=["billing"]), params={"thresold_pct": 50}), org)
    assert exc.value.field == "params"
    assert "thresold_pct" in exc.value.reason


def test_validate_rule_rechecks_whole_rule(org):
    r = validate_rule(Rule(rule_id="r", owner_id="lead_maria", template="queue_sla", scope=Scope(queues=["billing"])), org)
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(r.model_copy(update={"remind_every_min": 1}), org)
    assert exc.value.field == "remind_every_min"


@pytest.mark.parametrize("scope", [dict(queues=[]), dict(agents=[]), dict(group="")])
def test_empty_scope_rejected(scope):
    with pytest.raises(ValidationError):
        Scope(**scope)


def test_validate_rule_rejects_empty_scope(org):
    r = Rule(rule_id="r", owner_id="lead_maria", template="agent_adherence", scope=Scope(agents=["a_05"]),
             params={"min_minutes": 10})
    bad = r.model_copy(update={"scope": Scope.model_construct(queues=None, agents=[], group=None)})
    with pytest.raises(RuleValidationError) as exc:
        validate_rule(bad, org)
    assert exc.value.field == "scope"
