import pytest

from conftest import FakeNotifier, make_notification, ts
from notifications.outbox import ConsoleNotifier, drain, format_notification
from notifications.store import SqliteStateStore


@pytest.fixture
def store():
    return SqliteStateStore(":memory:")


def test_format_reminder_shows_data_age():
    text = format_notification(make_notification(
        kind="reminder", condition_at=ts("09:45:00"), observed_at=ts("09:40:00"),
        title="billing SLA ≥ 100%", observed={"longest_wait_sec": 240}))
    assert text.startswith("[09:45:00] REMINDER lead_maria · billing SLA ≥ 100% · ")
    assert "longest_wait_sec=240" in text and "(as of 09:40:00, 5m ago)" in text


def test_format_opened_has_no_age_and_renders_datetimes():
    text = format_notification(make_notification(
        observed={"a": 1, "since": ts("09:10:00"), "b": "x"}))
    assert text == "[09:30:00] OPENED   lead_maria · billing SLA ≥ 100% · a=1, since=09:10:00, b=x"


def test_format_reason_only_when_not_cleared():
    assert "reason" not in format_notification(make_notification(kind="resolved", reason="cleared"))
    assert format_notification(make_notification(kind="closed", reason="rule_deleted")).endswith(
        " reason=rule_deleted")
    assert "reason" not in format_notification(make_notification(kind="opened", reason="x"))


def test_drain_sends_once(store):
    store.add_notification(make_notification())
    sent = []
    assert drain(store, FakeNotifier(sent)) == 1 and drain(store, FakeNotifier(sent)) == 0 and len(sent) == 1
    assert store.list_notifications()[0].sent_at == ts("09:30:00")


def test_drain_order_and_failure_keeps_earlier_marked(store):
    a = make_notification(notification_id="b", emitted_at=ts("09:31:00"))
    b = make_notification(notification_id="z", emitted_at=ts("09:30:00"))
    c = make_notification(notification_id="a", emitted_at=ts("09:30:00"))
    for n in (a, b, c):
        store.add_notification(n)
    sent = []
    drain(store, FakeNotifier(sent))
    assert [n.notification_id for n, _ in sent] == ["a", "z", "b"]

    store.add_notification(make_notification(notification_id="f1", emitted_at=ts("09:40:00")))
    store.add_notification(make_notification(notification_id="f2", emitted_at=ts("09:41:00")))

    class Boom:
        def __init__(self):
            self.calls = 0

        def send(self, n, text):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        drain(store, Boom())
    assert [n.notification_id for n in store.unsent_notifications()] == ["f2"]


def test_console_notifier_prints_and_logs(tmp_path, capsys):
    log = tmp_path / "out.log"
    notifier = ConsoleNotifier(str(log))
    notifier.send(make_notification(), "hello")
    notifier.send(make_notification(), "world")
    assert capsys.readouterr().out == "hello\nworld\n"
    assert log.read_text(encoding="utf-8") == "hello\nworld\n"
