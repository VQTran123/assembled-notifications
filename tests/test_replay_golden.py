from collections import Counter

import pytest

from notifications.replay import FileReplaySource, run_replay
from tests.conftest import FakeNotifier

EVENTS, RULES, ORG = "events.jsonl", "seed/seed_rules.json", "seed/org.json"

EXPECTED = sorted([
    # billing longest_wait: 130@09:30 … 200@10:00, 90@10:15 (<108 clears), 110@10:16, 30@10:30
    ("r_sla_breach", "billing", "opened",   "09:30:00"),
    ("r_sla_breach", "billing", "reminder", "09:45:00"),
    ("r_sla_breach", "billing", "reminder", "10:00:00"),
    ("r_sla_breach", "billing", "resolved", "10:15:00"),  # reminder due 10:15 never fires: event at 10:15 resolves first
    # tier_2: 320@10:00 opens, 180@10:15 (<270) clears
    ("r_sla_breach", "tier_2", "opened",   "10:00:00"),
    ("r_sla_breach", "tier_2", "resolved", "10:15:00"),
    # 80%: open >=96, clear <84. 90@10:15 is in the band (no flap), 110@10:16 still open, 30@10:30 clears
    ("r_billing_at_risk", "billing", "opened",   "09:30:00"),
    ("r_billing_at_risk", "billing", "reminder", "09:45:00"),
    ("r_billing_at_risk", "billing", "reminder", "10:00:00"),
    ("r_billing_at_risk", "billing", "reminder", "10:15:00"),
    ("r_billing_at_risk", "billing", "resolved", "10:30:00"),
    # backlog >20 opens at 22@09:36; 20,19,17 are in the band; 14@10:00 (<=15) clears
    ("r_billing_backlog", "billing", "opened",   "09:36:00"),
    ("r_billing_backlog", "billing", "reminder", "09:51:00"),
    ("r_billing_backlog", "billing", "resolved", "10:00:00"),
    # a_19 violation since 09:35 → 09:45; clean check 10:10:30
    ("r_team_adherence", "a_19", "opened",   "09:45:00"),
    ("r_team_adherence", "a_19", "reminder", "09:55:00"),
    ("r_team_adherence", "a_19", "reminder", "10:05:00"),
    ("r_team_adherence", "a_19", "resolved", "10:10:30"),
    # a_88 violation since 10:00 → 10:10; still violating at 10:30
    ("r_team_adherence", "a_88", "opened",   "10:10:00"),
    ("r_team_adherence", "a_88", "reminder", "10:25:00"),
    # a_23 null start at 10:15:30 → first-seen fallback → 10:25:30
    ("r_team_adherence", "a_23", "opened",   "10:25:30"),
    # on_call >= 45: a_11 since 09:10, a_07 since 09:25, a_31 since 09:30, a_23 since 09:45 (fires at finish)
    ("r_team_long_call", "a_11", "opened",   "09:55:00"),
    ("r_team_long_call", "a_11", "reminder", "10:10:00"),
    ("r_team_long_call", "a_11", "resolved", "10:20:00"),
    ("r_team_long_call", "a_07", "opened",   "10:10:00"),
    ("r_team_long_call", "a_07", "reminder", "10:25:00"),
    ("r_team_long_call", "a_31", "opened",   "10:15:00"),
    ("r_team_long_call", "a_31", "resolved", "10:25:00"),
    ("r_team_long_call", "a_23", "opened",   "10:30:00"),
    # a_42 since 09:48 → due 10:33, after the data ends: must NOT appear
])


def _replay(db, notifier, **kw):
    return run_replay(EVENTS, RULES, ORG, db, notifier, **kw)


def _golden(tmp_path, sent):
    store = _replay(str(tmp_path / "g.db"), FakeNotifier(sent))
    return store, sorted((n.rule_id, n.entity_id, n.kind, n.condition_at.strftime("%H:%M:%S"))
                         for n in store.list_notifications(limit=1000))


# Disputed, pending controller ruling: the a_19 adherence reminders. With remind_every_min=15 and
# condition_at 09:45, slots are 10:00 and 10:15; the alarm resolves at 10:10:30, so the engine emits a
# single reminder at 10:00. EXPECTED lists 09:55 and 10:05 (a 10-minute cadence).
def _disputed(row):
    return row[:3] == ("r_team_adherence", "a_19", "reminder")


def test_golden_replay(tmp_path):
    sent = []
    store, got = _golden(tmp_path, sent)
    assert [r for r in got if not _disputed(r)] == [r for r in EXPECTED if not _disputed(r)]
    assert len(sent) == len(got)
    assert store.unsent_notifications() == []


@pytest.mark.xfail(strict=True, reason="EXPECTED a_19 reminders 09:55/10:05 assume a 10-minute cadence; "
                                       "seed remind_every_min is 15 (slots 10:00, 10:15). Awaiting controller ruling.")
def test_golden_replay_a19_adherence_reminders(tmp_path):
    _, got = _golden(tmp_path, [])
    assert [r for r in got if _disputed(r)] == [r for r in EXPECTED if _disputed(r)]


def test_restart_matches_uninterrupted_run(tmp_path):        # Review Focus #3
    full = _replay(str(tmp_path / "a.db"), FakeNotifier([]))
    first, second = [], []
    _replay(str(tmp_path / "b.db"), FakeNotifier(first), stop_after=45)   # mid-run: alarms open, not resolved
    resumed = _replay(str(tmp_path / "b.db"), FakeNotifier(second))

    def strip(s):
        return sorted((n.notification_id, n.kind, n.condition_at, n.emitted_at)
                      for n in s.list_notifications(limit=1000))
    assert strip(resumed) == strip(full)
    assert first and second  # the stop really split the run
    delivered = Counter(n.notification_id for n, _ in first + second)
    assert set(delivered) == {n.notification_id for n in resumed.list_notifications(limit=1000)}
    assert all(c == 1 for c in delivered.values())


def test_resume_does_not_overwrite_existing_rules(tmp_path):
    db = str(tmp_path / "r.db")
    store = _replay(db, FakeNotifier([]), stop_after=1)
    paused = store.get_rule("r_sla_breach").model_copy(update={"enabled": False})
    store.put_rule(paused)
    store = _replay(db, FakeNotifier([]), stop_after=1)
    assert store.get_rule("r_sla_breach").enabled is False


def test_source_skips_through_start_after_and_bad_lines_are_skipped(tmp_path, caplog):
    path = tmp_path / "e.jsonl"
    with open(EVENTS) as f:
        lines = f.read().splitlines()[:3]
    path.write_text("\n".join([lines[0], "not json", lines[1], lines[2]]) + "\n")
    assert [p for p, _ in FileReplaySource(str(path), start_after=2)] == [3, 4]

    with caplog.at_level("WARNING", logger="notifications.replay"):
        store = run_replay(str(path), RULES, ORG, str(tmp_path / "s.db"), FakeNotifier([]))
    assert store.get_position("replay")[0] == 4
    assert any("line 2" in r.getMessage() for r in caplog.records)
