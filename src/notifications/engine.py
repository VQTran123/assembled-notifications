"""Alarm engine: routes events to rules, drives the OPEN -> RESOLVED lifecycle and fires
deadlines and reminders on event time, writing notifications to the outbox."""
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator, Mapping

from notifications.alarms import Alarm, Notification, alarm_id_for, notification_id_for
from notifications.entity import EntityKey, EntityState, apply_event, is_stale, new_entity
from notifications.events import Event
from notifications.rules import OrgConfig, Rule, display_params, params_model, params_problem, resolve_scope, validate_rule
from notifications.store import SqliteStateStore
from notifications.templates import REGISTRY, Evaluation, Template

log = logging.getLogger("notifications.engine")


def _next_slot(anchor: datetime, remind: timedelta, after: datetime, inclusive: bool) -> datetime:
    """First reminder slot `anchor + k*remind` (k >= 1) not yet passed at `after`.
    A slot has passed if it is before `after`, or at it when `inclusive`."""
    k = (after - anchor) // remind
    if inclusive or anchor + k * remind < after:
        k += 1
    return anchor + max(k, 1) * remind


class Engine:
    def __init__(self, store: SqliteStateStore, org: OrgConfig,
                 templates: Mapping[str, Template] = REGISTRY, source_id: str = "replay"):
        self.store = store
        self.org = org
        self._templates = templates
        self.source_id = source_id
        _, self.watermark = store.get_position(source_id)
        self._emitted: list[Notification] = []

    # public API
    def handle_event(self, event: Event, position: int) -> list[Notification]:
        """The per-event order of work (docs/DESIGN-DETAILS.md), in one transaction with the stream position."""
        with self._unit_of_work():
            if self.store.mark_processed(event.event_id):
                self._process(event)
            else:
                log.warning("duplicate event %s skipped", event.event_id)
            self.store.set_position(self.source_id, position, self.watermark)
        return self._emitted

    def skip(self, position: int) -> None:
        """Record the position of an unparseable line."""
        with self.store.transaction():
            self.store.set_position(self.source_id, position, self.watermark)

    def finish(self) -> list[Notification]:
        """End of input: fire everything due at or before the watermark."""
        with self._unit_of_work():
            if self.watermark is not None:
                self._advance(self.watermark, inclusive=True)
        return self._emitted

    def reset(self) -> None:
        """Forget all stream-derived state (alarms, notifications, entities, deadlines, position,
        watermark) so the stream can be replayed from the start. Rules are kept."""
        with self.store.transaction():
            self.store.clear_runtime_state()
        self.watermark = None
        self._emitted = []

    def upsert_rule(self, rule: Rule) -> list[Notification]:
        """Create, edit, pause or re-enable a rule, reconciling its alarms and deadlines.
        Validation errors raise before any write; any other failure writes nothing."""
        rule = validate_rule(rule, self.org)
        with self._unit_of_work():
            old = self.store.get_rule(rule.rule_id)
            self.store.put_rule(rule)
            if self.watermark is not None:
                self._reconcile(old, rule, self.watermark)
        return self._emitted

    def delete_rule(self, rule_id: str) -> list[Notification]:
        """Close the rule's open alarms (history kept), drop its deadlines, delete the rule."""
        with self._unit_of_work():
            rule = self.store.get_rule(rule_id)
            if rule is None:
                raise KeyError(rule_id)
            for alarm in self.store.open_alarms_for_rule(rule_id):
                self._resolve(rule, alarm, self.watermark, reason="rule_deleted", kind="closed")
            self.store.clear_deadlines_for_rule(rule_id)
            self.store.delete_rule(rule_id)
        return self._emitted

    # rule changes
    def _reconcile(self, old: Rule | None, rule: Rule, now: datetime) -> None:
        """Bring alarms and deadlines in line with a changed rule, evaluated at `now`.
        Closing notifications use the rule the alarm was opened under (`old`)."""
        self.store.clear_deadlines_for_rule(rule.rule_id)
        closing = old or rule
        if not rule.enabled:
            for alarm in self.store.open_alarms_for_rule(rule.rule_id):
                self._resolve(closing, alarm, now, reason="rule_paused", kind="closed")
            return
        scope = resolve_scope(rule, self.org)
        for alarm in self.store.open_alarms_for_rule(rule.rule_id):
            if alarm.key.entity_id not in scope:
                self._resolve(closing, alarm, now, reason="rule_edited")
        template = self._templates[rule.template]
        params = params_model(rule)
        for entity in self.store.list_entities(template.entity_kind):
            if entity.key.entity_id not in scope:
                continue
            ev = template.evaluate(params, entity, now)
            alarm = self.store.get_open_alarm(rule.rule_id, entity.key)
            if alarm is None:
                self._apply(rule, entity, ev, now)
            elif ev.open or (not ev.clear and ev.deadline is None):
                self._keep(old, rule, alarm, ev, now)
            else:
                if ev.observed:
                    alarm.last_observed, alarm.last_observed_at = ev.observed, ev.observed_at
                self._resolve(closing, alarm, now, reason="rule_edited")
                if ev.deadline is not None:
                    self.store.set_deadline(rule.rule_id, entity.key, ev.deadline)

    def _keep(self, old: Rule | None, rule: Rule, alarm: Alarm, ev: Evaluation, now: datetime) -> None:
        """An alarm still true under the edited rule stays open silently. A new reminder interval
        re-anchors its slots on condition_at."""
        if ev.observed:
            alarm.last_observed, alarm.last_observed_at = ev.observed, ev.observed_at
        if old is not None and old.remind_every_min != rule.remind_every_min:
            alarm.next_reminder_at = _next_slot(
                alarm.condition_at, timedelta(minutes=rule.remind_every_min), now, inclusive=False)
        self.store.put_alarm(alarm)

    # event processing
    @contextmanager
    def _unit_of_work(self) -> Iterator[None]:
        self._emitted = []
        watermark = self.watermark
        try:
            with self.store.transaction():
                yield
        except BaseException:
            self.watermark, self._emitted = watermark, []
            raise

    def _process(self, event: Event) -> None:
        if self.watermark is None or event.ts > self.watermark:
            self._advance(event.ts, inclusive=False)
            self.watermark = event.ts
        entity = self.store.get_entity(new_entity(event).key) or new_entity(event)
        if is_stale(entity, event):
            log.warning("stale %s %s for %s dropped", event.type, event.event_id, event.entity_id)
            return
        entity = apply_event(entity, event)
        self.store.put_entity(entity)
        for rule in self._route(event):
            self._evaluate_rule(rule, entity, self.watermark)

    def _route(self, event: Event) -> list[Rule]:
        routed = []
        for rule in self.store.list_rules(enabled_only=True):
            template = self._templates.get(rule.template)
            if template is None or template.entity_kind != event.entity_kind or event.type not in template.watches:
                continue
            try:
                scope = resolve_scope(rule, self.org)
            except Exception:  # e.g. org.json edited after the rule was stored
                log.warning("rule %s scope no longer resolves against the org config; skipped", rule.rule_id)
                continue
            problem = params_problem(rule)
            if problem:  # e.g. saved before a validation limit was tightened; edit the rule to fix it
                log.warning("rule %s settings are no longer valid (%s); skipped", rule.rule_id, problem)
                continue
            if event.entity_id in scope:
                routed.append(rule)
        return routed

    @contextmanager
    def _isolated(self, rule_id: str, entity_id: str) -> Iterator[None]:
        """Rule isolation: a failing rule leaves no writes or notifications; others proceed."""
        emitted = len(self._emitted)
        try:
            with self.store.savepoint():
                yield
        except Exception:
            del self._emitted[emitted:]
            log.exception("rule %s failed for %s; skipped", rule_id, entity_id)

    def _evaluate_rule(self, rule: Rule, entity: EntityState, now: datetime) -> None:
        with self._isolated(rule.rule_id, entity.key.entity_id):
            ev = self._templates[rule.template].evaluate(params_model(rule), entity, now)
            self._apply(rule, entity, ev, now)

    # timers
    def _advance(self, now: datetime, inclusive: bool) -> None:
        """Fire deadlines and reminders due before `now` (or at it, if inclusive), merged in due-time
        order with deadlines first on a tie. Timers created while firing are never due in this pass
        (an open at `now` schedules its first reminder after `now`), so one fetch is enough."""
        timers = [(due, 0, (rule_id, key)) for rule_id, key, due in self.store.due_deadlines(now, inclusive)]
        timers += [(a.next_reminder_at, 1, a) for a in self.store.due_reminders(now, inclusive)]
        for _due, kind, item in sorted(timers, key=lambda t: t[:2]):  # stable: store order within a tie
            if kind == 0:
                self._fire_deadline(*item, now)
            else:
                self._due_reminder(item, now, inclusive)

    def _fire_deadline(self, rule_id: str, key: EntityKey, now: datetime) -> None:
        self.store.clear_deadline(rule_id, key)
        rule = self.store.get_rule(rule_id)
        entity = self.store.get_entity(key)
        if rule is None or not rule.enabled or entity is None:
            return
        self._evaluate_rule(rule, entity, now)

    def _due_reminder(self, alarm: Alarm, now: datetime, inclusive: bool) -> None:
        current = self.store.get_open_alarm(alarm.rule_id, alarm.key)
        if current is None or current.alarm_id != alarm.alarm_id:
            return  # resolved by an earlier timer in this pass
        rule = self.store.get_rule(alarm.rule_id)
        if rule is None:
            log.warning("alarm %s has no rule %s; reminder skipped", alarm.alarm_id, alarm.rule_id)
            return
        with self._isolated(rule.rule_id, alarm.key.entity_id):
            self._fire_reminder(rule, current, now, inclusive)

    def _fire_reminder(self, rule: Rule, alarm: Alarm, now: datetime, inclusive: bool) -> None:
        """One reminder for the latest passed slot, however many passed; then the next unpassed slot."""
        remind = timedelta(minutes=rule.remind_every_min)
        alarm.next_reminder_at = _next_slot(alarm.condition_at, remind, now, inclusive)
        alarm.last_notified_at = alarm.next_reminder_at - remind
        self.store.put_alarm(alarm)
        self._emit(rule, alarm, "reminder", alarm.last_notified_at, alarm.last_observed,
                   alarm.last_observed_at, now)

    # lifecycle
    def _apply(self, rule: Rule, entity: EntityState, ev: Evaluation, now: datetime) -> None:
        alarm = self.store.get_open_alarm(rule.rule_id, entity.key)
        if alarm is None:
            if ev.open:
                self._open(rule, entity, ev, now)
            elif ev.deadline is not None:
                self.store.set_deadline(rule.rule_id, entity.key, ev.deadline)
            elif ev.clear:
                self.store.clear_deadline(rule.rule_id, entity.key)
        elif ev.clear:
            self._resolve(rule, alarm, now, reason="cleared", ev=ev)
        elif ev.deadline is not None:
            # The condition restarted and isn't due yet (e.g. a new violation after a lost "back in
            # adherence" check, or on_break -> on_break). The old problem is over: resolve it and
            # wait for the new deadline, as _reconcile does for edited rules.
            self._resolve(rule, alarm, now, reason="cleared", ev=ev)
            self.store.set_deadline(rule.rule_id, entity.key, ev.deadline)
        elif ev.observed:
            alarm.last_observed, alarm.last_observed_at = ev.observed, ev.observed_at
            self.store.put_alarm(alarm)

    def _open(self, rule: Rule, entity: EntityState, ev: Evaluation, now: datetime) -> None:
        condition_at = ev.condition_at or now
        remind = timedelta(minutes=rule.remind_every_min)
        self.store.clear_deadline(rule.rule_id, entity.key)
        seq = self.store.count_alarms(rule.rule_id, entity.key)
        alarm = Alarm(
            alarm_id=alarm_id_for(rule.rule_id, entity.key.entity_id, seq),
            rule_id=rule.rule_id, owner_id=rule.owner_id, key=entity.key, status="open",
            condition_at=condition_at, opened_at=now, last_notified_at=condition_at,
            next_reminder_at=_next_slot(condition_at, remind, now, inclusive=True),
            last_observed=ev.observed, last_observed_at=ev.observed_at, opened_observed=ev.observed)
        self.store.put_alarm(alarm)
        self._emit(rule, alarm, "opened", condition_at, ev.observed, ev.observed_at, now)

    def _resolve(self, rule: Rule, alarm: Alarm, now: datetime, reason: str,
                 kind: str = "resolved", ev: Evaluation | None = None) -> None:
        """Close an open alarm. With an evaluation, report its values; otherwise the last seen."""
        if ev is not None and ev.observed:
            alarm.last_observed, alarm.last_observed_at = ev.observed, ev.observed_at
        alarm.status, alarm.resolved_at, alarm.resolve_reason = "resolved", now, reason
        self.store.put_alarm(alarm)
        condition_at = (ev.condition_at if ev is not None else None) or now
        self._emit(rule, alarm, kind, condition_at, alarm.last_observed, alarm.last_observed_at, now,
                   reason=reason)

    def _emit(self, rule: Rule, alarm: Alarm, kind: str, condition_at: datetime,
              observed: dict[str, Any], observed_at: datetime | None, now: datetime,
              reason: str | None = None) -> None:
        seq = self.store.count_notifications(alarm.alarm_id)
        entity_id = alarm.key.entity_id
        template, params = self._templates[rule.template], display_params(rule)
        notification = Notification(
            notification_id=notification_id_for(alarm.alarm_id, kind, seq), alarm_id=alarm.alarm_id,
            owner_id=alarm.owner_id, rule_id=rule.rule_id, entity_id=entity_id, kind=kind,
            title=template.describe(params, entity_id),
            detail=self._detail(template, params, kind, alarm, observed, observed_at, condition_at),
            observed=observed, observed_at=observed_at, condition_at=condition_at, emitted_at=now,
            reason=reason)
        self.store.add_notification(notification)
        self._emitted.append(notification)

    @staticmethod
    def _detail(template: Template, params: Any, kind: str, alarm: Alarm, observed: dict[str, Any],
                observed_at: datetime | None, condition_at: datetime) -> str:
        """Template summary; data age for snapshot-based (queue) templates only, since agent values
        are start times that stay current; reminders add the value the alarm opened with."""
        detail = template.summarize(params, observed)
        if detail and template.entity_kind == "queue" and observed_at is not None:
            age = int((condition_at - observed_at).total_seconds() // 60)
            detail += f" (as of {observed_at.strftime('%H:%M:%S')}, {age}m ago)"
        if kind == "reminder" and (was := template.at_open(alarm.opened_observed)):
            detail += f"; was {was} at open"
        return detail
