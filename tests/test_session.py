from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from monitor.models import MarketClock, Quote
from monitor.session import (
    et_session_name,
    is_afterhours,
    is_overnight,
    is_premarket,
    is_regular_session,
    is_trading_day,
    afterhours_board_slot,
    session_board_slot,
    afterhours_late_window,
    session_late_window,
    check_reminder_text,
    due_check_reminders,
    afterhours_just_opened,
    afterhours_stable_due,
    afterhours_stable_missed,
    format_nz_clock,
    last_hour_phase,
    overnight_session_day,
    recent_trading_days,
    regular_close_approach,
    premarket_mark,
    seconds_until_extended_open,
    seconds_until_session_end,
    trade_is_premarket,
)

ET = ZoneInfo("America/New_York")
NZ = ZoneInfo("Pacific/Auckland")


def test_format_nz_clock_converts_from_et():
    # 16:30 ET in daylight saving ≈ 09:30 NZ next calendar day.
    slot = datetime(2026, 10, 15, 16, 30, tzinfo=ET)
    assert format_nz_clock(slot) == slot.astimezone(NZ).strftime("%H:%M")


def test_premarket_window():
    assert is_premarket(datetime(2026, 9, 23, 4, 0, tzinfo=ET))
    assert is_premarket(datetime(2026, 9, 23, 6, 50, tzinfo=ET))
    assert not is_premarket(datetime(2026, 9, 23, 9, 30, tzinfo=ET))
    assert not is_premarket(datetime(2026, 9, 23, 15, 0, tzinfo=ET))
    assert not is_premarket(datetime(2026, 9, 26, 6, 0, tzinfo=ET))  # Saturday
    # Thanksgiving 2026 is a Thursday — not a session day.
    assert not is_premarket(datetime(2026, 11, 26, 6, 0, tzinfo=ET))


def test_regular_session_window():
    assert is_regular_session(datetime(2026, 9, 23, 9, 30, tzinfo=ET))
    assert is_regular_session(datetime(2026, 9, 23, 15, 59, tzinfo=ET))
    assert not is_regular_session(datetime(2026, 9, 23, 9, 29, tzinfo=ET))
    assert not is_regular_session(datetime(2026, 9, 23, 16, 0, tzinfo=ET))
    assert not is_regular_session(datetime(2026, 9, 26, 12, 0, tzinfo=ET))
    assert not is_regular_session(datetime(2026, 11, 26, 12, 0, tzinfo=ET))  # Thanksgiving


def test_afterhours_stable_window_is_the_first_five_minutes():
    assert regular_close_approach(datetime(2026, 10, 8, 15, 50, tzinfo=ET))
    assert not regular_close_approach(datetime(2026, 10, 8, 15, 49, tzinfo=ET))
    assert afterhours_just_opened(datetime(2026, 10, 8, 16, 0, 44, tzinfo=ET))
    assert not afterhours_just_opened(datetime(2026, 10, 8, 16, 0, 45, tzinfo=ET))
    assert not afterhours_stable_due(datetime(2026, 10, 8, 16, 4, 59, tzinfo=ET), 5)
    assert afterhours_stable_due(datetime(2026, 10, 8, 16, 5, 0, tzinfo=ET), 5)
    assert afterhours_stable_due(datetime(2026, 10, 8, 16, 5, 19, tzinfo=ET), 5)
    assert not afterhours_stable_due(datetime(2026, 10, 8, 16, 5, 20, tzinfo=ET), 5)
    assert not afterhours_stable_due(datetime(2026, 10, 10, 16, 5, tzinfo=ET), 5)
    assert not afterhours_stable_missed(datetime(2026, 10, 8, 16, 5, 19, tzinfo=ET), 5)
    assert afterhours_stable_missed(datetime(2026, 10, 8, 16, 5, 20, tzinfo=ET), 5)


