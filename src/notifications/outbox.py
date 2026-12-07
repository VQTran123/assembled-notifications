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


def reason_suffix(n: Notification) -> str:
    """` reason=…` on resolved/closed notifications that did not simply clear."""
    if n.kind in ("resolved", "closed") and n.reason and n.reason != "cleared":
        return f" reason={n.reason}"
    return ""


def format_notification(n: Notification) -> str:
    detail = f" · {n.detail}" if n.detail else ""
    return (f"[{n.condition_at.strftime('%H:%M:%S')}] {n.kind.upper():<8} {n.owner_id} · {n.title}"
            f"{detail}{reason_suffix(n)}")


def drain(store: SqliteStateStore, notifier: Notifier) -> int:
    count = 0
    for n in store.unsent_notifications():
        notifier.send(n, format_notification(n))
        store.mark_sent(n.notification_id, n.emitted_at)
        count += 1
    return count
