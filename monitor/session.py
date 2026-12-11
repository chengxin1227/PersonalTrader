from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from monitor.models import MarketClock, Quote

ET = ZoneInfo("America/New_York")
NZ = ZoneInfo("Pacific/Auckland")
PREMARKET_START = time(4, 0)
PREMARKET_END = time(9, 30)
AFTERHOURS_START = time(16, 0)
AFTERHOURS_END = time(20, 0)
# US overnight: 20:00 ET through 04:00 ET next calendar day.
OVERNIGHT_START = time(20, 0)
OVERNIGHT_END = time(4, 0)
REGULAR_START = time(9, 30)
REGULAR_END = time(16, 0)

# NYSE/Nasdaq full-close days (early-close days are intentionally omitted).
US_EQUITY_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        date(2025, 1, 1),
        date(2025, 1, 20),
        date(2025, 2, 17),
        date(2025, 4, 18),
        date(2025, 5, 26),
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
        # 2026
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        # 2027
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
        # 2028
        date(2028, 1, 17),
        date(2028, 2, 21),
        date(2028, 4, 14),
        date(2028, 5, 29),
        date(2028, 6, 19),
        date(2028, 7, 4),
        date(2028, 9, 4),
        date(2028, 11, 23),
        date(2028, 12, 25),
    }
)


def is_us_equity_holiday(day: date) -> bool:
    """True on NYSE/Nasdaq full-close holidays (not early-close days)."""
    return day in US_EQUITY_HOLIDAYS


def _is_session_calendar_day(day: date) -> bool:
    return day.weekday() < 5 and not is_us_equity_holiday(day)


def now_et(moment: datetime | None = None) -> datetime:
    current = moment or datetime.now(tz=ET)
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    return current.astimezone(ET)


def now_nz(moment: datetime | None = None) -> datetime:
    current = moment or datetime.now(tz=NZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=NZ)
    return current.astimezone(NZ)


def format_nz_clock(moment: datetime | None = None) -> str:
    """HH:MM in New Zealand time for Pushover / Slack titles."""
    return now_nz(moment).strftime("%H:%M")


def is_premarket(moment: datetime | None = None) -> bool:
    current = now_et(moment)
    if not _is_session_calendar_day(current.date()):
        return False
    return PREMARKET_START <= current.time() < PREMARKET_END


def is_afterhours(moment: datetime | None = None) -> bool:
    current = now_et(moment)
    if not _is_session_calendar_day(current.date()):
        return False
    return AFTERHOURS_START <= current.time() < AFTERHOURS_END


def _overnight_may_open_on(day: date) -> bool:
    """True if 20:00 ET on ``day`` can start a US overnight session.

    Trading-day evenings always qualify. Sunday evening before a Monday session
    also qualifies. Full-close holiday eves (e.g. Thanksgiving) do not.
    """
    if _is_session_calendar_day(day):
        return True
    return day.weekday() == 6 and _is_session_calendar_day(day + timedelta(days=1))


def overnight_session_day(moment: datetime | None = None) -> date | None:
    """ET calendar date of the 20:00 open for the overnight session containing ``moment``.

    Mon 20:00–Tue 04:00 → Monday. Sun 20:00–Mon 04:00 → Sunday.
    Returns None when not in overnight.
    """
    current = now_et(moment)
    clock = current.time()
    if clock >= OVERNIGHT_START:
        day = current.date()
        return day if _overnight_may_open_on(day) else None
    if clock < OVERNIGHT_END:
        day = current.date() - timedelta(days=1)
        return day if _overnight_may_open_on(day) else None
    return None


def is_overnight(moment: datetime | None = None) -> bool:
    """True during US overnight (20:00–04:00 ET), including the post-midnight half."""
    return overnight_session_day(moment) is not None


