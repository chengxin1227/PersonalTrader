from datetime import date, datetime, timedelta, timezone

from monitor.models import Alert
from monitor.store import Store


def test_cooldown_and_price_state(tmp_path):
    store = Store(tmp_path)
    state = store.load_state()
    now = datetime.now(timezone.utc)

    assert store.last_price(state, "AAPL") is None
    store.set_last_price(state, "aapl", 190.5)
    assert store.last_price(state, "AAPL") == 190.5

    store.mark_fired(state, "rule-1", now - timedelta(minutes=10))
    assert store.in_cooldown(state, "rule-1", 60, now)
    assert not store.in_cooldown(state, "rule-1", 5, now)
    assert not store.in_cooldown(state, "missing", 60, now)

    first = now - timedelta(minutes=6)
    assert store.note_spike("2026-10-02", "premarket", "amod", first) == first
    assert store.note_spike("2026-10-02", "premarket", "AMOD", now) == first
    assert store.spike_seen_at("2026-10-02", "premarket", "AMOD") == first
    assert store.spike_seen_at("2026-10-02", "premarket", "NIVF") is None


def test_group_watch_baselines_roll_clears_once_per_day(tmp_path):
    store = Store(tmp_path)
    group = "今日重点"
    now = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    store.sync_group_watch_baselines(
        group, ["SPWR"], {"SPWR": 2.0}, session="盘中", when=now
    )
    assert store.roll_group_watch_day(group, "2026-12-05") is True
    assert store.group_watch_baseline_price(group, "SPWR") is None
    assert store.roll_group_watch_day(group, "2026-12-05") is False
    store.sync_group_watch_baselines(
        group, ["SPWR"], {"SPWR": 3.0}, session="盘中", when=now
    )
    assert store.group_watch_baseline_price(group, "SPWR", session="盘中") == 3.0
    assert store.roll_group_watch_day(group, "2026-12-06") is True
    assert store.group_watch_baseline_price(group, "SPWR") is None


def test_group_watch_baselines_first_seen_and_reset(tmp_path):
    store = Store(tmp_path)
    group = "今日重点"
    now = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)

    baselines = store.sync_group_watch_baselines(
        group, ["spwr", "mira"], {"SPWR": 2.0, "MIRA": 1.0}, session="盘中", when=now
    )
    assert baselines == {"SPWR": 2.0, "MIRA": 1.0}
    assert store.group_watch_baseline_price(group, "SPWR", session="盘中") == 2.0
    # Same membership is not returned / watched during 盘后.
    assert store.group_watch_baseline_price(group, "SPWR", session="盘后") is None
    assert (
        store.sync_group_watch_baselines(
            group, ["SPWR", "MIRA"], {"SPWR": 3.0, "MIRA": 1.2}, session="盘后", when=now
        )
        == {}
    )

    # Existing members keep the original baseline even if price moved.
    baselines = store.sync_group_watch_baselines(
        group, ["SPWR", "MIRA"], {"SPWR": 3.0, "MIRA": 1.2}, session="盘中", when=now
    )
    assert baselines == {"SPWR": 2.0, "MIRA": 1.0}

    # Remove SPWR, then re-add at a new price → baseline resets.
    store.sync_group_watch_baselines(
        group, ["MIRA"], {"MIRA": 1.2}, session="盘中", when=now
    )
    assert store.group_watch_baseline_price(group, "SPWR") is None
    baselines = store.sync_group_watch_baselines(
        group, ["SPWR", "MIRA"], {"SPWR": 2.5, "MIRA": 1.2}, session="盘中", when=now
    )
    assert baselines["SPWR"] == 2.5
    assert baselines["MIRA"] == 1.0

    # New member without a price waits for a later poll.
    baselines = store.sync_group_watch_baselines(
        group, ["SPWR", "MIRA", "NEW"], {"SPWR": 2.5, "MIRA": 1.2}, session="盘中", when=now
    )
    assert "NEW" not in baselines
    baselines = store.sync_group_watch_baselines(
        group,
        ["SPWR", "MIRA", "NEW"],
        {"SPWR": 2.5, "MIRA": 1.2, "NEW": 4.0},
        session="盘中",
        when=now,
    )
    assert baselines["NEW"] == 4.0

    # Remove + re-add during 盘后 → new session tag; only 盘后 watches it.
    store.sync_group_watch_baselines(group, [], {}, session="盘后", when=now)
    baselines = store.sync_group_watch_baselines(
        group, ["SPWR"], {"SPWR": 1.8}, session="盘后", when=now
    )
    assert baselines == {"SPWR": 1.8}
    assert store.group_watch_baseline_price(group, "SPWR", session="盘后") == 1.8
    assert store.group_watch_baseline_price(group, "SPWR", session="盘中") is None
    assert (
        store.sync_group_watch_baselines(
            group, ["SPWR"], {"SPWR": 2.5}, session="盘中", when=now
        )
        == {}
    )


