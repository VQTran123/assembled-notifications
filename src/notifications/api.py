"""HTTP API (spec §15): rule management, alarms, notifications and a minimal HTML page."""
import dataclasses
import html
import threading
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from notifications.alarms import Alarm, Notification
from notifications.engine import Engine
from notifications.outbox import Notifier, drain, reason_suffix
from notifications.rules import OrgConfig, Rule, RuleValidationError, Scope, parse_rule
from notifications.store import SqliteStateStore


class RulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    params: dict[str, Any] | None = None
    remind_every_min: int | None = Field(None, ge=5)
    enabled: bool | None = None


def _alarm_json(a: Alarm) -> dict[str, Any]:
    d = {f.name: getattr(a, f.name) for f in dataclasses.fields(a) if f.name != "key"}
    d["customer_id"] = a.key.customer_id
    d["entity_id"] = a.key.entity_id
    return jsonable_encoder(d)


def _notification_json(n: Notification) -> dict[str, Any]:
    return jsonable_encoder(dataclasses.asdict(n))


def _row(n: Notification) -> str:
    cells = [n.condition_at.strftime("%H:%M:%S"), n.kind, n.owner_id, n.title, n.detail + reason_suffix(n)]
    return "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in cells) + "</tr>"


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Notifications</title>
<style>
body {{ font-family: sans-serif; margin: 1.5em; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #ccc; padding: 4px 8px; text-align: left; }}
th {{ background: #f0f0f0; }}
</style></head><body>
<h1>Notifications</h1>
<table>
<tr><th>Time</th><th>Kind</th><th>Owner</th><th>Title</th><th>Detail</th></tr>
{rows}
</table>
</body></html>
"""


def create_app(store: SqliteStateStore, org: OrgConfig, notifier: Notifier) -> FastAPI:
    app = FastAPI(title="Intraday notifications")
    engine = Engine(store, org)
    lock = threading.Lock()  # sync endpoints run in a threadpool; serialize store/engine access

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
            return store.get_rule(rule.rule_id).model_dump(mode="json")

    @app.get("/rules")
    def list_rules(owner_id: str | None = None) -> list[dict[str, Any]]:
        with lock:
            return [r.model_dump(mode="json") for r in store.list_rules(owner_id=owner_id)]

    @app.get("/rules/{rule_id}")
    def get_rule(rule_id: str) -> dict[str, Any]:
        with lock:
            return _get_rule(rule_id).model_dump(mode="json")

    @app.patch("/rules/{rule_id}")
    def patch_rule(rule_id: str, patch: RulePatch) -> dict[str, Any]:
        with lock:
            merged = parse_rule({**_get_rule(rule_id).model_dump(), **patch.model_dump(exclude_unset=True)})
            engine.upsert_rule(merged)
            drain(store, notifier)
            return store.get_rule(rule_id).model_dump(mode="json")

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
            return [_alarm_json(a) for a in store.list_alarms(owner_id=owner_id, status=status)]

    @app.get("/notifications")
    def list_notifications(owner_id: str | None = None) -> list[dict[str, Any]]:
        with lock:
            return [_notification_json(n) for n in store.list_notifications(owner_id=owner_id)]

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        with lock:
            rows = "\n".join(_row(n) for n in store.list_notifications())
        return _PAGE.format(rows=rows)

    return app
