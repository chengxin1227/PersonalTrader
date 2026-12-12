from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from monitor.engine import (
    _important_reminders,
    _is_high_priority,
    _wants_important_watchlist,
)
from monitor.models import (
    ImportantConfig,
    ImportantWatchlistConfig,
    Rule,
    Condition,
    ConditionType,
)
from monitor.rules import load_rules
from monitor.session import due_check_reminders

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[1]


def _rules_catalog_path() -> Path:
    """Full archived catalog (review rebuild keeps live rules.yaml partial)."""
    backups = sorted((ROOT / "config").glob("rules.yaml.bak-before-comment-*"))
    if backups:
        return backups[-1]
    pause = ROOT / "config" / "rules.yaml.bak-review-pause"
    if pause.exists():
        return pause
    return ROOT / "config" / "rules.yaml"


def test_rules_yaml_loads_important_block():
    live = load_rules(ROOT / "config" / "rules.yaml")
    assert live.important.ths_group == "今日自选"
    assert live.important.high_priority_rule_ids == []
    assert [
        (item.key, item.at, item.label, item.high_priority)
        for item in live.important.reminders
    ] == [
        ("regular-buy", "12:30", "盘中买入", True),
        ("regular-sell", "15:00", "盘中卖出", True),
        ("afterhours-open-buy", "16:15", "盘后开始买入", False),
        ("afterhours-mid-buy", "17:30", "盘后中期买入", False),
        ("afterhours-open-mid-sell", "19:00", "盘后开始和中期卖出", False),
        ("afterhours-late-buy", "19:30", "盘后后期买入", False),
        ("afterhours-late-sell", "04:30", "盘后后期卖出", False),
    ]
    regular_buy = next(item for item in live.important.reminders if item.key == "regular-buy")
    assert regular_buy.include_upward_halts is True
    open_buy = next(item for item in live.important.reminders if item.key == "afterhours-open-buy")
    assert open_buy.rule_ids == ["afterhours-5d50-10", "afterhours-today50-10"]
    assert open_buy.top_n == 5
    mid_buy = next(item for item in live.important.reminders if item.key == "afterhours-mid-buy")
    assert mid_buy.rule_ids == ["afterhours-5d50-10", "afterhours-top5"]
    assert mid_buy.top_n == 5
    late_buy = next(item for item in live.important.reminders if item.key == "afterhours-late-buy")
    assert late_buy.rule_ids == ["afterhours-5d50-10", "afterhours-top5"]
    assert late_buy.top_n == 5
    assert live.important.watched_symbols.symbols == ["AEHL", "OMSW"]
    assert live.important.watched_symbols.min_change == 10
    # All singles → 今日自选 (半点榜默认不进). Lists below unused (kept empty).
    assert live.important.watchlist.always == []
    assert live.important.watchlist.event == []
    assert live.important.watchlist.afterhours_open == []
    assert live.important.watchlist.board == []
    assert live.important.watchlist.session_late == []
    assert live.important.watchlist.reminder_sync == []
    assert [rule.id for rule in live.rules] == [
        "afterhours-top5",
        "afterhours-5d50-10",
        "afterhours-5d50-10-board",
        "afterhours-today50-10",
        "afterhours-today50-10-board",
        "afterhours-today-drop40-5",
        "afterhours-50-rebound",
        "regular-halt50-fade-board",
        "regular-halt50-rebound",
        "regular-near-peak-35",
        "premarket-5d50-10",
        "premarket-5d50-10-board",
        "premarket-50-rebound",
        "overnight-50-rebound",
    ]
    assert live.group_watch.enabled is True
    assert live.group_watch.group_name == "今日重点"
    assert live.group_watch.gain_thresholds == [15.0, 25.0, 35.0]
    assert live.group_watch.drop_thresholds == [10.0, 15.0]
    assert live.group_watch.threshold_pct == 15.0
    assert live.group_watch.notify == "Important-reminder"
    live_top5 = next(rule for rule in live.rules if rule.id == "afterhours-top5")
    assert live_top5.name == "今日盘后涨幅最高前5的股票"
    assert live_top5.board_notify is False
    assert live_top5.condition.top_n == 5
    assert live_top5.condition.min_volume == 100_000
    assert live_top5.condition.min_market_cap == 1_000_000
    assert live_top5.condition.max_market_cap == 1_000_000_000
    live_5d50 = next(rule for rule in live.rules if rule.id == "afterhours-5d50-10")
    assert live_5d50.name == "盘后涨超10%过去5天涨超50%的股票"
    assert live_5d50.notify == "Important-reminder"
    assert live_5d50.once_per_session is True
    assert live_5d50.condition.value == 10
    assert live_5d50.condition.min_recent_day_change == 50
    assert live_5d50.condition.max_recent_day_change is None
    assert live_5d50.condition.recent_day_count == 5
    assert live_5d50.condition.recent_day_close is True
    assert live_5d50.condition.intraday_touch is True
    assert live_5d50.condition.min_session_elapsed_minutes == 15
    assert _is_high_priority(live.important, live_5d50)
    live_5d50_board = next(
        rule for rule in live.rules if rule.id == "afterhours-5d50-10-board"
    )
    assert live_5d50_board.name == live_5d50.name
    assert live_5d50_board.board_notify is False
    assert live_5d50_board.condition.value == 10
    assert live_5d50_board.condition.min_recent_day_change == 50
    assert live_5d50_board.condition.recent_day_count == 5
    assert live_5d50_board.condition.recent_day_close is True
    assert live_5d50_board.condition.intraday_touch is True
    assert live_5d50_board.condition.top_n == 50
    assert live_5d50_board.condition.board_interval_minutes == 5
    assert live_5d50_board.condition.min_session_elapsed_minutes == 15
    live_today50 = next(rule for rule in live.rules if rule.id == "afterhours-today50-10")
    assert live_today50.name == "盘后涨超10%今天涨超50%的股票"
    assert live_today50.notify == "Important-reminder"
    assert live_today50.once_per_session is True
    assert live_today50.condition.value == 10
    assert live_today50.condition.min_recent_day_change == 50
    assert live_today50.condition.max_recent_day_change is None
    assert live_today50.condition.recent_day_count == 1
    assert live_today50.condition.recent_day_close is True
    assert live_today50.condition.intraday_touch is True
    assert live_today50.condition.min_session_elapsed_minutes == 15
    assert _is_high_priority(live.important, live_today50)
    live_today50_board = next(
        rule for rule in live.rules if rule.id == "afterhours-today50-10-board"
    )
    assert live_today50_board.name == live_today50.name
    assert live_today50_board.board_notify is False
    assert live_today50_board.condition.value == 10
    assert live_today50_board.condition.min_recent_day_change == 50
    assert live_today50_board.condition.recent_day_count == 1
    assert live_today50_board.condition.recent_day_close is True
    assert live_today50_board.condition.intraday_touch is True
    assert live_today50_board.condition.top_n == 50
    assert live_today50_board.condition.board_interval_minutes == 5
    assert live_today50_board.condition.min_session_elapsed_minutes == 15
    live_today_drop = next(
        rule for rule in live.rules if rule.id == "afterhours-today-drop40-5"
    )
    assert live_today_drop.name == "盘后涨超10%今天跌超40%的股票"
    assert live_today_drop.notify == "Important-reminder"
    assert live_today_drop.once_per_session is True
    assert live_today_drop.condition.value == 10
    assert live_today_drop.condition.max_regular_change == -40
    assert live_today_drop.condition.min_recent_day_change is None
    assert live_today_drop.condition.intraday_touch is True
    assert live_today_drop.condition.min_session_elapsed_minutes is None
    assert live_today_drop.condition.min_volume == 10_000
    assert live_today_drop.condition.min_market_cap == 1_000_000
    assert live_today_drop.condition.max_market_cap == 1_000_000_000
    assert _is_high_priority(live.important, live_today_drop)
    live_ah_rebound = next(rule for rule in live.rules if rule.id == "afterhours-50-rebound")
    assert live_ah_rebound.name == "盘后涨超50%的股票"
    assert live_ah_rebound.notify == "Important-reminder"
    assert live_ah_rebound.once_per_session is True
    assert live_ah_rebound.condition.value == 50
    assert live_ah_rebound.condition.min_rebound_from_trough is None
    assert live_ah_rebound.condition.min_volume is None
    assert live_ah_rebound.condition.min_turnover == 10_000
    assert live_ah_rebound.condition.peak_hold_minutes == 10
    assert live_ah_rebound.condition.peak_hold_min_change == 20
    assert live_ah_rebound.condition.late_session == "afterhours"
    assert live_ah_rebound.condition.late_session_hours == 2.5
    assert _is_high_priority(live.important, live_ah_rebound)
    live_fade = next(rule for rule in live.rules if rule.id == "regular-halt50-fade-board")
    assert live_fade.name == "盘中熔断或50%的股票"
    assert live_fade.board_notify is False
    assert live_fade.condition.min_fade_from_high == 0
    assert live_fade.condition.min_turnover == 5_000_000
    live_rebound = next(rule for rule in live.rules if rule.id == "regular-halt50-rebound")
    assert live_rebound.name == "盘中熔断或50%的股票"
    assert live_rebound.notify == "Important-reminder"
    assert _is_high_priority(live.important, live_rebound)
    assert live_rebound.condition.min_rebound_from_trough is None
    assert live_rebound.condition.peak_hold_minutes is None
    assert live_rebound.condition.peak_hold_min_change is None
    assert live_rebound.condition.late_session_hours == 3.75
    assert live_rebound.once_per_session is True
    assert live_rebound.condition.min_turnover == 5_000_000
    live_near = next(rule for rule in live.rules if rule.id == "regular-near-peak-35")
    assert live_near.name == "盘中涨幅30%-50%的股票"
    assert live_near.condition.value == 30
    assert live_near.condition.max_change == 50
    assert live_near.condition.max_peak_change == 50
    assert live_near.condition.max_fade_from_high is None
    assert live_near.condition.min_turnover == 5_000_000
    assert live_near.condition.late_session_hours == 3.75
    assert live_near.condition.late_session_end_hours == 2
    assert live_near.once_per_session is True
    live_pm_5d50 = next(rule for rule in live.rules if rule.id == "premarket-5d50-10")
    assert live_pm_5d50.name == "盘前涨超10%过去5天涨超50%的股票"
    assert live_pm_5d50.notify == "Important-reminder"
    assert live_pm_5d50.once_per_session is True
    assert live_pm_5d50.condition.type is ConditionType.PREMARKET_GAIN
    assert live_pm_5d50.condition.value == 10
    assert live_pm_5d50.condition.min_recent_day_change == 50
    assert live_pm_5d50.condition.recent_day_count == 5
    assert live_pm_5d50.condition.recent_day_close is True
    assert live_pm_5d50.condition.intraday_touch is True
    assert live_pm_5d50.condition.min_session_elapsed_minutes == 15
    assert live_pm_5d50.condition.min_volume == 10_000
    assert _is_high_priority(live.important, live_pm_5d50)
    live_pm_5d50_board = next(
        rule for rule in live.rules if rule.id == "premarket-5d50-10-board"
    )
    assert live_pm_5d50_board.name == live_pm_5d50.name
    assert live_pm_5d50_board.board_notify is False
    assert live_pm_5d50_board.condition.type is ConditionType.PREMARKET_GAIN
    assert live_pm_5d50_board.condition.value == 10
    assert live_pm_5d50_board.condition.min_recent_day_change == 50
    assert live_pm_5d50_board.condition.recent_day_count == 5
    assert live_pm_5d50_board.condition.recent_day_close is True
    assert live_pm_5d50_board.condition.intraday_touch is True
    assert live_pm_5d50_board.condition.top_n == 50
    assert live_pm_5d50_board.condition.board_interval_minutes == 5
    assert live_pm_5d50_board.condition.min_session_elapsed_minutes == 15
    live_pm_rebound = next(rule for rule in live.rules if rule.id == "premarket-50-rebound")
    assert live_pm_rebound.name == "盘前涨超50%的股票"
    assert live_pm_rebound.notify == "Premarket-50-rebound"
    assert live_pm_rebound.once_per_session is True
    assert live_pm_rebound.condition.value == 50
    assert live_pm_rebound.condition.min_rebound_from_trough is None
    assert live_pm_rebound.condition.min_volume is None
    assert live_pm_rebound.condition.min_turnover == 10_000
    assert live_pm_rebound.condition.peak_hold_minutes == 10
    assert live_pm_rebound.condition.peak_hold_min_change == 20
    assert live_pm_rebound.condition.late_session == "premarket"
    assert live_pm_rebound.condition.late_session_hours == 3.25
    assert not _is_high_priority(live.important, live_pm_rebound)
    live_on_rebound = next(rule for rule in live.rules if rule.id == "overnight-50-rebound")
    assert live_on_rebound.name == "夜盘涨超50%的股票"
    assert live_on_rebound.notify == "Overnight-50-rebound"
    assert live_on_rebound.group == "夜盘"
    assert live_on_rebound.once_per_session is True
    assert live_on_rebound.condition.type is ConditionType.OVERNIGHT_GAIN
    assert live_on_rebound.condition.value == 50
    assert live_on_rebound.condition.min_rebound_from_trough is None
    assert live_on_rebound.condition.min_volume is None
    assert live_on_rebound.condition.min_turnover == 10_000
    assert live_on_rebound.condition.peak_hold_minutes == 10
    assert live_on_rebound.condition.peak_hold_min_change == 20
    assert live_on_rebound.condition.late_session == "overnight"
    assert live_on_rebound.condition.late_session_hours == 4.5
    assert not _is_high_priority(live.important, live_on_rebound)

    config = load_rules(_rules_catalog_path())
    assert sum(1 for rule in config.rules if rule.enabled) == 21
    assert not next(
        rule for rule in config.rules if rule.id == "premarket-halt-or-5d-boost"
    ).enabled

    assert [rule.id for rule in config.rules] == [
        "afterhours-top5",
        "afterhours-halt-or-5d-boost",
        "afterhours-halt50-or-5d50-board",
        "afterhours-5d100-board",
        "afterhours-5d100-5",
        "afterhours-5d50to100-10",
        "afterhours-sudden-10",
        "afterhours-50-rebound",
        "regular-top5",
        "regular-halt50-fade-board",
        "regular-halt50-rebound",
        "regular-5d100-board",
        "regular-5d100-5",
        "regular-5d50to100-10",
        "regular-near-peak-35",
        "premarket-top5",
        "premarket-halt-or-5d-boost",
        "premarket-5d100-board",
        "premarket-5d100-5",
        "premarket-5d50to100-10",
        "premarket-sudden-10",
        "premarket-50-rebound",
    ]
    shared_5d100_5 = "过去5日超100%且涨幅超5%的股票"
    for rule_id, cond_type in (
        ("afterhours-5d100-5", ConditionType.AFTERHOURS_GAIN),
        ("regular-5d100-5", ConditionType.REGULAR_GAIN),
        ("premarket-5d100-5", ConditionType.PREMARKET_GAIN),
    ):
        alert = next(rule for rule in config.rules if rule.id == rule_id)
        assert alert.name == shared_5d100_5
        assert alert.notify == "Important-reminder"
        assert alert.once_per_session is True
        assert alert.condition.type is cond_type
        assert alert.condition.value == 5
        assert alert.condition.min_recent_day_change == 100
        assert alert.condition.max_recent_day_change is None
        assert alert.condition.recent_day_count == 5
        assert alert.condition.intraday_touch is True
        assert alert.condition.top_n is None
        assert _is_high_priority(config.important, alert)
    shared_5d50to100_10 = "过去5日涨50%到100%且涨幅超10%的股票"
    for rule_id, cond_type in (
        ("afterhours-5d50to100-10", ConditionType.AFTERHOURS_GAIN),
        ("regular-5d50to100-10", ConditionType.REGULAR_GAIN),
        ("premarket-5d50to100-10", ConditionType.PREMARKET_GAIN),
    ):
        alert = next(rule for rule in config.rules if rule.id == rule_id)
        assert alert.name == shared_5d50to100_10
        assert alert.notify == "Past-5d-50"
        assert alert.once_per_session is True
        assert alert.condition.type is cond_type
        assert alert.condition.value == 10
        assert alert.condition.min_recent_day_change == 50
        assert alert.condition.max_recent_day_change == 100
        assert alert.condition.recent_day_count == 5
        assert alert.condition.top_n is None
        assert not _is_high_priority(config.important, alert)
    for rule_id in (
        "afterhours-5d100-board",
        "regular-5d100-board",
        "premarket-5d100-board",
    ):
        board = next(rule for rule in config.rules if rule.id == rule_id)
        assert board.name == "过去5日超100%的股票"
        assert board.board_notify is False
        assert board.condition.min_recent_day_change == 100
        assert board.condition.recent_day_count == 5
        assert board.condition.top_n == 50
        assert board.condition.board_interval_minutes == 5
    for rule_id, name in (
        ("regular-top5", "今日盘中涨幅最高前5的股票"),
        ("premarket-top5", "今日盘前涨幅最高前5的股票"),
    ):
        board = next(rule for rule in config.rules if rule.id == rule_id)
        assert board.name == name
        assert board.board_notify is False
        assert board.condition.top_n == 5
        assert board.condition.min_volume == 100_000
        assert board.condition.min_market_cap == 1_000_000
        assert board.condition.max_market_cap == 1_000_000_000
    fade = next(rule for rule in config.rules if rule.id == "regular-halt50-fade-board")
    assert fade.board_notify is False
    assert fade.condition.min_fade_from_high == 0
    assert fade.condition.min_volume is None
    assert fade.condition.min_turnover == 5_000_000
    rebound = next(rule for rule in config.rules if rule.id == "regular-halt50-rebound")
    assert rebound.name == "盘中熔断或50%回升的股票"
    assert rebound.condition.min_rebound_from_trough == 10
    assert rebound.condition.late_session_hours == 3.75
    assert rebound.once_per_session is True
    assert rebound.condition.min_volume is None
    assert rebound.condition.min_turnover == 5_000_000
    # Catalog bak may still use trough rebound; live yaml is asserted above.
    ah_rebound = next(rule for rule in config.rules if rule.id == "afterhours-50-rebound")
    assert ah_rebound.name == "盘后涨超50%回升的股票"
    assert ah_rebound.condition.value == 50
    assert ah_rebound.condition.late_session == "afterhours"
    assert ah_rebound.condition.late_session_hours == 2.5
    assert ah_rebound.once_per_session is True
    pm_rebound = next(rule for rule in config.rules if rule.id == "premarket-50-rebound")
    assert pm_rebound.name == "盘前涨超50%回升的股票"
    assert pm_rebound.condition.value == 50
    assert pm_rebound.condition.late_session == "premarket"
    assert pm_rebound.condition.late_session_hours == 3.25
    assert pm_rebound.once_per_session is True
    near = next(rule for rule in config.rules if rule.id == "regular-near-peak-35")
    # Catalog bak may still use the longer historical name.
    assert near.condition.value == 35
    assert near.condition.max_fade_from_high == 10
    assert near.condition.min_volume is None
    assert near.condition.min_turnover == 5_000_000
    assert near.condition.late_session_hours == 3.75
    assert near.once_per_session is True
    top5 = next(rule for rule in config.rules if rule.id == "afterhours-top5")
    assert top5.name == "今日盘后涨幅最高前5的股票"
    assert top5.condition.top_n == 5
    assert top5.condition.min_volume == 100_000
    assert top5.condition.min_market_cap == 1_000_000
    assert top5.condition.max_market_cap == 1_000_000_000
    boost = next(rule for rule in config.rules if rule.id == "afterhours-halt-or-5d-boost")
    board = next(
        rule for rule in config.rules if rule.id == "afterhours-halt50-or-5d50-board"
    )
    assert boost.once_per_session is True
    assert boost.condition.top_n is None
    assert board.condition.top_n == 5
    assert board.condition.value == boost.condition.value
    assert board.condition.min_regular_touch == boost.condition.min_regular_touch
    assert board.condition.require_circuit_breaker is True
    assert [
        (t.min_recent_day_change, t.value) for t in board.condition.day_gain_tiers
    ] == [(t.min_recent_day_change, t.value) for t in boost.condition.day_gain_tiers]
    pm_boost = next(
        rule for rule in config.rules if rule.id == "premarket-halt-or-5d-boost"
    )
    assert pm_boost.name == "熔断或5日盘前的股票"
    assert pm_boost.once_per_session is True
    assert pm_boost.condition.type is ConditionType.PREMARKET_GAIN
    assert pm_boost.condition.value == boost.condition.value
    assert pm_boost.condition.min_regular_touch == boost.condition.min_regular_touch
    assert pm_boost.condition.require_circuit_breaker is True
    assert [
        (t.min_recent_day_change, t.value) for t in pm_boost.condition.day_gain_tiers
    ] == [(t.min_recent_day_change, t.value) for t in boost.condition.day_gain_tiers]


