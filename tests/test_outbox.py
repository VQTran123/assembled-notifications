import pytest

from conftest import FakeNotifier, make_notification, ts
from notifications.outbox import ConsoleNotifier, drain, format_notification
from notifications.store import SqliteStateStore


@pytest.fixture
def store():
    return SqliteStateStore(":memory:")


def test_format_renders_detail():
    text = format_notification(make_notification(
        kind="reminder", condition_at=ts("09:45:00"), title="billing SLA ≥ 100%",
        detail="oldest wait 260s vs SLA 120s (opens ≥ 120s, clears < 108s) (as of 09:45:00, 0m ago)"))
    assert text == ("[09:45:00] REMINDER lead_maria · billing SLA ≥ 100% · oldest wait 260s vs SLA 120s"
                    " (opens ≥ 120s, clears < 108s) (as of 09:45:00, 0m ago)")


def test_format_without_detail_has_no_trailing_separator():
    assert format_notification(make_notification()) == "[09:30:00] OPENED   lead_maria · billing SLA ≥ 100%"
    assert format_notification(make_notification(kind="closed", reason="rule_paused")) == (
        "[09:30:00] CLOSED   lead_maria · billing SLA ≥ 100% reason=rule_paused")


def test_format_reason_only_when_not_cleared():
    assert "reason" not in format_notification(make_notification(kind="resolved", reason="cleared"))
    assert format_notification(make_notification(kind="closed", reason="rule_deleted", detail="x")).endswith(
        " · x reason=rule_deleted")
    assert "reason" not in format_notification(make_notification(kind="opened", reason="x"))


def test_detail_round_trips_through_outbox(store):
    store.add_notification(make_notification(notification_id="d1", detail="17 waiting (opens > 20, clears ≤ 15)",
                                             observed={"tickets_waiting": 17}))
    [n] = store.list_notifications()
    assert n.detail == "17 waiting (opens > 20, clears ≤ 15)" and n.observed == {"tickets_waiting": 17}


def test_drain_sends_once(store):
    store.add_notification(make_notification())
    sent = []
    assert drain(store, FakeNotifier(sent)) == 1 and drain(store, FakeNotifier(sent)) == 0 and len(sent) == 1
    assert store.list_notifications()[0].sent_at == ts("09:30:00")


def test_drain_follows_emission_order(store):
    t = ts("09:30:00")
    ids = ["r:billing:9:resolved:2", "r:billing:10:opened:0", "r:billing:10:reminder:1",
           "r:billing:10:closed:2"]
    late = make_notification(notification_id="r:billing:10:zlate:0", emitted_at=ts("09:31:00"))
    for nid in ids:
        store.add_notification(make_notification(notification_id=nid, emitted_at=t))
    store.add_notification(late)
    sent = []
    drain(store, FakeNotifier(sent))
    assert [n.notification_id for n, _ in sent] == [*ids, late.notification_id]


def test_drain_failure_keeps_earlier_marked(store):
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