def test_check_reminders_fire_once_inside_a_three_minute_window():
    from monitor.session import CheckReminder, afterhours_open_window
    from datetime import time

    # No built-in schedule — only yaml/extra reminders.
    assert due_check_reminders(datetime(2026, 10, 15, 15, 45, tzinfo=ET)) == []
    assert due_check_reminders(datetime(2026, 10, 15, 9, 15, tzinfo=ET)) == []
    assert due_check_reminders(datetime(2026, 10, 15, 16, 5, tzinfo=ET)) == []
    assert due_check_reminders(datetime(2026, 10, 15, 18, 30, tzinfo=ET)) == []

    extra = [
        CheckReminder(
            "afterhours-halt-or-5d-check",
            time(16, 15),
            ("afterhours-halt-or-5d-boost",),
            "熔断或5日盘后",
        ),
        CheckReminder(
            "afterhours-2h",
            time(18, 0),
            ("afterhours-top5",),
            "盘后2小时",
        ),
        CheckReminder(
            "afterhours-3h45",
            time(19, 45),
            ("afterhours-top5",),
            "盘后3小时45分",
        ),
    ]
    assert due_check_reminders(datetime(2026, 10, 15, 16, 14, tzinfo=ET), extra=extra) == []
    first = due_check_reminders(datetime(2026, 10, 15, 16, 15, tzinfo=ET), extra=extra)
    assert [item.key for item in first] == ["afterhours-halt-or-5d-check"]
    assert first[0].rule_ids == ("afterhours-halt-or-5d-boost",)
    assert due_check_reminders(datetime(2026, 10, 15, 16, 17, 59, tzinfo=ET), extra=extra)
    assert due_check_reminders(datetime(2026, 10, 15, 16, 18, tzinfo=ET), extra=extra) == []
    mid = due_check_reminders(datetime(2026, 10, 15, 18, 0, tzinfo=ET), extra=extra)
    assert [item.key for item in mid] == ["afterhours-2h"]
    assert mid[0].rule_ids == ("afterhours-top5",)
    assert [
        item.key for item in due_check_reminders(datetime(2026, 10, 15, 19, 45, tzinfo=ET), extra=extra)
    ] == ["afterhours-3h45"]
    assert due_check_reminders(datetime(2026, 10, 17, 16, 15, tzinfo=ET), extra=extra) == []  # Saturday

    assert afterhours_open_window(datetime(2026, 10, 15, 16, 0, tzinfo=ET), minutes=15)
    assert afterhours_open_window(datetime(2026, 10, 15, 16, 14, 59, tzinfo=ET), minutes=15)
    assert not afterhours_open_window(datetime(2026, 10, 15, 16, 15, tzinfo=ET), minutes=15)
    assert not afterhours_open_window(datetime(2026, 10, 15, 15, 59, tzinfo=ET), minutes=15)


def test_session_open_window_covers_premarket_regular_afterhours():
    from monitor.session import session_open_window

    # Premarket 04:00–04:15
    assert session_open_window(datetime(2026, 10, 15, 4, 0, tzinfo=ET), minutes=15)
    assert session_open_window(datetime(2026, 10, 15, 4, 14, 59, tzinfo=ET), minutes=15)
    assert not session_open_window(datetime(2026, 10, 15, 4, 15, tzinfo=ET), minutes=15)
    # Regular 09:30–09:45
    assert session_open_window(datetime(2026, 10, 15, 9, 30, tzinfo=ET), minutes=15)
    assert session_open_window(datetime(2026, 10, 15, 9, 44, 59, tzinfo=ET), minutes=15)
    assert not session_open_window(datetime(2026, 10, 15, 9, 45, tzinfo=ET), minutes=15)
    # After-hours 16:00–16:15
    assert session_open_window(datetime(2026, 10, 15, 16, 0, tzinfo=ET), minutes=15)
    assert not session_open_window(datetime(2026, 10, 15, 16, 15, tzinfo=ET), minutes=15)
    # Outside sessions / weekend
    assert not session_open_window(datetime(2026, 10, 15, 12, 0, tzinfo=ET), minutes=15)
    assert not session_open_window(datetime(2026, 10, 17, 9, 30, tzinfo=ET), minutes=15)