def test_important_reminders_merge_into_due_window():
    from monitor.models import ImportantConfig, ImportantReminderConfig

    important = ImportantConfig(
        reminders=[
            ImportantReminderConfig(
                key="regular-buy", at="12:30", label="盘中买入", high_priority=True
            ),
            ImportantReminderConfig(
                key="regular-sell", at="15:00", label="盘中卖出", high_priority=True
            ),
            ImportantReminderConfig(
                key="afterhours-open-buy",
                at="16:15",
                label="盘后开始买入",
                high_priority=False,
            ),
            ImportantReminderConfig(
                key="afterhours-mid-buy",
                at="17:45",
                label="盘后中期买入",
                high_priority=False,
            ),
            ImportantReminderConfig(
                key="afterhours-open-mid-sell",
                at="19:00",
                label="盘后开始和中期卖出",
                high_priority=False,
            ),
            ImportantReminderConfig(
                key="afterhours-late-buy",
                at="19:30",
                label="盘后后期买入",
                high_priority=False,
            ),
            ImportantReminderConfig(
                key="afterhours-late-sell",
                at="04:30",
                label="盘后后期卖出",
                high_priority=False,
            ),
        ]
    )
    extra = _important_reminders(important)
    due_mid = due_check_reminders(datetime(2026, 10, 15, 12, 30, tzinfo=ET), extra=extra)
    assert [item.key for item in due_mid] == ["regular-buy"]
    assert due_mid[0].label == "盘中买入"
    assert due_mid[0].high_priority is True
    due_sell = due_check_reminders(datetime(2026, 10, 15, 15, 0, tzinfo=ET), extra=extra)
    assert [item.key for item in due_sell] == ["regular-sell"]
    assert due_sell[0].high_priority is True
    due_open = due_check_reminders(datetime(2026, 10, 15, 16, 15, tzinfo=ET), extra=extra)
    assert [item.key for item in due_open] == ["afterhours-open-buy"]
    assert due_open[0].high_priority is False
    due_mid_ah = due_check_reminders(datetime(2026, 10, 15, 17, 45, tzinfo=ET), extra=extra)
    assert [item.key for item in due_mid_ah] == ["afterhours-mid-buy"]
    due_mid_sell = due_check_reminders(
        datetime(2026, 10, 15, 19, 0, tzinfo=ET), extra=extra
    )
    assert [item.key for item in due_mid_sell] == ["afterhours-open-mid-sell"]
    due_late_buy = due_check_reminders(
        datetime(2026, 10, 15, 19, 30, tzinfo=ET), extra=extra
    )
    assert [item.key for item in due_late_buy] == ["afterhours-late-buy"]
    due_late_sell = due_check_reminders(
        datetime(2026, 10, 15, 4, 30, tzinfo=ET), extra=extra
    )
    assert [item.key for item in due_late_sell] == ["afterhours-late-sell"]
    assert due_late_sell[0].high_priority is False
    assert due_check_reminders(datetime(2026, 10, 15, 15, 45, tzinfo=ET), extra=extra) == []
    assert due_check_reminders(datetime(2026, 10, 15, 18, 0, tzinfo=ET), extra=extra) == []