def test_day_gains_keep_every_name_seen_above_the_threshold(tmp_path):
    store = Store(tmp_path)
    assert store.note_day_gains("2026-10-08", 50, ["mi", "OLB"]) == ["MI", "OLB"]
    assert store.note_day_gains("2026-10-08", 50, ["MI", "CDT"]) == ["CDT"]
    assert store.saw_day_gain("mi", 50, ["2026-10-08", "2026-10-07"])
    assert not store.saw_day_gain("MI", 50, ["2026-10-07"])
    assert not store.saw_day_gain("MI", 60, ["2026-10-08"])
    store.note_day_gains("2026-10-07", 50, ["CDT"])
    store.note_day_gains("2026-10-09", 90, ["ZYBT"])
    assert store.day_gain_symbols(50, ["2026-10-08", "2026-10-07"]) == ["CDT", "MI", "OLB"]
    assert store.day_gain_symbols(90, ["2026-10-09"]) == ["ZYBT"]


def test_closing_day_gains_drop_names_that_faded(tmp_path):
    store = Store(tmp_path)
    store.replace_day_gains("2026-10-09", 50, ["ZYBT", "veea", "HCMC"])
    store.replace_day_gains("2026-10-09", 50, ["zybt"])
    assert store.day_gain_symbols(50, ["2026-10-09"]) == ["ZYBT"]


def test_new_high_watch_tracks_first_touch_and_peak(tmp_path):
    store = Store(tmp_path)
    now = datetime.now(timezone.utc)
    first, peak = store.note_new_high_watch(
        "2026-10-30", "premarket-30-newhigh", "brai", 32.0, now
    )
    assert first == now
    assert peak == 32.0
    watched = store.new_high_watch("2026-10-30", "premarket-30-newhigh", "BRAI")
    assert watched == (now, 32.0)
    assert store.raise_new_high_peak("2026-10-30", "premarket-30-newhigh", "BRAI", 31.0) == 32.0
    assert store.raise_new_high_peak("2026-10-30", "premarket-30-newhigh", "BRAI", 40.5) == 32.0
    assert store.new_high_watch("2026-10-30", "premarket-30-newhigh", "BRAI") == (now, 40.5)
    again, again_peak = store.note_new_high_watch(
        "2026-10-30", "premarket-30-newhigh", "BRAI", 50.0, now + timedelta(minutes=1)
    )
    assert again == now
    assert again_peak == 40.5


def test_peak_gains_keep_the_intraday_high(tmp_path):
    store = Store(tmp_path)
    assert store.note_peak_gain("2026-10-09", "aaa", 82.0) == 82.0
    assert store.note_peak_gain("2026-10-09", "AAA", 90.5) == 90.5
    assert store.note_peak_gain("2026-10-09", "aaa", 88.0) == 90.5
    assert store.peak_gain("2026-10-09", "aaa") == 90.5
    assert store.peak_gains("2026-10-09") == {"AAA": 90.5}
    assert store.peak_gain("2026-10-08", "AAA") is None


