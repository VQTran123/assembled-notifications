from datetime import datetime
from typing import Protocol

from notifications.alarms import Notification
from notifications.store import SqliteStateStore


class Notifier(Protocol):
    def send(self, n: Notification, text: str) -> None: ...


class ConsoleNotifier:
    def __init__(self, log_path: str | None = None):
        self.log_path = log_path

    def send(self, n: Notification, text: str) -> None:
        print(text, flush=True)
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(text + "\n")


def _hms(t: datetime) -> str:
    return t.strftime("%H:%M:%S")


def _value(v) -> str:
    return _hms(v) if isinstance(v, datetime) else str(v)


def format_notification(n: Notification) -> str:
    detail = ", ".join(f"{k}={_value(v)}" for k, v in n.observed.items())
    if n.observed_at is not None:
        age = int((n.condition_at - n.observed_at).total_seconds() // 60)
        detail += f" (as of {_hms(n.observed_at)}, {age}m ago)"
    if n.kind in ("resolved", "closed") and n.reason and n.reason != "cleared":
        detail += f" reason={n.reason}"
    return f"[{_hms(n.condition_at)}] {n.kind.upper():<8} {n.owner_id} · {n.title} · {detail}"


def drain(store: SqliteStateStore, notifier: Notifier) -> int:
    count = 0
    for n in sorted(store.unsent_notifications(), key=lambda n: (n.emitted_at, n.notification_id)):
        notifier.send(n, format_notification(n))
        store.mark_sent(n.notification_id, n.emitted_at)
        count += 1
    return count
