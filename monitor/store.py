from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from monitor.models import Alert

_ET = ZoneInfo("America/New_York")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_iso_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON via temp file + replace so a crash can't truncate the live file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


class Store:
    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._state_path = data_dir / "state.json"
        self._alerts_path = data_dir / "alerts.jsonl"
        self._spikes_path = data_dir / "session_spikes.json"
        self._spikes: dict[str, Any] | None = None
        self._day_gains_path = data_dir / "day_gains.json"
        self._day_gains: dict[str, Any] | None = None
        self._peak_gains_path = data_dir / "peak_gains.json"
        self._peak_gains: dict[str, Any] | None = None
        self._peak_troughs_path = data_dir / "peak_troughs.json"
        self._peak_troughs: dict[str, Any] | None = None
        self._afterhours_peaks_path = data_dir / "afterhours_peaks.json"
        self._afterhours_peaks: dict[str, Any] | None = None
        self._premarket_peaks_path = data_dir / "premarket_peaks.json"
        self._premarket_peaks: dict[str, Any] | None = None
        self._overnight_peaks_path = data_dir / "overnight_peaks.json"
        self._overnight_peaks: dict[str, Any] | None = None
        self._new_highs_path = data_dir / "session_new_highs.json"
        self._new_highs: dict[str, Any] | None = None
        self._trend_watch_path = data_dir / "trend_watch.json"
        self._trend_watch: dict[str, Any] | None = None
        self._group_watch_baselines_path = data_dir / "group_watch_baselines.json"
        self._group_watch_baselines: dict[str, Any] | None = None
        data_dir.mkdir(parents=True, exist_ok=True)

    def load_state(self) -> dict[str, Any]:
        if not self._state_path.exists():
            return {
                "last_prices": {},
                "last_fired": {},
                "confirm_armed": {},
                "symbol_coalesce_alerts": {},
            }
        with self._state_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        payload.setdefault("last_prices", {})
        payload.setdefault("last_fired", {})
        payload.setdefault("confirm_armed", {})
        payload.setdefault("symbol_coalesce_alerts", {})
        return payload

    def save_state(self, state: dict[str, Any]) -> None:
        _atomic_write_json(self._state_path, state)

    def last_price(self, state: dict[str, Any], symbol: str) -> float | None:
        value = state.get("last_prices", {}).get(symbol.upper())
        return float(value) if value is not None else None

    def set_last_price(self, state: dict[str, Any], symbol: str, price: float | None) -> None:
        if price is None:
            return
        state.setdefault("last_prices", {})[symbol.upper()] = price

    def last_fired_at(self, state: dict[str, Any], rule_id: str) -> datetime | None:
        value = state.get("last_fired", {}).get(rule_id)
        if not value:
            return None
        return datetime.fromisoformat(value)

    def mark_fired(self, state: dict[str, Any], rule_id: str, when: datetime | None = None) -> None:
        stamp = when or _now()
        state.setdefault("last_fired", {})[rule_id] = stamp.isoformat()

    def claim_symbol_coalesce_alert(
        self,
        state: dict[str, Any],
        *,
        symbol: str,
        rule_id: str,
        window_seconds: int = 5,
        now: datetime | None = None,
    ) -> str | None:
        """Collapse near-simultaneous hits for one symbol into one notify.

        If this symbol was already notified within ``window_seconds``, return that
        claim's rule id (caller should skip deliver). Includes same rule/notify.
        """
        current = now or _now()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        claims = state.setdefault("symbol_coalesce_alerts", {})
        # Drop expired entries so state stays small.
        stale: list[str] = []
        for key, payload in list(claims.items()):
            if not isinstance(payload, dict):
                stale.append(key)
                continue
            raw = payload.get("at")
            if not raw:
                stale.append(key)
                continue
            try:
                stamped = datetime.fromisoformat(str(raw))
            except ValueError:
                stale.append(key)
                continue
            if stamped.tzinfo is None:
                stamped = stamped.replace(tzinfo=timezone.utc)
            if (current - stamped).total_seconds() >= window_seconds:
                stale.append(key)
        for key in stale:
            claims.pop(key, None)

        claim_key = symbol.strip().upper()
        existing = claims.get(claim_key)
        if isinstance(existing, dict):
            other = str(existing.get("rule_id") or "") or rule_id
            raw = existing.get("at")
            stamped = None
            if raw:
                try:
                    stamped = datetime.fromisoformat(str(raw))
                except ValueError:
                    stamped = None
            if stamped is not None and stamped.tzinfo is None:
                stamped = stamped.replace(tzinfo=timezone.utc)
            if stamped is not None and (current - stamped).total_seconds() < window_seconds:
                return other
        claims[claim_key] = {"rule_id": rule_id, "at": current.isoformat()}
        return None

    def in_cooldown(
        self,
        state: dict[str, Any],
        rule_id: str,
        cooldown_minutes: int,
        now: datetime | None = None,
    ) -> bool:
        if cooldown_minutes <= 0:
            return False
        last = self.last_fired_at(state, rule_id)
        if last is None:
            return False
        current = now or _now()
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        elapsed = (current - last).total_seconds()
        return elapsed < cooldown_minutes * 60

    def confirm_armed_at(self, state: dict[str, Any], key: str) -> datetime | None:
        value = state.get("confirm_armed", {}).get(key)
        if not value:
            return None
        seen = datetime.fromisoformat(value)
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        return seen

    def note_confirm_arm(
        self, state: dict[str, Any], key: str, when: datetime | None = None
    ) -> datetime:
        """First write wins — later calls return the original arm time."""
        existing = self.confirm_armed_at(state, key)
        if existing is not None:
            return existing
        stamp = when or _now()
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        state.setdefault("confirm_armed", {})[key] = stamp.isoformat()
        return stamp

    def note_spike(self, day: str, session: str, symbol: str, when: datetime) -> datetime:
        """Remember the first time a symbol's session gain exceeded the prior threshold."""
        spikes = self._load_spikes()
        session_row = spikes.setdefault(day, {}).setdefault(session, {})
        key = symbol.upper()
        existing = session_row.get(key)
        if existing:
            return datetime.fromisoformat(existing)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        session_row[key] = when.isoformat()
        keep = {day}
        if _is_iso_date(day):
            keep.add((date.fromisoformat(day) - timedelta(days=1)).isoformat())
        for stale in [item for item in spikes if item not in keep]:
            spikes.pop(stale, None)
        self._save_spikes(spikes)
        return when

    def spike_seen_at(self, day: str, session: str, symbol: str) -> datetime | None:
        spikes = self._load_spikes()
        raw = spikes.get(day, {}).get(session, {}).get(symbol.upper())
        if not raw:
            return None
        seen = datetime.fromisoformat(raw)
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        return seen

    def session_symbols(self, day: str, session: str) -> list[str]:
        row = self._load_spikes().get(day, {}).get(session, {})
        if not isinstance(row, dict):
            return []
        return sorted(symbol for symbol in row if isinstance(symbol, str))

    def note_day_gains(self, day: str, minimum: float, symbols: list[str]) -> list[str]:
        """Remember symbols whose regular-session gain exceeded `minimum` on `day`."""
        gains = self._load_day_gains()
        bucket = gains.setdefault(f"{minimum:g}", {})
        row = bucket.setdefault(day, [])
        if not isinstance(row, list):
            row = []
            bucket[day] = row
        have = {symbol for symbol in row if isinstance(symbol, str)}
        added: list[str] = []
        for symbol in symbols:
            key = symbol.upper()
            if key in have:
                continue
            row.append(key)
            have.add(key)
            added.append(key)
        if not added:
            return []
        self._prune_day_gains(gains, day)
        self._save_day_gains(gains)
        return added

    def replace_day_gains(self, day: str, minimum: float, symbols: list[str]) -> None:
        """Replace one day's names. A later check near the close drops names that faded."""
        gains = self._load_day_gains()
        bucket = gains.setdefault(f"{minimum:g}", {})
        row: list[str] = []
        have: set[str] = set()
        for symbol in symbols:
            key = symbol.upper()
            if key in have:
                continue
            row.append(key)
            have.add(key)
        bucket[day] = row
        self._prune_day_gains(gains, day)
        self._save_day_gains(gains)

    def _prune_day_gains(self, gains: dict[str, Any], day: str) -> None:
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for days in gains.values():
            if not isinstance(days, dict):
                continue
            for stale in [
                item
                for item in days
                if _is_iso_date(item) and date.fromisoformat(item) < cutoff
            ]:
                days.pop(stale, None)

    def day_gain_symbols(self, minimum: float, days: list[str]) -> list[str]:
        bucket = self._load_day_gains().get(f"{minimum:g}", {})
        if not isinstance(bucket, dict):
            return []
        found: set[str] = set()
        for day in days:
            row = bucket.get(day, [])
            if isinstance(row, list):
                found.update(symbol for symbol in row if isinstance(symbol, str))
        return sorted(found)

    def saw_day_gain(self, symbol: str, minimum: float, days: list[str]) -> bool:
        bucket = self._load_day_gains().get(f"{minimum:g}", {})
        if not isinstance(bucket, dict):
            return False
        key = symbol.upper()
        return any(isinstance(bucket.get(day), list) and key in bucket[day] for day in days)

    def note_peak_gain(self, day: str, symbol: str, change_pct: float) -> float:
        """Remember the highest regular-session change seen for `symbol` on `day`."""
        peaks = self._load_peak_gains()
        row = peaks.setdefault(day, {})
        if not isinstance(row, dict):
            row = {}
            peaks[day] = row
        key = symbol.upper()
        existing = row.get(key)
        if existing is not None:
            try:
                prior = float(existing)
            except (TypeError, ValueError):
                prior = float("-inf")
            if prior >= change_pct:
                return prior
        row[key] = change_pct
        self._prune_peak_gains(peaks, day)
        self._save_peak_gains(peaks)
        return change_pct

    def peak_gain(self, day: str, symbol: str) -> float | None:
        row = self._load_peak_gains().get(day, {})
        if not isinstance(row, dict):
            return None
        value = row.get(symbol.upper())
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def peak_gains(self, day: str) -> dict[str, float]:
        row = self._load_peak_gains().get(day, {})
        if not isinstance(row, dict):
            return {}
        out: dict[str, float] = {}
        for symbol, value in row.items():
            if not isinstance(symbol, str):
                continue
            try:
                out[symbol.upper()] = float(value)
            except (TypeError, ValueError):
                continue
        return out

    def _prune_peak_gains(self, peaks: dict[str, Any], day: str) -> None:
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for stale in [
            item
            for item in peaks
            if _is_iso_date(item) and date.fromisoformat(item) < cutoff
        ]:
            peaks.pop(stale, None)

    def _load_peak_gains(self) -> dict[str, Any]:
        if self._peak_gains is not None:
            return self._peak_gains
        if not self._peak_gains_path.exists():
            self._peak_gains = {}
            return self._peak_gains
        with self._peak_gains_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._peak_gains = payload if isinstance(payload, dict) else {}
        return self._peak_gains

    def _save_peak_gains(self, peaks: dict[str, Any]) -> None:
        self._peak_gains = peaks
        _atomic_write_json(self._peak_gains_path, peaks)

    def note_peak_trough(
        self,
        day: str,
        symbol: str,
        change_pct: float,
        *,
        session: str = "regular",
        when: datetime | None = None,
    ) -> tuple[float, float]:
        """Track session peak and the lowest gain seen after that peak.

        New highs reset the trough to the new peak and refresh ``peak_at``.
        Returns ``(peak, trough)``. ``session`` keeps 盘前/盘中/盘后/夜盘
        troughs from overwriting each other (regular keeps the bare symbol
        key for existing data).
        """
        rows = self._load_peak_troughs()
        day_row = rows.setdefault(day, {})
        if not isinstance(day_row, dict):
            day_row = {}
            rows[day] = day_row
        session_key = (session or "regular").strip() or "regular"
        key = (
            symbol.upper()
            if session_key == "regular"
            else f"{session_key}:{symbol.upper()}"
        )
        stamp = (when or _now()).astimezone(timezone.utc).isoformat()
        existing = day_row.get(key)
        peak = change_pct
        trough = change_pct
        peak_at = stamp
        if isinstance(existing, dict):
            try:
                peak = float(existing.get("peak"))
            except (TypeError, ValueError):
                peak = change_pct
            try:
                trough = float(existing.get("trough"))
            except (TypeError, ValueError):
                trough = peak
            prior_at = existing.get("peak_at")
            if change_pct > peak:
                peak = change_pct
                trough = change_pct
                peak_at = stamp
            else:
                trough = min(trough, change_pct)
                peak_at = str(prior_at) if prior_at else stamp
        day_row[key] = {"peak": peak, "trough": trough, "peak_at": peak_at}
        self._prune_peak_troughs(rows, day)
        self._save_peak_troughs(rows)
        return peak, trough

    def peak_trough(
        self, day: str, symbol: str, *, session: str = "regular"
    ) -> tuple[float, float] | None:
        row = self._load_peak_troughs().get(day, {})
        if not isinstance(row, dict):
            return None
        session_key = (session or "regular").strip() or "regular"
        key = (
            symbol.upper()
            if session_key == "regular"
            else f"{session_key}:{symbol.upper()}"
        )
        existing = row.get(key)
        if not isinstance(existing, dict):
            return None
        try:
            return float(existing["peak"]), float(existing["trough"])
        except (KeyError, TypeError, ValueError):
            return None

    def peak_at(
        self, day: str, symbol: str, *, session: str = "regular"
    ) -> datetime | None:
        """UTC time when the current session peak was last set."""
        row = self._load_peak_troughs().get(day, {})
        if not isinstance(row, dict):
            return None
        session_key = (session or "regular").strip() or "regular"
        key = (
            symbol.upper()
            if session_key == "regular"
            else f"{session_key}:{symbol.upper()}"
        )
        existing = row.get(key)
        if not isinstance(existing, dict):
            return None
        raw = existing.get("peak_at")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _prune_peak_troughs(self, rows: dict[str, Any], day: str) -> None:
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for stale in [
            item
            for item in rows
            if _is_iso_date(item) and date.fromisoformat(item) < cutoff
        ]:
            rows.pop(stale, None)

    def _load_peak_troughs(self) -> dict[str, Any]:
        if self._peak_troughs is not None:
            return self._peak_troughs
        if not self._peak_troughs_path.exists():
            self._peak_troughs = {}
            return self._peak_troughs
        with self._peak_troughs_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._peak_troughs = payload if isinstance(payload, dict) else {}
        return self._peak_troughs

    def _save_peak_troughs(self, rows: dict[str, Any]) -> None:
        self._peak_troughs = rows
        _atomic_write_json(self._peak_troughs_path, rows)

    def note_afterhours_peak(self, day: str, symbol: str, change_pct: float) -> float:
        """Remember the highest after-hours change seen for `symbol` on `day`."""
        peaks = self._load_afterhours_peaks()
        row = peaks.setdefault(day, {})
        if not isinstance(row, dict):
            row = {}
            peaks[day] = row
        key = symbol.upper()
        existing = row.get(key)
        if existing is not None:
            try:
                prior = float(existing)
            except (TypeError, ValueError):
                prior = float("-inf")
            if prior >= change_pct:
                return prior
        row[key] = change_pct
        self._prune_afterhours_peaks(peaks, day)
        self._save_afterhours_peaks(peaks)
        return change_pct

    def afterhours_peak(self, day: str, symbol: str) -> float | None:
        row = self._load_afterhours_peaks().get(day, {})
        if not isinstance(row, dict):
            return None
        value = row.get(symbol.upper())
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def afterhours_peaks(self, day: str) -> dict[str, float]:
        row = self._load_afterhours_peaks().get(day, {})
        if not isinstance(row, dict):
            return {}
        out: dict[str, float] = {}
        for symbol, value in row.items():
            if not isinstance(symbol, str):
                continue
            try:
                out[symbol.upper()] = float(value)
            except (TypeError, ValueError):
                continue
        return out

    def _prune_afterhours_peaks(self, peaks: dict[str, Any], day: str) -> None:
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for stale in [
            item
            for item in peaks
            if _is_iso_date(item) and date.fromisoformat(item) < cutoff
        ]:
            peaks.pop(stale, None)

    def _load_afterhours_peaks(self) -> dict[str, Any]:
        if self._afterhours_peaks is not None:
            return self._afterhours_peaks
        if not self._afterhours_peaks_path.exists():
            self._afterhours_peaks = {}
            return self._afterhours_peaks
        with self._afterhours_peaks_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._afterhours_peaks = payload if isinstance(payload, dict) else {}
        return self._afterhours_peaks

    def _save_afterhours_peaks(self, peaks: dict[str, Any]) -> None:
        self._afterhours_peaks = peaks
        _atomic_write_json(self._afterhours_peaks_path, peaks)

    def note_premarket_peak(self, day: str, symbol: str, change_pct: float) -> float:
        """Remember the highest pre-market change seen for `symbol` on `day`."""
        peaks = self._load_premarket_peaks()
        row = peaks.setdefault(day, {})
        if not isinstance(row, dict):
            row = {}
            peaks[day] = row
        key = symbol.upper()
        existing = row.get(key)
        if existing is not None:
            try:
                prior = float(existing)
            except (TypeError, ValueError):
                prior = float("-inf")
            if prior >= change_pct:
                return prior
        row[key] = change_pct
        self._prune_premarket_peaks(peaks, day)
        self._save_premarket_peaks(peaks)
        return change_pct

    def premarket_peaks(self, day: str) -> dict[str, float]:
        row = self._load_premarket_peaks().get(day, {})
        if not isinstance(row, dict):
            return {}
        out: dict[str, float] = {}
        for symbol, value in row.items():
            if not isinstance(symbol, str):
                continue
            try:
                out[symbol.upper()] = float(value)
            except (TypeError, ValueError):
                continue
        return out

    def _prune_premarket_peaks(self, peaks: dict[str, Any], day: str) -> None:
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for stale in [
            item
            for item in peaks
            if _is_iso_date(item) and date.fromisoformat(item) < cutoff
        ]:
            peaks.pop(stale, None)

    def _load_premarket_peaks(self) -> dict[str, Any]:
        if self._premarket_peaks is not None:
            return self._premarket_peaks
        if not self._premarket_peaks_path.exists():
            self._premarket_peaks = {}
            return self._premarket_peaks
        with self._premarket_peaks_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._premarket_peaks = payload if isinstance(payload, dict) else {}
        return self._premarket_peaks

    def _save_premarket_peaks(self, peaks: dict[str, Any]) -> None:
        self._premarket_peaks = peaks
        _atomic_write_json(self._premarket_peaks_path, peaks)

    def note_overnight_peak(self, day: str, symbol: str, change_pct: float) -> float:
        """Remember the highest overnight change for ``symbol`` on overnight-open ``day``."""
        peaks = self._load_overnight_peaks()
        row = peaks.setdefault(day, {})
        if not isinstance(row, dict):
            row = {}
            peaks[day] = row
        key = symbol.upper()
        existing = row.get(key)
        if existing is not None:
            try:
                prior = float(existing)
            except (TypeError, ValueError):
                prior = float("-inf")
            if prior >= change_pct:
                return prior
        row[key] = change_pct
        self._prune_overnight_peaks(peaks, day)
        self._save_overnight_peaks(peaks)
        return change_pct

    def overnight_peaks(self, day: str) -> dict[str, float]:
        row = self._load_overnight_peaks().get(day, {})
        if not isinstance(row, dict):
            return {}
        out: dict[str, float] = {}
        for symbol, value in row.items():
            if not isinstance(symbol, str):
                continue
            try:
                out[symbol.upper()] = float(value)
            except (TypeError, ValueError):
                continue
        return out

    def _prune_overnight_peaks(self, peaks: dict[str, Any], day: str) -> None:
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for stale in [
            item
            for item in peaks
            if _is_iso_date(item) and date.fromisoformat(item) < cutoff
        ]:
            peaks.pop(stale, None)

    def _load_overnight_peaks(self) -> dict[str, Any]:
        if self._overnight_peaks is not None:
            return self._overnight_peaks
        if not self._overnight_peaks_path.exists():
            self._overnight_peaks = {}
            return self._overnight_peaks
        with self._overnight_peaks_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._overnight_peaks = payload if isinstance(payload, dict) else {}
        return self._overnight_peaks

    def _save_overnight_peaks(self, peaks: dict[str, Any]) -> None:
        self._overnight_peaks = peaks
        _atomic_write_json(self._overnight_peaks_path, peaks)

    def new_high_watch(
        self, day: str, rule_id: str, symbol: str
    ) -> tuple[datetime, float] | None:
        """First time above the entry threshold, and the highest gain seen since."""
        row = self._load_new_highs().get(day, {}).get(rule_id, {}).get(symbol.upper())
        if not isinstance(row, dict):
            return None
        raw_at = row.get("first_at")
        raw_peak = row.get("peak")
        if not raw_at or raw_peak is None:
            return None
        try:
            peak = float(raw_peak)
        except (TypeError, ValueError):
            return None
        seen = datetime.fromisoformat(str(raw_at))
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        return seen, peak

    def note_new_high_watch(
        self,
        day: str,
        rule_id: str,
        symbol: str,
        change_pct: float,
        when: datetime,
    ) -> tuple[datetime, float]:
        """Start watching a name the first time it clears the entry threshold."""
        highs = self._load_new_highs()
        rule_row = highs.setdefault(day, {}).setdefault(rule_id, {})
        key = symbol.upper()
        existing = rule_row.get(key)
        if isinstance(existing, dict) and existing.get("first_at") is not None:
            watched = self.new_high_watch(day, rule_id, key)
            if watched is not None:
                return watched
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        rule_row[key] = {"first_at": when.isoformat(), "peak": float(change_pct)}
        self._prune_new_highs(highs, day)
        self._save_new_highs(highs)
        return when, float(change_pct)

    def raise_new_high_peak(
        self, day: str, rule_id: str, symbol: str, change_pct: float
    ) -> float | None:
        """Raise the watched peak when `change_pct` is higher. Returns the previous peak."""
        highs = self._load_new_highs()
        rule_row = highs.setdefault(day, {}).setdefault(rule_id, {})
        key = symbol.upper()
        existing = rule_row.get(key)
        if not isinstance(existing, dict):
            return None
        try:
            prior = float(existing.get("peak"))
        except (TypeError, ValueError):
            return None
        if change_pct <= prior:
            return prior
        existing["peak"] = float(change_pct)
        rule_row[key] = existing
        self._save_new_highs(highs)
        return prior

    def _prune_new_highs(self, highs: dict[str, Any], day: str) -> None:
        keep = {day}
        if _is_iso_date(day):
            keep.add((date.fromisoformat(day) - timedelta(days=1)).isoformat())
        for stale in [item for item in highs if item not in keep]:
            highs.pop(stale, None)

    def _load_new_highs(self) -> dict[str, Any]:
        if self._new_highs is not None:
            return self._new_highs
        if not self._new_highs_path.exists():
            self._new_highs = {}
            return self._new_highs
        with self._new_highs_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._new_highs = payload if isinstance(payload, dict) else {}
        return self._new_highs

    def _save_new_highs(self, highs: dict[str, Any]) -> None:
        self._new_highs = highs
        _atomic_write_json(self._new_highs_path, highs)

    def replace_trend_watch(self, rule_id: str, day: str, rows: list[dict[str, Any]]) -> None:
        """Replace today's trend names. A later check near the close drops names that faded."""
        watch = self._load_trend_watch()
        rule_row = watch.setdefault(rule_id, {})
        rule_row[day] = rows
        cutoff = date.fromisoformat(day) - timedelta(days=21)
        for days in watch.values():
            if not isinstance(days, dict):
                continue
            for stale in [
                item
                for item in days
                if _is_iso_date(item) and date.fromisoformat(item) < cutoff
            ]:
                days.pop(stale, None)
        self._save_trend_watch(watch)

    def trend_watch(self, rule_id: str, day: str) -> list[dict[str, Any]]:
        row = self._load_trend_watch().get(rule_id, {}).get(day, [])
        if not isinstance(row, list):
            return []
        return [item for item in row if isinstance(item, dict) and item.get("symbol")]

    def _load_trend_watch(self) -> dict[str, Any]:
        if self._trend_watch is not None:
            return self._trend_watch
        if not self._trend_watch_path.exists():
            self._trend_watch = {}
            return self._trend_watch
        with self._trend_watch_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._trend_watch = payload if isinstance(payload, dict) else {}
        return self._trend_watch

    def _save_trend_watch(self, watch: dict[str, Any]) -> None:
        self._trend_watch = watch
        _atomic_write_json(self._trend_watch_path, watch)

    def _load_day_gains(self) -> dict[str, Any]:
        if self._day_gains is not None:
            return self._day_gains
        if not self._day_gains_path.exists():
            self._day_gains = {}
            return self._day_gains
        with self._day_gains_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._day_gains = payload if isinstance(payload, dict) else {}
        return self._day_gains

    def _save_day_gains(self, gains: dict[str, Any]) -> None:
        self._day_gains = gains
        _atomic_write_json(self._day_gains_path, gains)

    def _load_spikes(self) -> dict[str, Any]:
        if self._spikes is not None:
            return self._spikes
        if not self._spikes_path.exists():
            self._spikes = {}
            return self._spikes
        with self._spikes_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self._spikes = payload if isinstance(payload, dict) else {}
        return self._spikes

    def _save_spikes(self, spikes: dict[str, Any]) -> None:
        self._spikes = spikes
        _atomic_write_json(self._spikes_path, spikes)

    def append_alert(self, alert: Alert) -> None:
        with self._alerts_path.open("a", encoding="utf-8") as handle:
            handle.write(alert.model_dump_json() + "\n")

    def symbol_alerts_in_session(self, symbol: str, session: str, day: date) -> list[Alert]:
        """Alerts for ``symbol`` in one ET session window (盘前/盘中/盘后) on ``day``.

        Oldest first. Count resets each session, not across the whole day.
        """
        from monitor.session import et_session_name

        if not self._alerts_path.exists() or not session:
            return []
        wanted = symbol.strip().upper()
        found: list[Alert] = []
        for line in self._alerts_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            alert = Alert.model_validate_json(line)
            if alert.symbol.upper() != wanted:
                continue
            fired = alert.fired_at
            if fired.tzinfo is None:
                fired = fired.replace(tzinfo=timezone.utc)
            local = fired.astimezone(_ET)
            if local.date() != day:
                continue
            if et_session_name(local) != session:
                continue
            found.append(alert)
        found.sort(key=lambda item: item.fired_at)
        return found

    def recent_alerts(self, limit: int = 50) -> list[Alert]:
        if not self._alerts_path.exists():
            return []
        lines = self._alerts_path.read_text(encoding="utf-8").splitlines()
        alerts: list[Alert] = []
        for line in lines[-limit:]:
            if line.strip():
                alerts.append(Alert.model_validate_json(line))
        return list(reversed(alerts))

    def new_alert(
        self,
        *,
        rule_id: str,
        rule_name: str,
        symbol: str,
        message: str,
        price: float | None,
        change_pct: float | None,
        label: str | None = None,
        notify: str | None = None,
    ) -> Alert:
        return Alert(
            id=str(uuid4()),
            rule_id=rule_id,
            rule_name=rule_name,
            label=label,
            notify=notify,
            symbol=symbol,
            message=message,
            price=price,
            change_pct=change_pct,
            fired_at=_now(),
        )

    def _load_group_watch_baselines(self) -> dict[str, Any]:
        if self._group_watch_baselines is None:
            if self._group_watch_baselines_path.exists():
                try:
                    self._group_watch_baselines = json.loads(
                        self._group_watch_baselines_path.read_text(encoding="utf-8")
                    )
                except (OSError, ValueError):
                    self._group_watch_baselines = {}
            else:
                self._group_watch_baselines = {}
        return self._group_watch_baselines

    def _save_group_watch_baselines(self) -> None:
        payload = self._load_group_watch_baselines()
        _atomic_write_json(self._group_watch_baselines_path, payload)

    def roll_group_watch_day(self, group: str, day: str) -> bool:
        """Wipe baselines for ``group`` once per ET ``day``. Returns True if wiped."""
        group_key = group.strip()
        day_key = day.strip()
        if not group_key or not day_key:
            return False
        groups = self._load_group_watch_baselines()
        meta = groups.get("_days")
        if not isinstance(meta, dict):
            meta = {}
            groups["_days"] = meta
        if meta.get(group_key) == day_key:
            return False
        if group_key in groups:
            groups[group_key] = {}
        meta[group_key] = day_key
        self._save_group_watch_baselines()
        return True

    def group_watch_baseline_price(
        self, group: str, symbol: str, *, session: str | None = None
    ) -> float | None:
        """Baseline price for a symbol; optional session must match first-seen session."""
        groups = self._load_group_watch_baselines()
        entry = (groups.get(group.strip()) or {}).get(symbol.strip().upper())
        if not isinstance(entry, dict):
            return None
        if session is not None:
            entry_session = str(entry.get("session") or "盘中").strip()
            if entry_session != session.strip():
                return None
        price = entry.get("baseline_price")
        try:
            value = float(price)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def sync_group_watch_baselines(
        self,
        group: str,
        members: list[str],
        prices: dict[str, float],
        *,
        session: str,
        when: datetime | None = None,
    ) -> dict[str, float]:
        """Add baselines for new members, drop removed ones, keep existing.

        Each baseline is tagged with the session when the symbol was first seen
        (盘中 / 盘后). Monitoring only returns baselines for that same session —
        a 盘中 add is never watched in 盘后, and vice versa. Removing then
        re-adding resets the baseline and session. New members need a positive
        price in ``prices``; otherwise they wait until a later poll.
        """
        stamp = when or _now()
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        session_key = session.strip()
        if not session_key:
            raise ValueError("session is required")
        group_key = group.strip()
        want = {
            symbol.strip().upper()
            for symbol in members
            if symbol and str(symbol).strip()
        }
        groups = self._load_group_watch_baselines()
        current = groups.setdefault(group_key, {})
        if not isinstance(current, dict):
            current = {}
            groups[group_key] = current
        changed = False
        for symbol in list(current):
            if symbol not in want:
                del current[symbol]
                changed = True
            else:
                # Legacy rows (before session tagging) default to 盘中.
                entry = current.get(symbol)
                if isinstance(entry, dict) and not entry.get("session"):
                    entry["session"] = "盘中"
                    changed = True
        for symbol in want:
            if symbol in current:
                continue
            price = prices.get(symbol)
            if price is None or price <= 0:
                continue
            current[symbol] = {
                "baseline_price": float(price),
                "first_seen_at": stamp.isoformat(),
                "session": session_key,
            }
            changed = True
        if changed:
            self._save_group_watch_baselines()
        out: dict[str, float] = {}
        for symbol in want:
            entry = current.get(symbol)
            if not isinstance(entry, dict):
                continue
            entry_session = str(entry.get("session") or "盘中").strip()
            if entry_session != session_key:
                continue
            try:
                value = float(entry.get("baseline_price"))
            except (TypeError, ValueError):
                continue
            if value > 0:
                out[symbol] = value
        return out