def test_rule_session_open_respects_min_session_elapsed_minutes():
    from unittest.mock import patch

    from monitor.engine import MonitorEngine
    from monitor.models import Condition, ConditionType, Rule

    engine = MonitorEngine.__new__(MonitorEngine)
    engine.market = object()
    rule = Rule(
        id="afterhours-5d100-5",
        name="盘后涨超5%过去5天涨超100%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            min_recent_day_change=100,
            recent_day_count=5,
            min_session_elapsed_minutes=15,
        ),
    )
    with (
        patch("monitor.engine.is_trading_day", return_value=True),
        patch("monitor.engine.is_afterhours", return_value=True),
        patch("monitor.engine.now_et") as now,
    ):
        now.return_value = datetime(2026, 12, 4, 16, 0, tzinfo=ET)
        assert engine._rule_session_open(rule) is False
        now.return_value = datetime(2026, 12, 4, 16, 14, 59, tzinfo=ET)
        assert engine._rule_session_open(rule) is False
        now.return_value = datetime(2026, 12, 4, 16, 15, tzinfo=ET)
        assert engine._rule_session_open(rule) is True


def test_check_reminder_text_plain_label_when_no_rules():
    assert check_reminder_text("准备买入", []) == "准备买入"


def test_check_reminder_text_names_the_lists_to_review():
    assert (
        check_reminder_text(
            "盘后2.5小时",
            ["盘后涨幅最高前5的股票", "盘后涨超50%的股票", "盘中熔断或涨超50%的股票"],
        )
        == "盘后2.5小时，请检查盘后涨幅最高前5的股票和盘后涨超50%的股票和盘中熔断或涨超50%的股票"
    )


def test_recent_trading_days_skip_weekends_and_can_leave_out_today():
    assert recent_trading_days(date(2026, 10, 9), 5, include_end=False) == [
        "2026-10-08",
        "2026-10-07",
        "2026-10-06",
        "2026-10-05",
        "2026-10-02",
    ]
    assert recent_trading_days(date(2026, 10, 9), 5, include_end=True) == [
        "2026-10-09",
        "2026-10-08",
        "2026-10-07",
        "2026-10-06",
        "2026-10-05",
    ]


def test_last_hour_records_before_the_close_and_alerts_from_15():
    assert last_hour_phase(datetime(2026, 10, 7, 14, 44, tzinfo=ET)) is None
    assert last_hour_phase(datetime(2026, 10, 7, 14, 45, tzinfo=ET)) == "baseline"
    assert last_hour_phase(datetime(2026, 10, 7, 14, 59, tzinfo=ET)) == "baseline"
    assert last_hour_phase(datetime(2026, 10, 7, 15, 0, tzinfo=ET)) == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 15, 59, tzinfo=ET)) == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 16, 0, tzinfo=ET)) is None
    assert last_hour_phase(datetime(2026, 10, 10, 15, 10, tzinfo=ET)) is None
    assert last_hour_phase(datetime(2026, 10, 7, 13, 44, tzinfo=ET), hours=2) is None
    assert last_hour_phase(datetime(2026, 10, 7, 13, 45, tzinfo=ET), hours=2) == "baseline"
    assert last_hour_phase(datetime(2026, 10, 7, 13, 59, tzinfo=ET), hours=2) == "baseline"
    assert last_hour_phase(datetime(2026, 10, 7, 14, 0, tzinfo=ET), hours=2) == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 15, 59, tzinfo=ET), hours=2) == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 16, 0, tzinfo=ET), hours=2) is None
    assert last_hour_phase(datetime(2026, 10, 7, 7, 14, tzinfo=ET), hours=2, session="premarket") is None
    assert last_hour_phase(datetime(2026, 10, 7, 7, 15, tzinfo=ET), hours=2, session="premarket") == "baseline"
    assert last_hour_phase(datetime(2026, 10, 7, 7, 30, tzinfo=ET), hours=2, session="premarket") == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 9, 29, tzinfo=ET), hours=2, session="premarket") == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 9, 30, tzinfo=ET), hours=2, session="premarket") is None
    assert last_hour_phase(datetime(2026, 10, 7, 17, 44, tzinfo=ET), hours=2, session="afterhours") is None
    assert last_hour_phase(datetime(2026, 10, 7, 17, 45, tzinfo=ET), hours=2, session="afterhours") == "baseline"
    assert last_hour_phase(datetime(2026, 10, 7, 18, 0, tzinfo=ET), hours=2, session="afterhours") == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 19, 59, tzinfo=ET), hours=2, session="afterhours") == "alert"
    assert last_hour_phase(datetime(2026, 10, 7, 20, 0, tzinfo=ET), hours=2, session="afterhours") is None