def _sudden(session: str, rule_id: str) -> Rule:
    group = {"premarket": "盘前", "regular": "盘中", "afterhours": "盘后"}[session]
    return Rule(
        id=rule_id,
        name="s",
        description="d",
        group=group,
        symbol="*",
        condition=Condition(
            type=ConditionType.SUDDEN_GAIN, value=10, late_session=session
        ),
    )


def test_wants_important_watchlist_gates():
    config = ImportantConfig(
        high_priority_rule_ids=["afterhours-sudden-10"],
        watchlist=ImportantWatchlistConfig(
            board=["afterhours-top5"],
        ),
    )
    sudden_ah = _sudden("afterhours", "afterhours-sudden-10")
    five = Rule(
        id="afterhours-halt-or-5d-boost",
        name="f",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=0),
    )
    top5 = Rule(
        id="afterhours-top5",
        name="t",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=0, top_n=5),
    )
    other_board = Rule(
        id="afterhours-other-board",
        name="o",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=0, top_n=5),
    )
    # All singles → 今日自选; boards only if listed.
    assert _wants_important_watchlist(config, sudden_ah, board=False)
    assert _wants_important_watchlist(config, five, board=False)
    assert not _wants_important_watchlist(config, top5, board=False)
    assert _wants_important_watchlist(config, top5, board=True)
    assert not _wants_important_watchlist(config, other_board, board=True)
    assert _is_high_priority(config, sudden_ah)