def trading_cycle_day(moment: datetime | None = None) -> date:
    """Trading-day key that rolls at overnight open (20:00 ET ≈ 14:00 NZ).

    One cycle is 夜盘 (20:00–04:00) → 盘前 (04:00–09:30) → 盘中 (09:30–16:00) → 盘后 (16:00–20:00).
    Rolling at 20:00 ET keeps 今日自选 / 今日重点 / 夜盘 rule groups intact across midnight ET.
    """
    current = now_et(moment)
    if current.time() >= OVERNIGHT_START:
        return current.date() + timedelta(days=1)
    return current.date()


def regular_close_approach(moment: datetime | None = None, minutes: int = 10) -> bool:
    """True during the last `minutes` of the regular session, before 16:00 ET."""
    current = now_et(moment)
    if not is_regular_session(current):
        return False
    close = datetime.combine(current.date(), AFTERHOURS_START, tzinfo=current.tzinfo)
    return current >= close - timedelta(minutes=minutes)


def afterhours_just_opened(moment: datetime | None = None, seconds: int = 45) -> bool:
    """True in the first `seconds` after 16:00 ET, while the close is still the regular close."""
    current = now_et(moment)
    if not is_afterhours(current):
        return False
    start = datetime.combine(current.date(), AFTERHOURS_START, tzinfo=current.tzinfo)
    return current < start + timedelta(seconds=seconds)


def afterhours_stable_due(
    moment: datetime | None,
    minutes: int,
    grace_seconds: int = 20,
) -> bool:
    """True only just after the opening window, so a late check does not use a longer range."""
    current = now_et(moment)
    if current.weekday() >= 5:
        return False
    end = datetime.combine(current.date(), AFTERHOURS_START, tzinfo=current.tzinfo) + timedelta(
        minutes=minutes
    )
    return end <= current < end + timedelta(seconds=grace_seconds)


def afterhours_stable_missed(
    moment: datetime | None,
    minutes: int,
    grace_seconds: int = 20,
) -> bool:
    current = now_et(moment)
    if current.weekday() >= 5 or current.time() < AFTERHOURS_START:
        return False
    end = datetime.combine(current.date(), AFTERHOURS_START, tzinfo=current.tzinfo) + timedelta(
        minutes=minutes, seconds=grace_seconds
    )
    return current >= end


CHECK_REMINDER_GRACE_MINUTES = 3
CHECK_REMINDER_NOTIFY = "Important-reminder"


class CheckReminder:
    """A once-a-day prompt to review the named rules."""

    def __init__(
        self,
        key: str,
        at: time,
        rule_ids: tuple[str, ...],
        label: str,
        *,
        high_priority: bool = True,
    ) -> None:
        self.key = key
        self.at = at
        self.rule_ids = rule_ids
        self.label = label
        self.high_priority = high_priority


# Built-in schedule empty — timed check reminders come from config/rules.yaml.
CHECK_REMINDERS: tuple[CheckReminder, ...] = ()


def session_open_window(
    moment: datetime | None = None,
    minutes: int = 15,
) -> bool:
    """True during the first ``minutes`` of 盘前 / 盘中 / 盘后 / 夜盘.

    Premarket from 04:00, regular from 09:30, after-hours from 16:00,
    overnight from 20:00 ET.
    """
    current = now_et(moment)
    if is_overnight(current):
        open_day = overnight_session_day(current)
        if open_day is None:
            return False
        start = datetime.combine(open_day, OVERNIGHT_START, tzinfo=current.tzinfo)
        return start <= current < start + timedelta(minutes=minutes)
    if not _is_session_calendar_day(current.date()):
        return False
    if is_premarket(current):
        start_at = PREMARKET_START
    elif is_regular_session(current):
        start_at = REGULAR_START
    elif is_afterhours(current):
        start_at = AFTERHOURS_START
    else:
        return False
    start = datetime.combine(current.date(), start_at, tzinfo=current.tzinfo)
    return start <= current < start + timedelta(minutes=minutes)


def afterhours_open_window(
    moment: datetime | None = None,
    minutes: int = 15,
) -> bool:
    """True during the first ``minutes`` of the after-hours session (from 16:00 ET)."""
    current = now_et(moment)
    if not is_afterhours(current):
        return False
    return session_open_window(current, minutes=minutes)