def test_afterhours_late_window_is_second_half():
    # After-hours 16:00–20:00 → second half 18:00–20:00.
    assert not afterhours_late_window(datetime(2026, 10, 15, 17, 59, tzinfo=ET))
    assert afterhours_late_window(datetime(2026, 10, 15, 18, 0, tzinfo=ET))
    assert afterhours_late_window(datetime(2026, 10, 15, 19, 59, tzinfo=ET))
    assert not afterhours_late_window(datetime(2026, 10, 15, 20, 0, tzinfo=ET))
    assert not afterhours_late_window(datetime(2026, 10, 17, 18, 0, tzinfo=ET))


def test_session_late_window_is_second_half_of_each_session():
    # Premarket 04:00–09:30 → 06:45–09:30.
    assert session_late_window("premarket", datetime(2026, 10, 15, 6, 45, tzinfo=ET))
    assert not session_late_window("premarket", datetime(2026, 10, 15, 6, 44, tzinfo=ET))
    # Regular 09:30–16:00 → 12:45–16:00.
    assert session_late_window("regular", datetime(2026, 10, 15, 12, 45, tzinfo=ET))
    assert not session_late_window("regular", datetime(2026, 10, 15, 12, 44, tzinfo=ET))
    assert session_late_window("盘中", datetime(2026, 10, 15, 15, 0, tzinfo=ET))
    # Explicit hours override still works.
    assert session_late_window("regular", datetime(2026, 10, 15, 14, 0, tzinfo=ET), hours=2)
    assert not session_late_window("regular", datetime(2026, 10, 15, 13, 59, tzinfo=ET), hours=2)
    # Bounded window: last 3.75h until 2h before close → 12:15–14:00 ET.
    assert session_late_window(
        "regular",
        datetime(2026, 10, 15, 12, 15, tzinfo=ET),
        hours=3.75,
        end_hours=2,
    )
    assert session_late_window(
        "regular",
        datetime(2026, 10, 15, 13, 59, tzinfo=ET),
        hours=3.75,
        end_hours=2,
    )
    assert not session_late_window(
        "regular",
        datetime(2026, 10, 15, 14, 0, tzinfo=ET),
        hours=3.75,
        end_hours=2,
    )
    assert not session_late_window(
        "regular",
        datetime(2026, 10, 15, 12, 14, tzinfo=ET),
        hours=3.75,
        end_hours=2,
    )
    # Overnight 20:00–04:00 with hours=4.5 → 23:30–04:00 ET（≈17:30 NZ）.
    assert session_late_window(
        "overnight",
        datetime(2026, 10, 15, 23, 30, tzinfo=ET),
        hours=4.5,
    )
    assert session_late_window(
        "夜盘",
        datetime(2026, 10, 16, 3, 0, tzinfo=ET),
        hours=4.5,
    )
    assert not session_late_window(
        "overnight",
        datetime(2026, 10, 15, 23, 29, tzinfo=ET),
        hours=4.5,
    )
    assert not session_late_window(
        "overnight",
        datetime(2026, 10, 15, 22, 0, tzinfo=ET),
        hours=4.5,
    )


