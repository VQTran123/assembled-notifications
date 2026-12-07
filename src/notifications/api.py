"""HTTP API: rule management, alarms, notifications, and a static page for configuring
rules and viewing open alarms (a thin client over these endpoints)."""
import dataclasses
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from notifications.alarms import Alarm, Notification
from notifications.engine import Engine
from notifications.outbox import Notifier, drain
from notifications.replay import ReplaySession, seed_rules
from notifications.rules import (OrgConfig, Rule, RuleValidationError, Scope, display_params, params_problem,
                                 parse_rule)
from notifications.store import SqliteStateStore
from notifications.templates import REGISTRY

INDEX_HTML = Path(__file__).parent / "static" / "index.html"


class ReplayStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(1, ge=1, le=1000)


class RulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    params: dict[str, Any] | None = None
    remind_every_min: int | None = Field(None, ge=5)
    enabled: bool | None = None


def _alarm_json(a: Alarm, rule: Rule | None) -> dict[str, Any]:
    """Alarm fields plus `title` and `detail` in the template's words (empty if the rule is gone)."""
    d = {f.name: getattr(a, f.name) for f in dataclasses.fields(a) if f.name != "key"}
    d["customer_id"] = a.key.customer_id
    d["entity_id"] = a.key.entity_id
    d["title"] = d["detail"] = ""
    if rule is not None:
        template, params = REGISTRY[rule.template], display_params(rule)
        d["title"] = template.describe(params, a.key.entity_id)
        d["detail"] = template.summarize(params, a.last_observed)
    return jsonable_encoder(d)


def _notification_json(n: Notification) -> dict[str, Any]:
    return jsonable_encoder(dataclasses.asdict(n))


def _rule_json(rule: Rule) -> dict[str, Any]:
    """The stored rule plus `summary` (its settings as one sentence) and `problem`: why its settings are
    no longer valid, or None. An invalid rule is listed, but the engine skips it until it is edited."""
    d = rule.model_dump(mode="json")
    d["problem"] = params_problem(rule)
    d["summary"] = "" if d["problem"] else REGISTRY[rule.template].explain(display_params(rule))
    return d


def create_app(store: SqliteStateStore, org: OrgConfig, notifier: Notifier,
               events_path: str | None = None, rules_path: str | None = None) -> FastAPI:
    """With `events_path`, the page can step through that file (POST /replay/step) using the same
    engine as the rules API, so rule changes made mid-replay apply at the current stream time."""
    app = FastAPI(title="Intraday notifications")
    app.state.store = store
    engine = Engine(store, org)
    lock = threading.Lock()  # sync endpoints run in a threadpool; serialize store/engine access
    if rules_path is not None:
        seed_rules(engine, rules_path)
        drain(store, notifier)
    replay = ReplaySession(engine, notifier, events_path) if events_path is not None else None

    @app.exception_handler(RuleValidationError)
    def _invalid(_: Request, exc: RuleValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"field": exc.field, "reason": exc.reason})

    @app.exception_handler(RequestValidationError)
    def _invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        """Same {"field", "reason"} shape as rule validation; field is the first loc after "body"."""
        err = exc.errors()[0]
        loc = [str(p) for p in err["loc"]]
        field = loc[1] if len(loc) > 1 else (loc[0] if loc else "body")
        return JSONResponse(status_code=422, content={"field": field, "reason": err["msg"]})

    def _get_rule(rule_id: str) -> Rule:
        rule = store.get_rule(rule_id)
        if rule is None:
            raise HTTPException(status_code=404, detail=f"rule {rule_id} not found")
        return rule

    @app.post("/rules", status_code=201)
    def create_rule(rule: Rule) -> dict[str, Any]:
        with lock:
            if store.get_rule(rule.rule_id) is not None:
                raise HTTPException(status_code=409, detail=f"rule {rule.rule_id} exists")
            engine.upsert_rule(rule)
            drain(store, notifier)
            return _rule_json(store.get_rule(rule.rule_id))

    @app.get("/rules")
    def list_rules(owner_id: str | None = None) -> list[dict[str, Any]]:
        with lock:
            return [_rule_json(r) for r in store.list_rules(owner_id=owner_id)]

    @app.get("/rules/{rule_id}")
    def get_rule(rule_id: str) -> dict[str, Any]:
        with lock:
            return _rule_json(_get_rule(rule_id))

    @app.patch("/rules/{rule_id}")
    def patch_rule(rule_id: str, patch: RulePatch) -> dict[str, Any]:
        with lock:
            merged = parse_rule({**_get_rule(rule_id).model_dump(), **patch.model_dump(exclude_unset=True)})
            engine.upsert_rule(merged)
            drain(store, notifier)
            return _rule_json(store.get_rule(rule_id))

    @app.delete("/rules/{rule_id}", status_code=204)
    def delete_rule(rule_id: str) -> Response:
        with lock:
            _get_rule(rule_id)
            engine.delete_rule(rule_id)
            drain(store, notifier)
        return Response(status_code=204)

    @app.get("/alarms")
    def list_alarms(status: str | None = None, owner_id: str | None = None) -> list[dict[str, Any]]:
        with lock:
            return [_alarm_json(a, store.get_rule(a.rule_id))
                    for a in store.list_alarms(owner_id=owner_id, status=status)]

    @app.get("/notifications")
    def list_notifications(owner_id: str | None = None) -> list[dict[str, Any]]:
        with lock:
            return [_notification_json(n) for n in store.list_notifications(owner_id=owner_id)]

    @app.get("/templates")
    def list_templates() -> list[dict[str, Any]]:
        """What the rule form needs: each template's entity kind and its params JSON schema."""
        return [{"name": t.name, "label": t.label, "description": t.description, "entity_kind": t.entity_kind,
                 "params": t.params_schema.model_json_schema()} for t in REGISTRY.values()]

    @app.get("/org")
    def get_org() -> dict[str, Any]:
        return org.model_dump()

    def _replay() -> ReplaySession:
        if replay is None:
            raise HTTPException(status_code=404, detail="replay is off: start serve with --events")
        return replay

    @app.get("/replay")
    def replay_status() -> dict[str, Any]:
        if replay is None:
            return {"enabled": False}
        with lock:
            return {"enabled": True, **replay.status()}

    @app.post("/replay/step")
    def replay_step(step: ReplayStep | None = None) -> dict[str, Any]:
        session = _replay()
        with lock:
            processed = session.step((step or ReplayStep()).count)
            return {"enabled": True, "processed": processed, **session.status()}

    @app.post("/replay/reset")
    def replay_reset() -> dict[str, Any]:
        """Clear alarms, notifications, entity state and progress; keep the rules."""
        session = _replay()
        with lock:
            session.reset()
            return {"enabled": True, **session.status()}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(INDEX_HTML, media_type="text/html")

    return app