def session_late_window(
    session: str | None,
    moment: datetime | None = None,
    hours: float | None = None,
    end_hours: float | None = None,
) -> bool:
    """True during the second half of 盘前 / 盘中 / 盘后 / 夜盘.

    Default (hours=None): half the full session —
    premarket 06:45–09:30, regular 12:45–16:00, after-hours 18:00–20:00,
    overnight 00:00–04:00 (ET).
    If ``hours`` is set, window starts that many hours before session end.
    If ``end_hours`` is set, window stops that many hours before session end
    (e.g. regular hours=3.75, end_hours=2 → 12:15–14:00 ET / ≈06:15–08:00 NZ).
    Overnight with hours=4.5 → 23:30–04:00 ET（≈17:30–22:00 NZ）.
    """
    current = now_et(moment)
    key = (session or "").strip()
    if key in {"overnight", "夜盘"}:
        open_day = overnight_session_day(current)
        if open_day is None:
            return False
        session_start = datetime.combine(open_day, OVERNIGHT_START, tzinfo=current.tzinfo)
        session_end = datetime.combine(
            open_day + timedelta(days=1), OVERNIGHT_END, tzinfo=current.tzinfo
        )
    elif key in {"premarket", "盘前"}:
        if current.weekday() >= 5 or not is_premarket(current):
            return False
        start_bound, end = PREMARKET_START, PREMARKET_END
        session_start = datetime.combine(current.date(), start_bound, tzinfo=current.tzinfo)
        session_end = datetime.combine(current.date(), end, tzinfo=current.tzinfo)
    elif key in {"regular", "盘中"}:
        if current.weekday() >= 5 or not is_regular_session(current):
            return False
        start_bound, end = REGULAR_START, REGULAR_END
        session_start = datetime.combine(current.date(), start_bound, tzinfo=current.tzinfo)
        session_end = datetime.combine(current.date(), end, tzinfo=current.tzinfo)
    elif key in {"afterhours", "盘后"}:
        if current.weekday() >= 5 or not is_afterhours(current):
            return False
        start_bound, end = AFTERHOURS_START, AFTERHOURS_END
        session_start = datetime.combine(current.date(), start_bound, tzinfo=current.tzinfo)
        session_end = datetime.combine(current.date(), end, tzinfo=current.tzinfo)
    else:
        return False
    if hours is None:
        late_start = session_end - (session_end - session_start) / 2
    else:
        late_start = session_end - timedelta(hours=hours)
    if current < late_start:
        return False
    if end_hours is not None:
        late_end = session_end - timedelta(hours=end_hours)
        if current >= late_end:
            return False
    return True


def afterhours_late_window(
    moment: datetime | None = None,
    hours: float | None = None,
) -> bool:
    """True during the second half of after-hours (default 18:00–20:00 ET)."""
    return session_late_window("afterhours", moment, hours=hours)


def due_check_reminders(
    moment: datetime | None = None,
    extra: list[CheckReminder] | None = None,
) -> list[CheckReminder]:
    """Reminders whose clock time has arrived and is still inside the grace window."""
    current = now_et(moment)
    if current.weekday() >= 5:
        return []
    due: list[CheckReminder] = []
    for reminder in (*CHECK_REMINDERS, *(extra or [])):
        start = datetime.combine(current.date(), reminder.at, tzinfo=current.tzinfo)
        end = start + timedelta(minutes=CHECK_REMINDER_GRACE_MINUTES)
        if start <= current < end:
            due.append(reminder)
    return due


def check_reminder_text(label: str, names: list[str]) -> str:
    if not names:
        return label
    joined = names[0] if len(names) == 1 else "和".join(names)
    return f"{label}，请检查{joined}"


def _half_hour_slot(current: datetime) -> datetime:
    minute = 0 if current.minute < 30 else 30
    return current.replace(minute=minute, second=0, microsecond=0)