def test_important_reminder_notify_is_high_priority():
    config = ImportantConfig(high_priority_rule_ids=[])
    alert = Rule(
        id="regular-5d100-5",
        name="过去5日超100%且涨幅超5%的股票",
        group="盘中",
        symbol="*",
        notify="Important-reminder",
        condition=Condition(type=ConditionType.REGULAR_GAIN, value=5),
    )
    fifty = Rule(
        id="regular-5d50to100-10",
        name="过去5日涨50%到100%且涨幅超10%的股票",
        group="盘中",
        symbol="*",
        notify="Past-5d-50",
        condition=Condition(type=ConditionType.REGULAR_GAIN, value=10),
    )
    normal = Rule(
        id="regular-near-peak-35",
        name="盘中涨超35%的股票",
        group="盘中",
        symbol="*",
        notify="Near-peak",
        condition=Condition(type=ConditionType.REGULAR_GAIN, value=35),
    )
    assert _is_high_priority(config, alert)
    assert not _is_high_priority(config, fifty)
    assert not _is_high_priority(config, normal)


def test_live_rules_top5_skips_important_and_session_groups():
    config = load_rules(ROOT / "config" / "rules.yaml").important
    top5 = Rule(
        id="afterhours-top5",
        name="今日盘后涨幅最高前5的股票",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=0, top_n=5),
    )
    assert not _wants_important_watchlist(config, top5, board=True)
    assert not _wants_important_watchlist(config, top5, board=False)