def test_peak_trough_tracks_low_after_high(tmp_path):
    from datetime import datetime, timedelta, timezone

    store = Store(tmp_path)
    t0 = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
    assert store.note_peak_trough("2026-10-09", "aaa", 80.0, when=t0) == (80.0, 80.0)
    assert store.peak_at("2026-10-09", "aaa") == t0
    assert store.note_peak_trough(
        "2026-10-09", "AAA", 40.0, when=t0 + timedelta(minutes=5)
    ) == (80.0, 40.0)
    # Dip does not move peak_at.
    assert store.peak_at("2026-10-09", "aaa") == t0
    assert store.note_peak_trough("2026-10-09", "aaa", 55.0) == (80.0, 40.0)
    t1 = t0 + timedelta(minutes=20)
    assert store.note_peak_trough("2026-10-09", "aaa", 95.0, when=t1) == (95.0, 95.0)
    assert store.peak_at("2026-10-09", "aaa") == t1
    assert store.note_peak_trough("2026-10-09", "aaa", 70.0) == (95.0, 70.0)
    assert store.peak_trough("2026-10-09", "aaa") == (95.0, 70.0)
    assert store.peak_at("2026-10-09", "aaa") == t1
    # Session namespaces stay independent of regular.
    assert store.note_peak_trough(
        "2026-10-09", "aaa", 60.0, session="afterhours"
    ) == (60.0, 60.0)
    assert store.note_peak_trough(
        "2026-10-09", "aaa", 30.0, session="afterhours"
    ) == (60.0, 30.0)
    assert store.peak_trough("2026-10-09", "aaa") == (95.0, 70.0)
    assert store.peak_trough("2026-10-09", "aaa", session="afterhours") == (60.0, 30.0)


def test_afterhours_peaks_stay_separate_from_regular_peaks(tmp_path):
    store = Store(tmp_path)
    store.note_peak_gain("2026-10-09", "AAA", 90.0)
    assert store.note_afterhours_peak("2026-10-09", "aaa", 55.0) == 55.0
    assert store.note_afterhours_peak("2026-10-09", "AAA", 72.5) == 72.5
    assert store.note_afterhours_peak("2026-10-09", "aaa", 60.0) == 72.5
    assert store.afterhours_peak("2026-10-09", "aaa") == 72.5
    assert store.afterhours_peaks("2026-10-09") == {"AAA": 72.5}
    assert store.peak_gain("2026-10-09", "AAA") == 90.0
    assert store.afterhours_peak("2026-10-08", "AAA") is None


def test_trend_watch_replaces_the_close_list(tmp_path):
    store = Store(tmp_path)
    store.replace_trend_watch(
        "trend",
        "2026-10-09",
        [{"symbol": "AAA", "change": 25, "volume": 2_000_000, "company": "Aaa"}],
    )
    store.replace_trend_watch(
        "trend",
        "2026-10-09",
        [{"symbol": "BBB", "change": 22, "volume": 1_500_000, "company": "Bbb"}],
    )
    saved = store.trend_watch("trend", "2026-10-09")
    assert [item["symbol"] for item in saved] == ["BBB"]
    assert store.trend_watch("trend", "2026-10-08") == []


def test_symbol_alerts_in_session_reset_each_session(tmp_path):
    store = Store(tmp_path)
    day = date(2026, 11, 3)
    # 07:00 ET premarket, 09:00 ET still premarket, 10:00 ET regular
    pre_a = Alert(
        id="1",
        rule_id="premarket-a",
        rule_name="a",
        symbol="INLF",
        message="pre-1",
        price=0.3,
        change_pct=10.0,
        fired_at=datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc),
    )
    pre_b = Alert(
        id="2",
        rule_id="premarket-b",
        rule_name="b",
        symbol="INLF",
        message="pre-2",
        price=0.37,
        change_pct=27.6,
        fired_at=datetime(2026, 11, 3, 14, 0, tzinfo=timezone.utc),
    )
    regular = Alert(
        id="3",
        rule_id="regular-a",
        rule_name="c",
        symbol="INLF",
        message="regular-1",
        price=0.4,
        change_pct=30.0,
        fired_at=datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc),
    )
    other_symbol = Alert(
        id="4",
        rule_id="premarket-a",
        rule_name="a",
        symbol="ONEG",
        message="other",
        price=1.0,
        change_pct=6.0,
        fired_at=datetime(2026, 11, 3, 13, 0, tzinfo=timezone.utc),
    )
    for alert in (pre_b, regular, pre_a, other_symbol):
        store.append_alert(alert)
    assert [item.message for item in store.symbol_alerts_in_session("inlf", "盘前", day)] == [
        "pre-1",
        "pre-2",
    ]
    assert [item.message for item in store.symbol_alerts_in_session("inlf", "盘中", day)] == [
        "regular-1"
    ]
    assert store.symbol_alerts_in_session("inlf", "盘后", day) == []
