from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from monitor.config import Settings
from monitor.models import MarketClock, Quote
from monitor.session import ET, now_et

logger = logging.getLogger("personaltrader.moomoo")

US_OPEN_STATES = {"MORNING", "AFTERNOON"}
CIRCUIT_BREAKER_STATUSES = {
    "RECOVERABLE_CIRCUIT_BREAKER",
    "UNRECOVERABLE_CIRCUIT_BREAKER",
}
_PAGE_SIZE = 200
_MAX_PAGES = 5


def is_circuit_breaker(status: str | None) -> bool:
    return status in CIRCUIT_BREAKER_STATUSES


def unchanged_symbols(
    previous: dict[str, float], quotes: list[Quote]
) -> tuple[dict[str, float], list[str]]:
    """Prices seen now, and symbols whose price is the same as the last check."""
    current: dict[str, float] = {}
    frozen: list[str] = []
    for quote in quotes:
        if quote.price is not None and quote.price > 0:
            mark = round(quote.price, 4)
        elif quote.change_pct is not None:
            mark = round(quote.change_pct, 4)
        else:
            continue
        current[quote.symbol] = mark
        if previous.get(quote.symbol) == mark:
            frozen.append(quote.symbol)
    return current, frozen


def is_upward_halt(quote: Quote) -> bool:
    """A gain halt pauses at the session high. A drop halt pauses at the low."""
    if not is_circuit_breaker(quote.sec_status):
        return False
    price = quote.price
    high = quote.daily_high
    if price is None or high is None or high <= 0 or price <= 0:
        return False
    if price < high * 0.999:
        return False
    low = quote.daily_low
    if low is not None and low > 0 and high > low * 1.001 and price <= low * 1.001:
        return False
    return True


def bare_symbol(code: str) -> str:
    text = str(code).strip().upper()
    if "." not in text:
        return text
    return text.split(".", 1)[1]


def _float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number):
        return None
    return number