def test_overnight_window_spans_midnight():
    # Mon 20:00–Tue 04:00 keyed to Monday open day.
    assert is_overnight(datetime(2026, 10, 12, 20, 0, tzinfo=ET))
    assert is_overnight(datetime(2026, 10, 13, 0, 0, tzinfo=ET))
    assert is_overnight(datetime(2026, 10, 13, 3, 59, tzinfo=ET))
    assert not is_overnight(datetime(2026, 10, 13, 4, 0, tzinfo=ET))
    assert not is_overnight(datetime(2026, 10, 12, 19, 59, tzinfo=ET))
    assert overnight_session_day(datetime(2026, 10, 12, 20, 0, tzinfo=ET)) == date(
        2026, 10, 12
    )
    assert overnight_session_day(datetime(2026, 10, 13, 1, 0, tzinfo=ET)) == date(
        2026, 10, 12
    )
    assert et_session_name(datetime(2026, 10, 12, 21, 0, tzinfo=ET)) == "夜盘"
    assert et_session_name(datetime(2026, 10, 13, 2, 0, tzinfo=ET)) == "夜盘"
    # Sunday evening before Monday still opens overnight.
    assert is_overnight(datetime(2026, 10, 11, 20, 0, tzinfo=ET))
    assert overnight_session_day(datetime(2026, 10, 12, 1, 0, tzinfo=ET)) == date(
        2026, 10, 11
    )
    # Saturday evening stays closed.
    assert not is_overnight(datetime(2026, 10, 10, 20, 0, tzinfo=ET))
    assert not is_overnight(datetime(2026, 10, 11, 1, 0, tzinfo=ET))


def test_afterhours_board_slot_is_each_half_hour():
    assert afterhours_board_slot(datetime(2026, 10, 6, 15, 59, tzinfo=ET)) is None
    # First board at 16:15 ET (≈10:15 NZ); nothing before that.
    assert afterhours_board_slot(datetime(2026, 10, 6, 16, 0, tzinfo=ET)) is None
    assert afterhours_board_slot(datetime(2026, 10, 6, 16, 14, tzinfo=ET)) is None
    assert afterhours_board_slot(datetime(2026, 10, 6, 16, 15, tzinfo=ET)) == datetime(
        2026, 10, 6, 16, 15, tzinfo=ET
    )
    assert afterhours_board_slot(datetime(2026, 10, 6, 16, 29, tzinfo=ET)) == datetime(
        2026, 10, 6, 16, 15, tzinfo=ET
    )
    assert afterhours_board_slot(datetime(2026, 10, 6, 16, 30, tzinfo=ET)) == datetime(
        2026, 10, 6, 16, 30, tzinfo=ET
    )
    assert afterhours_board_slot(datetime(2026, 10, 6, 19, 44, tzinfo=ET)) == datetime(
        2026, 10, 6, 19, 30, tzinfo=ET
    )
    assert afterhours_board_slot(datetime(2026, 10, 6, 19, 45, tzinfo=ET)) == datetime(
        2026, 10, 6, 19, 45, tzinfo=ET
    )
    assert afterhours_board_slot(datetime(2026, 10, 6, 19, 59, tzinfo=ET)) == datetime(
        2026, 10, 6, 19, 45, tzinfo=ET
    )
    assert afterhours_board_slot(datetime(2026, 10, 6, 20, 0, tzinfo=ET)) is None
    assert afterhours_board_slot(datetime(2026, 10, 10, 17, 0, tzinfo=ET)) is None


def test_session_board_slot_covers_premarket_and_regular():
    assert session_board_slot("premarket", datetime(2026, 10, 6, 3, 59, tzinfo=ET)) is None
    assert session_board_slot("premarket", datetime(2026, 10, 6, 4, 0, tzinfo=ET)) == datetime(
        2026, 10, 6, 4, 0, tzinfo=ET
    )
    assert session_board_slot("premarket", datetime(2026, 10, 6, 8, 45, tzinfo=ET)) == datetime(
        2026, 10, 6, 8, 30, tzinfo=ET
    )
    assert session_board_slot("premarket", datetime(2026, 10, 6, 9, 30, tzinfo=ET)) is None
    assert session_board_slot("regular", datetime(2026, 10, 6, 9, 29, tzinfo=ET)) is None
    assert session_board_slot("regular", datetime(2026, 10, 6, 9, 30, tzinfo=ET)) == datetime(
        2026, 10, 6, 9, 30, tzinfo=ET
    )
    assert session_board_slot("regular", datetime(2026, 10, 6, 11, 5, tzinfo=ET)) == datetime(
        2026, 10, 6, 11, 0, tzinfo=ET
    )
    assert session_board_slot("regular", datetime(2026, 10, 6, 16, 0, tzinfo=ET)) is None
    assert session_board_slot("afterhours", datetime(2026, 10, 6, 16, 15, tzinfo=ET)) == (
        afterhours_board_slot(datetime(2026, 10, 6, 16, 15, tzinfo=ET))
    )