def _interval_slot(current: datetime, interval_minutes: int) -> datetime:
    """Floor ``current`` to the start of its ``interval_minutes`` bucket."""
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be positive")
    if interval_minutes == 30:
        return _half_hour_slot(current)
    if 60 % interval_minutes != 0:
        # Still floor within the hour for odd intervals (e.g. 5, 10, 15, 20).
        pass
    minute = (current.minute // interval_minutes) * interval_minutes
    return current.replace(minute=minute, second=0, microsecond=0)


def afterhours_board_slot(moment: datetime | None = None) -> datetime | None:
    """After-hours board marks: first at 16:15 ET, then each half hour, plus 19:45.

    16:15 ET ≈ 10:15 NZ — the first after-hours top-5 digest (no 16:00 board).
    Extra 19:45 ET ≈ 13:45 NZ board near the end of after-hours.
    """
    return session_board_slot("afterhours", moment)


def session_board_slot(
    session: str,
    moment: datetime | None = None,
    interval_minutes: int = 30,
) -> datetime | None:
    """Board marks for premarket / regular / afterhours.

    Default is half-hour. After-hours half-hour boards start at 16:15 ET
    (≈10:15 NZ), then :30 / :00, plus an extra 19:45 ET (≈13:45 NZ) mark.
    Custom intervals floor within the hour.
    """
    current = now_et(moment)
    interval = max(1, int(interval_minutes))
    if session == "premarket":
        if not is_premarket(current):
            return None
        return _interval_slot(current, interval)
    if session == "regular":
        if not is_regular_session(current):
            return None
        return _interval_slot(current, interval)
    if session == "afterhours":
        if not is_afterhours(current):
            return None
        if interval == 30:
            # Wait until 16:15 for the first board (≈10:15 NZ).
            if current.hour == 16 and current.minute < 15:
                return None
            if current.hour == 16 and 15 <= current.minute < 30:
                return current.replace(minute=15, second=0, microsecond=0)
            # Extra late board at 19:45 ET (≈13:45 NZ), after the 19:30 half-hour.
            if current.hour == 19 and current.minute >= 45:
                return current.replace(minute=45, second=0, microsecond=0)
            return _half_hour_slot(current)
        return _interval_slot(current, interval)
    return None


def last_hour_phase(
    moment: datetime | None = None,
    hours: int = 1,
    session: str = "regular",
) -> str | None:
    """Record prices for 15 minutes, then alert until the session ends.

    `hours` is the alert window before the session end. The baseline is the
    15 minutes just before that. Regular two hours start at 14:00. Premarket
    two hours start at 7:30. After-hours two hours start at 18:00.
    """
    current = now_et(moment)
    if not _is_session_calendar_day(current.date()):
        return None
    bounds = {
        "regular": (REGULAR_START, REGULAR_END),
        "premarket": (PREMARKET_START, PREMARKET_END),
        "afterhours": (AFTERHOURS_START, AFTERHOURS_END),
    }.get(session)
    if bounds is None:
        return None
    start_bound, end = bounds
    clock = current.time()
    if clock < start_bound or clock >= end:
        return None
    close = datetime.combine(current.date(), end, tzinfo=current.tzinfo)
    alert_start = close - timedelta(hours=hours)
    baseline_start = alert_start - timedelta(minutes=15)
    if current >= alert_start:
        return "alert"
    if current >= baseline_start:
        return "baseline"
    return None


def is_regular_session(moment: datetime | None = None) -> bool:
    current = now_et(moment)
    if not _is_session_calendar_day(current.date()):
        return False
    return REGULAR_START <= current.time() < REGULAR_END


def et_session_name(moment: datetime | None = None) -> str | None:
    """盘前 / 盘中 / 盘后 / 夜盘, or ``None`` outside those windows."""
    current = now_et(moment)
    if is_premarket(current):
        return "盘前"
    if is_regular_session(current):
        return "盘中"
    if is_afterhours(current):
        return "盘后"
    if is_overnight(current):
        return "夜盘"
    return None


def seconds_until_session_end(moment: datetime | None = None) -> int | None:
    """Seconds left in the current ET session, for Pushover ``ttl``.

    Premarket ends 09:30, regular 16:00, after-hours 20:00, overnight 04:00 next day.
    ``None`` outside those windows.
    """
    current = now_et(moment)
    if is_premarket(current):
        end = datetime.combine(current.date(), PREMARKET_END, tzinfo=ET)
    elif is_regular_session(current):
        end = datetime.combine(current.date(), REGULAR_END, tzinfo=ET)
    elif is_afterhours(current):
        end = datetime.combine(current.date(), AFTERHOURS_END, tzinfo=ET)
    elif is_overnight(current):
        open_day = overnight_session_day(current)
        if open_day is None:
            return None
        end = datetime.combine(open_day + timedelta(days=1), OVERNIGHT_END, tzinfo=ET)
    else:
        return None
    seconds = int((end - current).total_seconds())
    return max(1, seconds)


def extended_session_open(moment: datetime | None = None) -> bool:
    return is_premarket(moment) or is_afterhours(moment) or is_overnight(moment)


def seconds_until_extended_open(moment: datetime | None = None) -> float:
    """Seconds until the next pre-market, after-hours, or overnight window. Zero when open.

    Skips weekends and full-close exchange holidays (overnight still opens after
    a trading day's 20:00 even when the next calendar morning is Saturday).
    """
    current = now_et(moment)
    if extended_session_open(current):
        return 0.0
    # Look far enough to clear long holiday weekends (e.g. Fri holiday + weekend).
    for day_offset in range(0, 14):
        day = (current + timedelta(days=day_offset)).date()
        starts: list[time] = []
        if _is_session_calendar_day(day):
            starts.extend((PREMARKET_START, AFTERHOURS_START, OVERNIGHT_START))
        elif _overnight_may_open_on(day):
            # Sunday overnight before Monday.
            starts.append(OVERNIGHT_START)
        for start in starts:
            stamp = datetime.combine(day, start, tzinfo=ET)
            if stamp > current:
                return (stamp - current).total_seconds()
    return 3600.0


def recent_trading_days(end: date, count: int, *, include_end: bool) -> list[str]:
    """Weekdays ending at `end`. Premarket leaves out the unfinished session."""
    if count < 1:
        return []
    cursor = end if include_end else end - timedelta(days=1)
    found: list[str] = []
    while len(found) < count:
        if cursor.weekday() < 5:
            found.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    return found


def is_trading_day(clock: MarketClock | None, moment: datetime | None = None) -> bool:
    current = now_et(moment)
    if current.weekday() >= 5:
        return False
    if is_us_equity_holiday(current.date()):
        return False
    if clock is None:
        return True
    if clock.is_open:
        return True
    if clock.next_open is None:
        # Moomoo clock omits next_open; calendar already ruled out holidays.
        return True
    return clock.next_open.astimezone(ET).date() == current.date()


def premarket_mark(
    quote: Quote, moment: datetime | None = None
) -> tuple[float | None, float | None, datetime | None]:
    """Price, change vs previous close, and timestamp if that print is today's pre-market."""
    price = None
    stamped = None
    if trade_is_premarket(quote.trade_at, moment) and quote.price is not None:
        price = quote.price
        stamped = quote.trade_at
    elif trade_is_premarket(quote.quote_at, moment) and quote.bid is not None and quote.ask is not None:
        price = (quote.bid + quote.ask) / 2
        stamped = quote.quote_at
    if price is None or quote.prev_close in (None, 0):
        return None, None, stamped
    change = ((price - quote.prev_close) / quote.prev_close) * 100
    return price, change, stamped


def trade_is_premarket(traded_at: datetime | None, moment: datetime | None = None) -> bool:
    if traded_at is None:
        return False
    current = now_et(moment)
    traded = traded_at.astimezone(ET)
    if traded.date() != current.date():
        return False
    return PREMARKET_START <= traded.time() < PREMARKET_END