def test_open_buy_reminder_lists_each_rule_top_n():
    import asyncio
    from unittest.mock import AsyncMock

    from monitor.engine import MonitorEngine
    from monitor.models import Quote

    engine = MonitorEngine.__new__(MonitorEngine)
    today = Rule(
        id="afterhours-today50-10",
        name="盘后涨超10%今天涨超50%的股票",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=10),
    )
    past = Rule(
        id="afterhours-5d50-10",
        name="盘后涨超10%过去5天涨超50%的股票",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=10),
    )

    async def fake_match(rule: Rule) -> list[Quote]:
        if rule.id == "afterhours-today50-10":
            return [
                Quote(symbol="LOW", price=1.0, change_pct=11.0),
                Quote(symbol="HIGH", price=2.0, change_pct=28.0),
                Quote(symbol="MID", price=1.5, change_pct=16.0),
            ]
        return [Quote(symbol="PAST", price=3.0, change_pct=12.0)]

    engine._match_saved_day = AsyncMock(side_effect=fake_match)  # type: ignore[method-assign]
    lines = asyncio.run(engine._reminder_top_lines([past, today], 5))
    assert lines[0] == "盘后涨超10%过去5天涨超50%的股票前5"
    assert lines[1] == "PAST\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+12.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$3.00"
    from monitor.engine import REMINDER_DIVIDER

    assert lines[2:5] == ["", REMINDER_DIVIDER, ""]
    assert lines[5] == "盘后涨超10%今天涨超50%的股票前5"
    assert lines[6:9] == [
        "HIGH\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+28.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$2.00",
        "MID\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+16.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$1.50",
        "LOW\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+11.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$1.00",
    ]