def test_afterhours_window():
    assert is_afterhours(datetime(2026, 9, 23, 16, 0, tzinfo=ET))
    assert is_afterhours(datetime(2026, 9, 23, 19, 59, tzinfo=ET))
    assert not is_afterhours(datetime(2026, 9, 23, 15, 59, tzinfo=ET))
    assert not is_afterhours(datetime(2026, 9, 23, 20, 0, tzinfo=ET))
    assert not is_afterhours(datetime(2026, 9, 26, 17, 0, tzinfo=ET))
    assert not is_afterhours(datetime(2026, 11, 26, 17, 0, tzinfo=ET))  # Thanksgiving


def test_seconds_until_session_end_matches_each_window():
    assert seconds_until_session_end(datetime(2026, 9, 23, 8, 30, tzinfo=ET)) == 3600
    assert seconds_until_session_end(datetime(2026, 9, 23, 15, 0, tzinfo=ET)) == 3600
    assert seconds_until_session_end(datetime(2026, 9, 23, 19, 0, tzinfo=ET)) == 3600
    # 03:00 ET is still overnight (ends 04:00).
    assert seconds_until_session_end(datetime(2026, 9, 23, 3, 0, tzinfo=ET)) == 3600
    # Weekday sessions abut; weekend is outside.
    assert seconds_until_session_end(datetime(2026, 9, 26, 12, 0, tzinfo=ET)) is None
    assert seconds_until_session_end(datetime(2026, 9, 23, 12, 0, tzinfo=ET)) == 4 * 3600


def test_seconds_until_next_extended_session():
    # Sunday 17:52 → overnight opens 20:00 same day.
    sunday_evening = datetime(2026, 9, 27, 17, 52, tzinfo=ET)
    assert seconds_until_extended_open(sunday_evening) == pytest.approx(2 * 3600 + 8 * 60)
    assert seconds_until_extended_open(datetime(2026, 9, 28, 4, 0, tzinfo=ET)) == 0
    regular = datetime(2026, 9, 28, 10, 0, tzinfo=ET)
    assert seconds_until_extended_open(regular) == pytest.approx(6 * 3600)


def test_trade_must_be_today_premarket():
    now = datetime(2026, 9, 23, 6, 50, tzinfo=ET)
    assert trade_is_premarket(datetime(2026, 9, 23, 5, 10, tzinfo=ET), now)
    assert not trade_is_premarket(datetime(2026, 9, 22, 20, 10, tzinfo=ET), now)
    assert not trade_is_premarket(datetime(2026, 9, 23, 16, 10, tzinfo=ET), now)


def test_premarket_mark_falls_back_to_today_quote():
    now = datetime(2026, 9, 23, 6, 50, tzinfo=ET)
    quote = Quote(
        symbol="ABCD",
        price=1.0,
        bid=2.1,
        ask=2.3,
        prev_close=2.0,
        trade_at=datetime(2026, 9, 22, 20, 0, tzinfo=ET),
        quote_at=datetime(2026, 9, 23, 5, 15, tzinfo=ET),
    )
    price, change, stamped = premarket_mark(quote, now)
    assert price == 2.2
    assert change == pytest.approx(10.0)
    assert stamped == quote.quote_at