def _parse_et(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.split(".")[0]
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return parsed.replace(tzinfo=ET)


def is_test_name(name: str) -> bool:
    return "test symbol" in name.lower()


def _load_exchanges(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(symbol).upper(): str(exchange) for symbol, exchange in payload.items()}


def _save_exchanges(path: Path, cache: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")


def is_otc_exchange(exchange: str | None) -> bool:
    """Moomoo marks US OTC, pink-sheet, and expert-market names as US_PINK."""
    return str(exchange or "").upper() == "US_PINK"


_exchange_lock = threading.RLock()
_exchange_cache: dict[str, str] | None = None


def line_slope(values: list[float]) -> float:
    count = len(values)
    if count < 2:
        return 0.0
    x_mean = (count - 1) / 2
    y_mean = sum(values) / count
    numerator = 0.0
    denominator = 0.0
    for index, value in enumerate(values):
        dx = index - x_mean
        numerator += dx * (value - y_mean)
        denominator += dx * dx
    if denominator == 0:
        return 0.0
    return numerator / denominator


def completed_daily_changes(
    bars: list[tuple[str, float]],
    *,
    today: str,
    include_today: bool,
) -> list[float]:
    """Daily percent changes, oldest first. Premarket drops the unfinished session."""
    changes: list[float] = []
    for day, change in sorted(bars):
        if include_today:
            if day > today:
                continue
        elif day >= today:
            continue
        changes.append(change)
    return changes


def recent_daily_window(end: date, count: int) -> tuple[str, str, int]:
    """Start, end, and page size for the most recent daily bars.

    OpenD treats a missing range as the past year and returns the oldest page
    first. A short window with room for every session in it keeps the latest days.
    """
    span = max(count * 4, 21)
    start = end - timedelta(days=span)
    return start.isoformat(), end.isoformat(), span + 1


def day_gain_exceeded(changes: list[float], minimum: float, lookback: int) -> bool:
    if lookback < 1:
        return False
    return any(change > minimum for change in changes[-lookback:])


def regular_session_uptrend(bars: list[tuple[float, float]], *, minimum_bars: int = 20) -> bool:
    """True when the regular-session path rises: fitted slope > 0 and close > open."""
    if len(bars) < minimum_bars:
        return False
    open_px = bars[0][0]
    close_px = bars[-1][1]
    if open_px <= 0:
        return False
    closes = [close for _open_px, close in bars]
    return line_slope(closes) > 0 and close_px > open_px


def _is_opend_limit(message: str) -> bool:
    lowered = message.lower()
    if "quota" in lowered or "high frequency" in lowered or "too frequent" in lowered:
        return True
    return "maximum" in lowered and "times per" in lowered


def after_hours_range_pct(
    price: float | None,
    change_pct: float | None,
    high: float | None,
    low: float | None,
) -> tuple[float, float] | None:
    """After-hours low and high versus the regular close, in percent.

    `change_pct` is the after-hours change already expressed in percent, the same
    unit as `after_change_rate` on a snapshot.
    """
    if price is None or change_pct is None or price <= 0:
        return None
    if high is None or low is None or high <= 0 or low <= 0:
        return None
    denominator = 1 + change_pct / 100
    if denominator <= 0:
        return None
    base = price / denominator
    if base <= 0:
        return None
    return (
        round((low - base) / base * 100, 4),
        round((high - base) / base * 100, 4),
    )


def regular_high_change_pct(high: float | None, prev_close: float | None) -> float | None:
    """Regular-session high versus the previous close, in percent."""
    if high is None or prev_close is None or high <= 0 or prev_close <= 0:
        return None
    return round((high - prev_close) / prev_close * 100, 4)


def regular_touch_change_pct(
    *,
    change_pct: float | None,
    high: float | None,
    prev_close: float | None,
    pre_high: float | None = None,
) -> float | None:
    """Peak regular-session gain: live change, or day high once it clears the pre-market high.

    Moomoo's `high_price` can still be the pre-market print. Only count that high as a
    regular-session touch after the session has traded above `pre_high`.
    """
    peaks: list[float] = []
    if change_pct is not None:
        peaks.append(change_pct)
    if high is not None and prev_close is not None and high > 0 and prev_close > 0:
        if pre_high is None or pre_high <= 0 or high > pre_high * 1.0001:
            peaks.append((high - prev_close) / prev_close * 100)
    if not peaks:
        return None
    return round(max(peaks), 4)


def session_mark(row: dict[str, Any], session: str) -> tuple[float, int] | None:
    """Premarket / after-hours / overnight price and share volume from a snapshot row."""
    if session == "premarket":
        price = _float(row.get("pre_price"))
        volume = _float(row.get("pre_volume"))
    elif session == "afterhours":
        price = _float(row.get("after_price"))
        volume = _float(row.get("after_volume"))
    elif session == "overnight":
        price = _float(row.get("overnight_price"))
        volume = _float(row.get("overnight_volume"))
    else:
        return None
    if price is None or price <= 0:
        return None
    return price, int(volume or 0)


def overnight_session_open(
    price: float | None,
    change_pct: float | None,
    *,
    explicit_open: float | None = None,
    regular_close: float | None = None,
    prev_close: float | None = None,
) -> float | None:
    """Base for overnight 实体涨幅.

    Moomoo omits ``overnight_open_price``. Live snapshots show
    ``overnight_change_rate`` / ``overnight_change_val`` are versus
    ``last_price`` (regular-session close), not the often-stale
    ``prev_close_price``. Prefer last_price, then recover from rate, then
    prev_close.
    """
    if explicit_open is not None and explicit_open > 0:
        return float(explicit_open)
    if regular_close is not None and regular_close > 0:
        return float(regular_close)
    if (
        price is not None
        and price > 0
        and change_pct is not None
        and change_pct != -100
    ):
        recovered = price / (1.0 + change_pct / 100.0)
        if recovered > 0:
            return recovered
    if prev_close is not None and prev_close > 0:
        return float(prev_close)
    return None


def quote_from_overnight(row: dict[str, Any]) -> Quote | None:
    """Build a Quote from snapshot overnight_* fields (US 夜盘)."""
    symbol = bare_symbol(str(row.get("code") or ""))
    if not symbol:
        return None
    name = str(row.get("name") or "").strip()
    if is_test_name(name):
        return None
    price = _float(row.get("overnight_price"))
    change = _float(row.get("overnight_change_rate"))
    if price is None or price <= 0 or change is None:
        return None
    volume = _float(row.get("overnight_volume"))
    overnight_high = _float(row.get("overnight_high_price"))
    regular_close = _float(row.get("last_price"))
    prev_close = _float(row.get("prev_close_price"))
    overnight_open = overnight_session_open(
        price,
        change,
        explicit_open=_float(row.get("overnight_open_price")),
        regular_close=regular_close,
        prev_close=prev_close,
    )
    band = after_hours_range_pct(
        price,
        change,
        overnight_high,
        _float(row.get("overnight_low_price")),
    )
    low_pct = high_pct = None
    if band is not None:
        low_pct, high_pct = band
    return Quote(
        symbol=symbol,
        company=name or None,
        price=price,
        change_pct=change,
        daily_open=overnight_open,
        regular_price=regular_close if regular_close and regular_close > 0 else None,
        prev_close=prev_close if prev_close and prev_close > 0 else None,
        volume=int(volume) if volume is not None else None,
        session_low_pct=low_pct,
        session_high_pct=high_pct,
    )


def quote_from_after_hours(row: dict[str, Any]) -> Quote | None:
    symbol = bare_symbol(str(row.get("code") or ""))
    if not symbol:
        return None
    name = str(row.get("name") or "").strip()
    if is_test_name(name):
        return None
    price = _float(row.get("after_price"))
    change = _float(row.get("after_change_rate"))
    if price is None or price <= 0 or change is None:
        return None
    # High/low can lag on fresh AH prints; still return price/change for sudden watches.
    band = after_hours_range_pct(
        price,
        change,
        _float(row.get("after_high_price")),
        _float(row.get("after_low_price")),
    )
    volume = _float(row.get("after_volume"))
    low_pct = high_pct = None
    if band is not None:
        low_pct, high_pct = band
    regular_price = _float(row.get("last_price"))
    prev_close = _float(row.get("prev_close_price"))
    regular_change = None
    if regular_price is not None and prev_close:
        regular_change = ((regular_price - prev_close) / prev_close) * 100
    return Quote(
        symbol=symbol,
        company=name or None,
        price=price,
        change_pct=change,
        regular_price=regular_price if regular_price and regular_price > 0 else None,
        regular_change_pct=regular_change,
        after_hours_price=price,
        after_hours_change_pct=change,
        volume=int(volume) if volume is not None else None,
        session_low_pct=low_pct,
        session_high_pct=high_pct,
    )


def quote_from_premarket(row: dict[str, Any]) -> Quote | None:
    symbol = bare_symbol(str(row.get("code") or ""))
    if not symbol:
        return None
    name = str(row.get("name") or "").strip()
    if is_test_name(name):
        return None
    price = _float(row.get("pre_price"))
    change = _float(row.get("pre_change_rate"))
    if price is None or price <= 0 or change is None:
        return None
    volume = _float(row.get("pre_volume"))
    after_price = _float(row.get("after_price"))
    pre_high = _float(row.get("pre_high_price"))
    # Snapshot open during premarket is the 盘前开盘 used for 实体涨幅.
    daily_open = _float(row.get("open_price"))
    prev_close = _float(row.get("prev_close_price"))
    if prev_close is None and change != -100:
        # pre_change_rate is vs prior close when the feed omits prev_close_price.
        prev_close = price / (1.0 + change / 100.0)
    band = after_hours_range_pct(
        price,
        change,
        pre_high,
        _float(row.get("pre_low_price")),
    )
    low_pct = high_pct = None
    if band is not None:
        low_pct, high_pct = band
    return Quote(
        symbol=symbol,
        company=name or None,
        price=price,
        change_pct=change,
        daily_open=daily_open if daily_open and daily_open > 0 else None,
        prev_close=prev_close if prev_close and prev_close > 0 else None,
        premarket_price=price,
        premarket_high=pre_high if pre_high and pre_high > 0 else None,
        premarket_change_pct=change,
        after_hours_price=after_price if after_price and after_price > 0 else None,
        after_hours_change_pct=_float(row.get("after_change_rate")),
        volume=int(volume) if volume is not None else None,
        session_low_pct=low_pct,
        session_high_pct=high_pct,
    )


def quote_from_snapshot(row: dict[str, Any]) -> Quote:
    symbol = bare_symbol(str(row.get("code") or ""))
    price = _float(row.get("last_price"))
    prev_close = _float(row.get("prev_close_price"))
    change_pct = None
    if price is not None and prev_close:
        change_pct = ((price - prev_close) / prev_close) * 100
    volume = _float(row.get("volume"))
    status = str(row.get("sec_status") or "").strip()
    if status in {"", "N/A", "NONE"}:
        status = ""
    pre_price = _float(row.get("pre_price"))
    pre_high = _float(row.get("pre_high_price"))
    after_price = _float(row.get("after_price"))
    return Quote(
        symbol=symbol,
        price=price,
        bid=_float(row.get("bid_price")),
        ask=_float(row.get("ask_price")),
        daily_open=_float(row.get("open_price")),
        daily_high=_float(row.get("high_price")),
        daily_low=_float(row.get("low_price")),
        prev_close=prev_close,
        change_pct=change_pct,
        regular_price=price if price and price > 0 else None,
        regular_change_pct=change_pct,
        premarket_price=pre_price if pre_price and pre_price > 0 else None,
        premarket_high=pre_high if pre_high and pre_high > 0 else None,
        premarket_change_pct=_float(row.get("pre_change_rate")),
        after_hours_price=after_price if after_price and after_price > 0 else None,
        after_hours_change_pct=_float(row.get("after_change_rate")),
        volume=int(volume) if volume is not None else None,
        company=str(row.get("name") or "").strip() or None,
        sec_status=status or None,
        updated_at=_parse_et(row.get("update_time")),
    )


def quote_from_rank(
    row: dict[str, Any],
    *,
    price_key: str = "pre_market_price",
    change_key: str = "pre_market_change_ratio",
    volume_key: str = "pre_market_volume",
) -> Quote | None:
    name = str(row.get("name") or "")
    if is_test_name(name):
        return None
    symbol = bare_symbol(str(row.get("security") or ""))
    if not symbol:
        return None
    volume = _float(row.get(volume_key))
    price = _float(row.get(price_key))
    change = _float(row.get(change_key))
    close = _float(row.get("close_price"))
    return Quote(
        symbol=symbol,
        price=price,
        prev_close=close,
        change_pct=change,
        regular_change_pct=_float(row.get("change_ratio")),
        regular_price=close if price_key == "after_hours_price" and close and close > 0 else None,
        premarket_price=price if price_key == "pre_market_price" else None,
        premarket_change_pct=change if price_key == "pre_market_price" else None,
        after_hours_price=price if price_key == "after_hours_price" else None,
        after_hours_change_pct=change if price_key == "after_hours_price" else None,
        volume=int(volume) if volume is not None else None,
        company=name.strip() or None,
    )


def quote_from_filter(item: Any) -> Quote | None:
    name = str(getattr(item, "stock_name", "") or "")
    if is_test_name(name):
        return None
    symbol = bare_symbol(str(getattr(item, "stock_code", "") or ""))
    if not symbol:
        return None
    fields = getattr(item, "__dict__", {})
    price = _float(fields.get("cur_price"))
    volume = _float(fields.get(("volume", 1)))
    return Quote(
        symbol=symbol,
        company=name.strip() or None,
        price=price,
        volume=int(volume) if volume is not None else None,
    )


def afterhours_leaders(
    quotes: list[Quote],
    limit: int,
    min_volume: int | None = None,
    min_change: float | None = None,
) -> list[Quote]:
    """Rank by after-hours gain. Skip zero prices, and thin names after the open."""
    ready: list[Quote] = []
    for quote in quotes:
        if quote.price is None or quote.price <= 0:
            continue
        if quote.change_pct is None:
            continue
        if min_change is not None and quote.change_pct <= min_change:
            continue
        if min_volume is not None and (quote.volume is None or quote.volume <= min_volume):
            continue
        ready.append(quote)
    ready.sort(
        key=lambda item: item.change_pct if item.change_pct is not None else float("-inf"),
        reverse=True,
    )
    return ready[:limit]


def observed_session_peak(quote: Quote) -> float | None:
    """Best session gain seen on this quote: live change or session high."""
    peak = quote.change_pct
    if quote.session_high_pct is not None:
        peak = (
            quote.session_high_pct
            if peak is None
            else max(peak, quote.session_high_pct)
        )
    return peak


def observed_afterhours_peak(quote: Quote) -> float | None:
    """Alias for after-hours peak boards."""
    return observed_session_peak(quote)


def peak_leaders(
    quotes: list[Quote],
    peaks: dict[str, float],
    limit: int,
    min_volume: int | None = None,
) -> list[Quote]:
    """Rank by current session gain, highest first; attach peak for the board line."""
    ready: list[tuple[float, Quote]] = []
    for quote in quotes:
        if quote.price is None or quote.price <= 0:
            continue
        if quote.change_pct is None:
            continue
        if min_volume is not None and (quote.volume is None or quote.volume <= min_volume):
            continue
        observed = observed_session_peak(quote)
        stored = peaks.get(quote.symbol.upper())
        peak_candidates = [
            value
            for value in (observed, stored, quote.change_pct)
            if value is not None
        ]
        peak = max(peak_candidates)
        ready.append(
            (
                quote.change_pct,
                quote.model_copy(update={"session_high_pct": peak}),
            )
        )
    ready.sort(key=lambda item: item[0], reverse=True)
    return [quote for _change, quote in ready[:limit]]


def afterhours_peak_leaders(
    quotes: list[Quote],
    peaks: dict[str, float],
    limit: int,
    min_volume: int | None = None,
) -> list[Quote]:
    """Alias for after-hours top boards (current gain rank, peak on the line)."""
    return peak_leaders(quotes, peaks, limit, min_volume)


def afterhours_touch_session(minimum: float) -> str:
    return f"afterhours_touch_{minimum:g}"


def total_market_cap(
    *,
    total_market_val: float | None,
    shares: float | None,
    last_price: float | None,
) -> float | None:
    if total_market_val and total_market_val > 0:
        return total_market_val
    if shares and last_price:
        return shares * last_price
    return None


def yesterday_cap(
    *,
    shares: float | None,
    prev_close: float | None,
    total_market_val: float | None,
    last_price: float | None,
) -> float | None:
    if shares and prev_close:
        return shares * prev_close
    if total_market_val and last_price and prev_close and last_price > 0:
        return total_market_val * prev_close / last_price
    return None


class MoomooClient:
    def __init__(self, settings: Settings) -> None:
        self._host = settings.moomoo_host
        self._port = settings.moomoo_port
        self._exchange_path = settings.data_dir / "exchanges.json"
        self._ctx: Any = None
        self._lock = threading.RLock()
        self._pending_problem: str | None = None
        # Short TTL cache: stock-filter max 10 calls / 30s across the whole process.
        self._regular_gainers_cache: dict[
            tuple[float, int, float | None, float | None, float | None],
            tuple[float, list[Quote]],
        ] = {}
        self._filter_blocked_until: float = 0.0

    def _exchanges(self) -> dict[str, str]:
        global _exchange_cache
        with _exchange_lock:
            if _exchange_cache is None:
                _exchange_cache = _load_exchanges(self._exchange_path)
            return _exchange_cache

    def _remember_exchanges(self, found: dict[str, str]) -> None:
        with _exchange_lock:
            cache = self._exchanges()
            fresh = [
                symbol
                for symbol, exchange in found.items()
                if is_otc_exchange(exchange) and not is_otc_exchange(cache.get(symbol))
            ]
            cache.update({symbol: exchange for symbol, exchange in found.items() if symbol})
            _save_exchanges(self._exchange_path, cache)
        if fresh:
            logger.info("Skip OTC: %s", ", ".join(sorted(fresh)))

    def _lookup_exchanges_sync(self, symbols: list[str]) -> dict[str, str] | None:
        from moomoo import RET_OK, Market, SecurityType

        found: dict[str, str] = {}
        codes = [f"US.{symbol}" for symbol in symbols]
        with self._lock:
            context = self._context()
            for start in range(0, len(codes), _PAGE_SIZE):
                chunk = codes[start : start + _PAGE_SIZE]
                ret, data = context.get_stock_basicinfo(Market.US, SecurityType.STOCK, chunk)
                if ret != RET_OK:
                    logger.warning("Moomoo exchange lookup failed: %s", data)
                    return None
                rows = data.to_dict(orient="records") if data is not None else []
                for row in rows:
                    symbol = bare_symbol(str(row.get("code") or ""))
                    if symbol:
                        found[symbol] = str(row.get("exchange_type") or "")
        return found

    def _without_otc_sync(self, symbols: list[str]) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()
        for symbol in symbols:
            key = symbol.strip().upper()
            if not key or key in seen:
                continue
            seen.add(key)
            ordered.append(key)
        if not ordered:
            return []
        missing = [symbol for symbol in ordered if symbol not in self._exchanges()]
        if missing:
            found = self._lookup_exchanges_sync(missing)
            if found is None:
                return ordered
            for symbol in missing:
                found.setdefault(symbol, "")
            self._remember_exchanges(found)
        return [symbol for symbol in ordered if not is_otc_exchange(self._exchanges().get(symbol))]

    def _listed_codes(self, symbols: list[str]) -> list[str]:
        return [f"US.{symbol}" for symbol in self._without_otc_sync(symbols)]

    def _remember_problem(self, message: str) -> None:
        with self._lock:
            self._pending_problem = str(message)

    def take_problem(self) -> str | None:
        with self._lock:
            message = self._pending_problem
            self._pending_problem = None
            return message

    def _context(self) -> Any:
        if self._ctx is None:
            from moomoo import OpenQuoteContext

            self._ctx = OpenQuoteContext(host=self._host, port=self._port)
        return self._ctx

    def _close_sync(self) -> None:
        with self._lock:
            if self._ctx is not None:
                self._ctx.close()
                self._ctx = None

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)

    def _snapshot_rows(self, context: Any, codes: list[str]) -> list[dict[str, Any]]:
        from moomoo import RET_OK

        if not codes:
            return []
        ret, data = context.get_market_snapshot(codes)
        if ret == RET_OK:
            return data.to_dict(orient="records")
        message = str(data)
        if _is_opend_limit(message):
            self._remember_problem(message)
            logger.warning("Moomoo snapshot paused: %s", message)
            return []
        if len(codes) == 1:
            logger.warning("Skip %s: %s", codes[0], message)
            return []
        blocked = [
            code
            for code in codes
            if f" {bare_symbol(code)}." in f" {message}" or message.endswith(bare_symbol(code))
        ]
        if blocked and len(blocked) < len(codes):
            logger.warning("Moomoo skipped %s", ", ".join(bare_symbol(code) for code in blocked))
            kept = [code for code in codes if code not in blocked]
            return self._snapshot_rows(context, kept)
        middle = len(codes) // 2
        return self._snapshot_rows(context, codes[:middle]) + self._snapshot_rows(
            context, codes[middle:]
        )

    def _snapshots_sync(self, symbols: list[str]) -> dict[str, Quote]:
        codes = self._listed_codes(symbols)
        if not codes:
            return {}
        with self._lock:
            rows = self._snapshot_rows(self._context(), codes)
        quotes: dict[str, Quote] = {}
        for row in rows:
            quote = quote_from_snapshot(row)
            if quote.symbol:
                quotes[quote.symbol] = quote
        return quotes

    async def snapshots(self, symbols: list[str]) -> dict[str, Quote]:
        return await asyncio.to_thread(self._snapshots_sync, symbols)

    def _after_hours_change_sync(self, symbol: str) -> float | None:
        code = f"US.{symbol.strip().upper()}"
        with self._lock:
            rows = self._snapshot_rows(self._context(), [code])
        if not rows:
            return None
        row = rows[0]
        price = _float(row.get("after_price"))
        change = _float(row.get("after_change_rate"))
        if price is None or price <= 0 or change is None:
            return None
        return change

    async def after_hours_change(self, symbol: str) -> float | None:
        return await asyncio.to_thread(self._after_hours_change_sync, symbol)

    def _clock_sync(self) -> MarketClock:
        from moomoo import RET_OK

        with self._lock:
            ret, data = self._context().get_global_state()
        if ret != RET_OK:
            raise RuntimeError(f"Moomoo clock failed: {data}")
        raw_ts = data.get("local_timestamp") or data.get("timestamp")
        timestamp = None
        if raw_ts is not None:
            timestamp = datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
        return MarketClock(
            is_open=str(data.get("market_us") or "") in US_OPEN_STATES,
            timestamp=timestamp,
        )

    async def clock(self) -> MarketClock:
        return await asyncio.to_thread(self._clock_sync)

    def _scan_sync(
        self,
        min_change_pct: float,
        session: str = "premarket",
        max_market_cap: float | None = None,
        limit: int | None = None,
        max_pages: int = _MAX_PAGES,
        min_market_cap: float | None = None,
    ) -> list[tuple[Quote, float | None]]:
        from moomoo import RET_OK, SimpleRankFilter, SimpleRankIndicatorType

        filter_list = None
        if min_market_cap is not None or max_market_cap is not None:
            kwargs: dict[str, float] = {}
            if min_market_cap is not None:
                kwargs["interval_min"] = min_market_cap
            if max_market_cap is not None:
                kwargs["interval_max"] = max_market_cap
            filter_list = [
                SimpleRankFilter(SimpleRankIndicatorType.MARKET_CAP, **kwargs)
            ]
        if session == "afterhours":
            rank_method = "get_us_after_hours_rank"
            change_key = "after_hours_change_ratio"
            price_key = "after_hours_price"
            volume_key = "after_hours_volume"
            failure = "Moomoo after-hours rank failed"
        elif session == "overnight":
            rank_method = "get_us_overnight_rank"
            change_key = "overnight_change_ratio"
            price_key = "overnight_price"
            volume_key = "overnight_volume"
            failure = "Moomoo overnight rank failed"
        else:
            rank_method = "get_us_pre_market_rank"
            change_key = "pre_market_change_ratio"
            price_key = "pre_market_price"
            volume_key = "pre_market_volume"
            failure = "Moomoo pre-market rank failed"

        quotes: list[Quote] = []
        offset = 0
        with self._lock:
            context = self._context()
            for _page in range(max_pages):
                ret, data = getattr(context, rank_method)(
                    count=_PAGE_SIZE, offset=offset, filter_list=filter_list
                )
                if ret != RET_OK:
                    raise RuntimeError(f"{failure}: {data}")
                all_count, frame = data
                if frame is None or frame.empty:
                    break
                stop = False
                for row in frame.to_dict(orient="records"):
                    change = _float(row.get(change_key))
                    if change is None:
                        continue
                    if change < min_change_pct:
                        stop = True
                        break
                    quote = quote_from_rank(
                        row,
                        price_key=price_key,
                        change_key=change_key,
                        volume_key=volume_key,
                    )
                    if quote is not None:
                        quotes.append(quote)
                        if limit is not None and len(quotes) >= limit:
                            stop = True
                            break
                offset += len(frame)
                if stop or offset >= int(all_count):
                    break
        if not quotes:
            return []
        listed = set(self._without_otc_sync([quote.symbol for quote in quotes]))
        return [(quote, None) for quote in quotes if quote.symbol in listed]

    async def scan_premarket(
        self,
        min_change_pct: float,
        max_market_cap: float,
        min_market_cap: float | None = None,
    ) -> list[tuple[Quote, float | None]]:
        if min_market_cap is None:
            logger.info(
                "Moomoo pre-market rank, gain >= %.1f%%, total cap <= %.0f",
                min_change_pct,
                max_market_cap,
            )
        else:
            logger.info(
                "Moomoo pre-market rank, gain >= %.1f%%, total cap > %.0f and <= %.0f",
                min_change_pct,
                min_market_cap,
                max_market_cap,
            )
        found = await asyncio.to_thread(
            self._scan_sync,
            min_change_pct,
            "premarket",
            max_market_cap,
            None,
            _MAX_PAGES,
            min_market_cap,
        )
        logger.info("Moomoo pre-market names above threshold: %s", len(found))
        return found

    async def scan_afterhours(
        self,
        min_change_pct: float,
        max_market_cap: float | None = None,
        max_pages: int = _MAX_PAGES,
        min_market_cap: float | None = None,
    ) -> list[tuple[Quote, float | None]]:
        if max_market_cap is None and min_market_cap is None:
            logger.info("Moomoo after-hours rank, gain >= %.1f%%", min_change_pct)
        elif min_market_cap is None:
            logger.info(
                "Moomoo after-hours rank, gain >= %.1f%%, total cap <= %.0f",
                min_change_pct,
                max_market_cap,
            )
        else:
            logger.info(
                "Moomoo after-hours rank, gain >= %.1f%%, total cap > %.0f and <= %.0f",
                min_change_pct,
                min_market_cap,
                max_market_cap or 0,
            )
        found = await asyncio.to_thread(
            self._scan_sync,
            min_change_pct,
            "afterhours",
            max_market_cap,
            None,
            max_pages,
            min_market_cap,
        )
        logger.info("Moomoo after-hours names above threshold: %s", len(found))
        return found

    def _after_hours_quotes_sync(self, symbols: list[str]) -> dict[str, Quote] | None:
        codes = self._listed_codes(symbols)
        if not codes:
            return {}
        quotes: dict[str, Quote] = {}
        with self._lock:
            context = self._context()
            for start in range(0, len(codes), _PAGE_SIZE):
                chunk = codes[start : start + _PAGE_SIZE]
                pending = self._pending_problem
                rows = self._snapshot_rows(context, chunk)
                if (
                    not rows
                    and self._pending_problem
                    and self._pending_problem != pending
                    and _is_opend_limit(self._pending_problem)
                ):
                    return None
                for row in rows:
                    quote = quote_from_after_hours(row)
                    if quote is not None and quote.symbol:
                        quotes[quote.symbol] = quote
        return quotes

    async def after_hours_quotes(self, symbols: list[str]) -> dict[str, Quote] | None:
        return await asyncio.to_thread(self._after_hours_quotes_sync, symbols)

    async def scan_overnight(
        self,
        min_change_pct: float,
        max_market_cap: float | None = None,
        max_pages: int = _MAX_PAGES,
        min_market_cap: float | None = None,
    ) -> list[tuple[Quote, float | None]]:
        if max_market_cap is None and min_market_cap is None:
            logger.info("Moomoo overnight rank, gain >= %.1f%%", min_change_pct)
        elif min_market_cap is None:
            logger.info(
                "Moomoo overnight rank, gain >= %.1f%%, total cap <= %.0f",
                min_change_pct,
                max_market_cap,
            )
        else:
            logger.info(
                "Moomoo overnight rank, gain >= %.1f%%, total cap > %.0f and <= %.0f",
                min_change_pct,
                min_market_cap,
                max_market_cap or 0,
            )
        found = await asyncio.to_thread(
            self._scan_sync,
            min_change_pct,
            "overnight",
            max_market_cap,
            None,
            max_pages,
            min_market_cap,
        )
        logger.info("Moomoo overnight names above threshold: %s", len(found))
        return found

    def _overnight_quotes_sync(self, symbols: list[str]) -> dict[str, Quote] | None:
        codes = self._listed_codes(symbols)
        if not codes:
            return {}
        quotes: dict[str, Quote] = {}
        with self._lock:
            context = self._context()
            for start in range(0, len(codes), _PAGE_SIZE):
                chunk = codes[start : start + _PAGE_SIZE]
                pending = self._pending_problem
                rows = self._snapshot_rows(context, chunk)
                if (
                    not rows
                    and self._pending_problem
                    and self._pending_problem != pending
                    and _is_opend_limit(self._pending_problem)
                ):
                    return None
                for row in rows:
                    quote = quote_from_overnight(row)
                    if quote is not None and quote.symbol:
                        quotes[quote.symbol] = quote
        return quotes

    async def overnight_quotes(self, symbols: list[str]) -> dict[str, Quote] | None:
        return await asyncio.to_thread(self._overnight_quotes_sync, symbols)

    def _premarket_quotes_sync(self, symbols: list[str]) -> dict[str, Quote] | None:
        codes = self._listed_codes(symbols)
        if not codes:
            return {}
        quotes: dict[str, Quote] = {}
        with self._lock:
            context = self._context()
            for start in range(0, len(codes), _PAGE_SIZE):
                chunk = codes[start : start + _PAGE_SIZE]
                pending = self._pending_problem
                rows = self._snapshot_rows(context, chunk)
                if (
                    not rows
                    and self._pending_problem
                    and self._pending_problem != pending
                    and _is_opend_limit(self._pending_problem)
                ):
                    return None
                for row in rows:
                    quote = quote_from_premarket(row)
                    if quote is not None and quote.symbol:
                        quotes[quote.symbol] = quote
        return quotes

    async def premarket_quotes(self, symbols: list[str]) -> dict[str, Quote] | None:
        return await asyncio.to_thread(self._premarket_quotes_sync, symbols)

    def _session_marks_sync(self, symbols: list[str], session: str) -> dict[str, tuple[float, int]] | None:
        codes = self._listed_codes(symbols)
        if not codes:
            return {}
        marks: dict[str, tuple[float, int]] = {}
        with self._lock:
            context = self._context()
            for start in range(0, len(codes), _PAGE_SIZE):
                chunk = codes[start : start + _PAGE_SIZE]
                pending = self._pending_problem
                rows = self._snapshot_rows(context, chunk)
                if (
                    not rows
                    and self._pending_problem
                    and self._pending_problem != pending
                    and _is_opend_limit(self._pending_problem)
                ):
                    return None
                for row in rows:
                    mark = session_mark(row, session)
                    symbol = bare_symbol(str(row.get("code") or ""))
                    if mark is not None and symbol:
                        marks[symbol] = mark
        return marks

    async def session_marks(
        self, symbols: list[str], session: str
    ) -> dict[str, tuple[float, int]] | None:
        return await asyncio.to_thread(self._session_marks_sync, symbols, session)

    async def top_afterhours(
        self,
        max_market_cap: float,
        limit: int,
        min_volume: int | None = None,
        min_market_cap: float | None = None,
    ) -> list[Quote]:
        """Top N from the US after-hours rank board (not a full-market scan).

        Walks ``get_us_after_hours_rank`` from the top. When volume is filtered,
        over-fetch a short head of the board (at most one page) so thin names can
        be skipped — never paginate the whole market.
        """
        if min_market_cap is None:
            cap_text = f"total cap <= {max_market_cap:.0f}"
        else:
            cap_text = (
                f"total cap > {min_market_cap:.0f} and <= {max_market_cap:.0f}"
            )
        # Head of the AH board only. Volume filter may skip some rows, so pull a
        # small multiple of ``limit``, capped at one rank page.
        if min_volume is None:
            page_limit = max(limit, 1)
            logger.info(
                "Moomoo after-hours rank, top %s, %s",
                limit,
                cap_text,
            )
        else:
            page_limit = min(_PAGE_SIZE, max(limit * 20, limit))
            logger.info(
                "Moomoo after-hours rank, top %s, %s, volume > %s",
                limit,
                cap_text,
                min_volume,
            )
        max_pages = max(1, (page_limit + _PAGE_SIZE - 1) // _PAGE_SIZE)
        found = await asyncio.to_thread(
            self._scan_sync,
            -1_000_000,
            "afterhours",
            max_market_cap,
            page_limit,
            max_pages,
            min_market_cap,
        )
        return afterhours_leaders([quote for quote, _cap in found], limit, min_volume)

    def _session_uptrend_sync(self, symbol: str, session_day: str) -> bool | None:
        from moomoo import RET_OK, AuType, KLType, Session

        code = f"US.{symbol.strip().upper()}"
        with self._lock:
            ret, data, _page = self._context().request_history_kline(
                code,
                start=f"{session_day} 09:30:00",
                end=f"{session_day} 16:00:00",
                ktype=KLType.K_5M,
                autype=AuType.NONE,
                max_count=120,
                session=Session.RTH,
            )
        if ret != RET_OK:
            message = str(data)
            self._remember_problem(message)
            if "frequency" in message or "quota" in message.lower():
                logger.warning("Kline quota hit while checking %s", symbol)
                return None
            logger.warning("Kline failed for %s: %s", symbol, message)
            return False
        if data is None or data.empty:
            return False
        start = datetime.strptime(f"{session_day} 09:30:00", "%Y-%m-%d %H:%M:%S")
        end = datetime.strptime(f"{session_day} 16:00:00", "%Y-%m-%d %H:%M:%S")
        bars: list[tuple[float, float]] = []
        for row in data.to_dict(orient="records"):
            raw_time = str(row.get("time_key") or "").split(".")[0]
            try:
                stamp = datetime.strptime(raw_time, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if stamp < start or stamp >= end:
                continue
            open_px = _float(row.get("open"))
            close_px = _float(row.get("close"))
            if open_px is None or close_px is None:
                continue
            bars.append((open_px, close_px))
        return regular_session_uptrend(bars)

    async def session_uptrend(self, symbol: str, session_day: str) -> bool | None:
        return await asyncio.to_thread(self._session_uptrend_sync, symbol, session_day)

    def _recent_daily_changes_sync(self, symbol: str, count: int) -> list[tuple[str, float]] | None:
        from moomoo import RET_OK, AuType, KLType

        code = f"US.{symbol.strip().upper()}"
        start, end, limit = recent_daily_window(now_et().date(), count)
        with self._lock:
            ret, data, _page = self._context().request_history_kline(
                code,
                start=start,
                end=end,
                ktype=KLType.K_DAY,
                autype=AuType.NONE,
                max_count=limit,
            )
        if ret != RET_OK:
            message = str(data)
            self._remember_problem(message)
            lowered = message.lower()
            if "frequency" in lowered or "quota" in lowered:
                logger.warning("Kline quota hit while checking %s", symbol)
                return None
            logger.warning("Daily kline failed for %s: %s", symbol, message)
            return None
        if data is None or data.empty:
            return []
        bars: list[tuple[str, float]] = []
        for row in data.to_dict(orient="records"):
            day = str(row.get("time_key") or "")[:10]
            change = _float(row.get("change_rate"))
            if change is None:
                close_px = _float(row.get("close"))
                last_close = _float(row.get("last_close"))
                if close_px is not None and last_close is not None and last_close > 0:
                    change = (close_px - last_close) / last_close * 100
            if day and change is not None:
                bars.append((day, change))
        return bars

    async def recent_daily_changes(self, symbol: str, count: int) -> list[tuple[str, float]] | None:
        return await asyncio.to_thread(self._recent_daily_changes_sync, symbol, count)

    def _regular_gainers_sync(
        self,
        min_change_pct: float,
        max_pages: int = 15,
        max_market_cap: float | None = None,
        min_volume: float | None = None,
        min_price: float | None = None,
        min_market_cap: float | None = None,
    ) -> list[Quote]:
        from moomoo import RET_OK, AccumulateFilter, Market, SimpleFilter, SortDir, StockField

        acc = AccumulateFilter()
        acc.stock_field = StockField.CHANGE_RATE
        acc.filter_min = min_change_pct
        acc.is_no_filter = False
        acc.sort = SortDir.DESCEND
        acc.days = 1
        filters = [acc]
        if min_volume is not None:
            volume = AccumulateFilter()
            volume.stock_field = StockField.VOLUME
            volume.days = 1
            volume.filter_min = min_volume
            volume.is_no_filter = False
            filters.append(volume)
        if min_market_cap is not None or max_market_cap is not None:
            cap = SimpleFilter()
            cap.stock_field = StockField.MARKET_VAL
            if min_market_cap is not None:
                cap.filter_min = min_market_cap
            if max_market_cap is not None:
                cap.filter_max = max_market_cap
            cap.is_no_filter = False
            filters.append(cap)
        # Filter rows only include fields used as conditions. Ask for CUR_PRICE or
        # the sudden pool's min_price check drops every name (price is always None).
        price = SimpleFilter()
        price.stock_field = StockField.CUR_PRICE
        price.filter_min = float(min_price) if min_price is not None else 0.01
        price.is_no_filter = False
        filters.append(price)
        quotes: list[Quote] = []
        begin = 0
        saw_change = 0
        missing_volume = 0
        with self._lock:
            context = self._context()
            for _page in range(max_pages):
                ret, data = context.get_stock_filter(Market.US, filters, begin=begin, num=_PAGE_SIZE)
                if ret != RET_OK:
                    raise RuntimeError(f"Moomoo regular-session screen failed: {data}")
                last_page, all_count, rows = data
                if not rows:
                    break
                stop = False
                for item in rows:
                    change = _float(item.__dict__.get(("change_rate", 1)))
                    if change is None:
                        continue
                    if change <= min_change_pct:
                        stop = True
                        break
                    name = str(getattr(item, "stock_name", "") or "")
                    if is_test_name(name):
                        continue
                    symbol = bare_symbol(str(getattr(item, "stock_code", "") or ""))
                    if not symbol:
                        continue
                    saw_change += 1
                    volume = _float(item.__dict__.get(("volume", 1)))
                    if min_volume is not None:
                        if volume is None:
                            missing_volume += 1
                            continue
                        if volume <= min_volume:
                            continue
                    last = _float(item.__dict__.get("cur_price"))
                    if last is None:
                        last = _float(item.__dict__.get(("cur_price", 1)))
                    if min_price is not None and (last is None or last <= min_price):
                        continue
                    quotes.append(
                        Quote(
                            symbol=symbol,
                            company=name.strip() or None,
                            price=last,
                            change_pct=change,
                            volume=int(volume) if volume is not None else None,
                        )
                    )
                begin += len(rows)
                if stop or last_page or begin >= int(all_count):
                    break
        if min_volume is not None and saw_change and missing_volume == saw_change:
            raise RuntimeError("Moomoo regular-session screen returned no volume")
        listed = set(self._without_otc_sync([quote.symbol for quote in quotes]))
        return [quote for quote in quotes if quote.symbol in listed]

    async def regular_gainers(
        self,
        min_change_pct: float,
        max_pages: int = 15,
        max_market_cap: float | None = None,
        min_volume: float | None = None,
        min_price: float | None = None,
        min_market_cap: float | None = None,
    ) -> list[Quote]:
        import time

        cache_key = (
            min_change_pct,
            max_pages,
            max_market_cap,
            min_volume,
            min_price,
            min_market_cap,
        )
        now = time.monotonic()
        cached = self._regular_gainers_cache.get(cache_key)
        if cached is not None and now - cached[0] < 20:
            return list(cached[1])
        if now < self._filter_blocked_until:
            if cached is not None:
                return list(cached[1])
            raise RuntimeError(
                "Moomoo regular-session screen failed: Stock Screening by Conditions "
                "request failed due to high frequency. Maximum 10 times per 30 seconds."
            )
        if max_market_cap is None and min_market_cap is None:
            logger.info("Moomoo regular-session screen, gain > %.1f%%", min_change_pct)
        else:
            volume = "" if min_volume is None else f", volume > {min_volume:,.0f}"
            price = "" if min_price is None else f", price > {min_price:g}"
            if min_market_cap is None:
                cap_text = f", total cap <= {max_market_cap:.0f}"
            else:
                cap_text = (
                    f", total cap > {min_market_cap:.0f}"
                    + (f" and <= {max_market_cap:.0f}" if max_market_cap is not None else "")
                )
            logger.info(
                "Moomoo regular-session screen, gain > %.1f%%%s%s%s",
                min_change_pct,
                cap_text,
                volume,
                price,
            )
        try:
            found = await asyncio.to_thread(
                self._regular_gainers_sync,
                min_change_pct,
                max_pages,
                max_market_cap,
                min_volume,
                min_price,
                min_market_cap,
            )
        except RuntimeError as exc:
            if "high frequency" in str(exc).lower() or "too frequent" in str(exc).lower():
                self._filter_blocked_until = time.monotonic() + 15
            raise
        self._regular_gainers_cache[cache_key] = (now, found)
        logger.info("Moomoo regular-session names above threshold: %s", len(found))
        return list(found)

    def _smallcap_page_sync(
        self,
        begin: int,
        max_market_cap: float,
        min_volume: float | None,
        min_price: float | None = None,
        min_market_cap: float | None = None,
    ) -> tuple[list[Quote], int]:
        from moomoo import RET_OK, Market, SimpleFilter, StockField

        cap = SimpleFilter()
        cap.stock_field = StockField.MARKET_VAL
        if min_market_cap is not None:
            cap.filter_min = min_market_cap
        cap.filter_max = max_market_cap
        cap.is_no_filter = False
        price = SimpleFilter()
        price.stock_field = StockField.CUR_PRICE
        price.filter_min = 0 if min_price is None else min_price
        price.is_no_filter = False
        filters: list[Any] = [cap, price]
        if min_volume is not None:
            from moomoo import AccumulateFilter

            volume = AccumulateFilter()
            volume.stock_field = StockField.VOLUME
            volume.days = 1
            volume.filter_min = min_volume
            volume.is_no_filter = False
            filters.append(volume)
        with self._lock:
            ret, data = self._context().get_stock_filter(
                Market.US, filters, begin=begin, num=_PAGE_SIZE
            )
        if ret != RET_OK:
            raise RuntimeError(f"Moomoo last-hour screen failed: {data}")
        last_page, all_count, rows = data
        quotes: list[Quote] = []
        for item in rows or []:
            quote = quote_from_filter(item)
            if quote is not None:
                quotes.append(quote)
        next_begin = begin + len(rows or [])
        if not rows or last_page or next_begin >= int(all_count):
            next_begin = 0
        listed = set(self._without_otc_sync([quote.symbol for quote in quotes]))
        return [quote for quote in quotes if quote.symbol in listed], next_begin

    async def smallcap_page(
        self,
        begin: int,
        max_market_cap: float,
        min_volume: float | None = None,
        min_price: float | None = None,
        min_market_cap: float | None = None,
    ) -> tuple[list[Quote], int]:
        return await asyncio.to_thread(
            self._smallcap_page_sync,
            begin,
            max_market_cap,
            min_volume,
            min_price,
            min_market_cap,
        )