def test_reminder_rows_show_session_change_not_regular_close():
    from monitor.engine import _reminder_stock_fields
    from monitor.models import Quote

    quote = Quote(
        symbol="HIGH",
        price=2.4,
        change_pct=18.0,
        regular_price=2.0,
        regular_change_pct=5.0,
    )
    assert _reminder_stock_fields("HIGH", quote) == ("HIGH", "+18.0%", "$2.40")


def test_buy_reminders_put_a_blank_line_before_the_stock_lists():
    from monitor.engine import _reminder_body

    text = _reminder_body(
        "盘后开始买入",
        ["盘后涨超10%今天涨超50%的股票前5", "HIGH\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+28.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$2.00"],
    )
    assert text.startswith("盘后涨超10%今天涨超50%的股票前5\n")
    assert "请检查" not in text
    assert _reminder_body("盘中卖出", None) == "盘中卖出"


def test_reminder_rows_align_ticker_change_and_price_columns():
    from monitor.engine import _align_reminder_rows

    lines = _align_reminder_rows(
        [
            ("GVH", "+51.5%", "$1.06"),
            ("AIIO", "+137.1%", "$10.63"),
            ("XHG", "-11.4%", "$2.96"),
        ]
    )
    assert lines == [
        "GVH\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+51.5%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$1.06",
        "AIIO\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+137.1%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$10.63",
        "XHG\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0-11.4%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$2.96",
    ]