def test_trading_day_uses_next_open():
    morning = datetime(2026, 9, 23, 6, 50, tzinfo=ET)
    clock = MarketClock(
        is_open=False,
        next_open=datetime(2026, 9, 23, 9, 30, tzinfo=ET),
    )
    assert is_trading_day(clock, morning)
    weekend = MarketClock(
        is_open=False,
        next_open=datetime(2026, 9, 28, 9, 30, tzinfo=ET),
    )
    assert not is_trading_day(weekend, datetime(2026, 9, 26, 10, 0, tzinfo=ET))
    # Thanksgiving 2026: weekday but next open is Friday.
    thanksgiving = datetime(2026, 11, 26, 16, 15, tzinfo=ET)
    holiday = MarketClock(
        is_open=False,
        next_open=datetime(2026, 11, 27, 9, 30, tzinfo=ET),
    )
    assert not is_trading_day(holiday, thanksgiving)


def test_trading_day_holiday_without_next_open():
    """Moomoo clocks omit next_open; calendar still marks Thanksgiving closed."""
    thanksgiving = datetime(2026, 11, 26, 10, 0, tzinfo=ET)
    moomoo_clock = MarketClock(is_open=False, next_open=None)
    assert not is_trading_day(moomoo_clock, thanksgiving)
    assert not is_trading_day(None, thanksgiving)
    # Day after Thanksgiving 2026 is early-close, still a trading day.
    early_close = datetime(2026, 11, 27, 10, 0, tzinfo=ET)
    assert is_trading_day(moomoo_clock, early_close)


def test_seconds_until_extended_open_skips_holidays():
    # Thanksgiving 2026 10:00 ET → next extended open is Fri Nov 27 04:00 ET.
    thanksgiving = datetime(2026, 11, 26, 10, 0, tzinfo=ET)
    wait = seconds_until_extended_open(thanksgiving)
    target = datetime(2026, 11, 27, 4, 0, tzinfo=ET)
    assert wait == pytest.approx((target - thanksgiving).total_seconds())


def test_session_board_slot_five_minute_interval():
    assert session_board_slot(
        "regular", datetime(2026, 10, 6, 9, 30, tzinfo=ET), interval_minutes=5
    ) == datetime(2026, 10, 6, 9, 30, tzinfo=ET)
    assert session_board_slot(
        "regular", datetime(2026, 10, 6, 9, 34, tzinfo=ET), interval_minutes=5
    ) == datetime(2026, 10, 6, 9, 30, tzinfo=ET)
    assert session_board_slot(
        "regular", datetime(2026, 10, 6, 9, 35, tzinfo=ET), interval_minutes=5
    ) == datetime(2026, 10, 6, 9, 35, tzinfo=ET)
    assert session_board_slot(
        "regular", datetime(2026, 10, 6, 11, 7, tzinfo=ET), interval_minutes=5
    ) == datetime(2026, 10, 6, 11, 5, tzinfo=ET)
    # Default half-hour path unchanged.
    assert session_board_slot("regular", datetime(2026, 10, 6, 11, 7, tzinfo=ET)) == datetime(
        2026, 10, 6, 11, 0, tzinfo=ET
    )


def test_trading_cycle_day_rolls_at_overnight_open():
    from datetime import date
    from monitor.session import trading_cycle_day

    # 19:59 ET (end of AH) stays on Monday; 20:00 ET (overnight open) rolls to Tuesday.
    assert trading_cycle_day(datetime(2026, 10, 12, 19, 59, tzinfo=ET)) == date(2026, 10, 12)
    assert trading_cycle_day(datetime(2026, 10, 12, 20, 0, tzinfo=ET)) == date(2026, 10, 13)
    # Midnight ET during overnight does NOT roll again.
    assert trading_cycle_day(datetime(2026, 10, 13, 0, 5, tzinfo=ET)) == date(2026, 10, 13)
    assert trading_cycle_day(datetime(2026, 10, 13, 4, 0, tzinfo=ET)) == date(2026, 10, 13)
    assert trading_cycle_day(datetime(2026, 10, 13, 16, 0, tzinfo=ET)) == date(2026, 10, 13)