def test_afterhours_reminder_body_starts_with_the_stock_lists():
    from monitor.engine import _reminder_pushover_html

    text = (
        "盘后涨超10%过去5天涨超50%的股票前5\n"
        "POLA\u00a0\u00a0\u00a0\u00a0+11.7%\u00a0\u00a0\u00a0\u00a0$0.28\n\n"
        "今日盘后涨幅最高前5的股票前5\n"
        "KAPA\u00a0\u00a0\u00a0\u00a0+143.0%\u00a0\u00a0\u00a0\u00a0$0.78"
    )
    html_body = _reminder_pushover_html(text)
    assert html_body.startswith("<b>盘后涨超10%过去5天涨超50%的股票前5</b>\n")
    assert '<a href="amihexin://">POLA</a>' in html_body
    assert "<b>今日盘后涨幅最高前5的股票前5</b>" in html_body
    assert '<a href="amihexin://">KAPA</a>' in html_body
    assert "<font" not in html_body
    assert "请检查" not in html_body


def test_regular_buy_reminder_links_tickers_like_other_alerts():
    from monitor.engine import _reminder_pushover_html, _reminder_slack_links

    text = "HIGH\u00a0\u00a0\u00a0\u00a0+48.0%\u00a0\u00a0\u00a0\u00a0$3.40"
    html_body = _reminder_pushover_html(text)
    assert html_body == '<a href="amihexin://">HIGH</a>\u00a0\u00a0\u00a0\u00a0+48.0%\u00a0\u00a0\u00a0\u00a0$3.40'
    assert "<tt>" not in html_body
    assert "<font" not in html_body
    slack_body = _reminder_slack_links(text)
    assert "<https://www.moomoo.com/stock/HIGH-US|HIGH>" in slack_body


def test_regular_buy_reminder_lists_all_upward_halts(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    from monitor.engine import MonitorEngine
    from monitor.models import Quote
    from monitor.store import Store

    store = Store(tmp_path)
    store.note_spike("2026-12-11", "upward_halt", "LOW", datetime(2026, 12, 11, 10, 0, tzinfo=ET))
    store.note_spike("2026-12-11", "upward_halt", "HIGH", datetime(2026, 12, 11, 10, 5, tzinfo=ET))
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.moomoo = object()
    engine._trend_moomoo = None
    engine._moomoo_snapshots = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "LOW": Quote(symbol="LOW", price=1.2, change_pct=22.0, volume=6_000_000),
            "HIGH": Quote(symbol="HIGH", price=3.4, change_pct=48.0, volume=2_000_000),
            "SKIP": Quote(symbol="SKIP", price=2.0, change_pct=80.0, volume=100),
        }
    )
    engine._entity_changes = AsyncMock(  # type: ignore[method-assign]
        return_value={"LOW": 4.0, "HIGH": 6.0, "SKIP": 9.0}
    )
    engine._halt_or_day_pool_symbols = lambda _rule: ["HIGH", "LOW", "SKIP"]  # type: ignore[method-assign]
    store.note_spike("2026-12-11", "upward_halt", "SKIP", datetime(2026, 12, 11, 10, 10, tzinfo=ET))
    from monitor.models import RulesConfig

    config = RulesConfig(
        rules=[
            Rule(
                id="regular-halt50-rebound",
                name="盘中熔断或50%的股票",
                description="d",
                group="盘中",
                symbol="*",
                condition=Condition(
                    type=ConditionType.REGULAR_GAIN,
                    value=0,
                    min_turnover=5_000_000,
                    include_circuit_breaker=True,
                    min_regular_touch=50,
                ),
            )
        ]
    )
    from unittest.mock import patch

    with patch("monitor.engine.now_et") as now:
        now.return_value = datetime(2026, 12, 11, 12, 30, tzinfo=ET)
        lines = asyncio.run(engine._reminder_halt_lines(config))
    assert lines == [
        "HIGH\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+48.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$3.40",
        "LOW\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+22.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$1.20",
    ]


def test_mid_buy_reminder_uses_afterhours_top_board():
    import asyncio
    from unittest.mock import AsyncMock

    from monitor.engine import MonitorEngine
    from monitor.models import Quote

    engine = MonitorEngine.__new__(MonitorEngine)
    past = Rule(
        id="afterhours-5d50-10",
        name="盘后涨超10%过去5天涨超50%的股票",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=10),
    )
    top5 = Rule(
        id="afterhours-top5",
        name="今日盘后涨幅最高前5的股票",
        description="d",
        group="盘后",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=0,
            top_n=5,
            min_volume=100_000,
        ),
    )
    engine._match_saved_day = AsyncMock(  # type: ignore[method-assign]
        return_value=[Quote(symbol="PAST", price=3.0, change_pct=12.0)]
    )
    engine._top_afterhours_by_peak = AsyncMock(  # type: ignore[method-assign]
        return_value=[
            Quote(symbol="AAA", price=4.0, change_pct=40.0),
            Quote(symbol="BBB", price=2.0, change_pct=22.0),
        ]
    )
    lines = asyncio.run(engine._reminder_top_lines([past, top5], 5))
    engine._top_afterhours_by_peak.assert_awaited_once()
    from monitor.engine import REMINDER_DIVIDER

    assert lines == [
        "盘后涨超10%过去5天涨超50%的股票前5",
        "PAST\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+12.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$3.00",
        "",
        REMINDER_DIVIDER,
        "",
        "今日盘后涨幅最高前5的股票前5",
        "AAA\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+40.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$4.00",
        "BBB\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0+22.0%\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0$2.00",
    ]
