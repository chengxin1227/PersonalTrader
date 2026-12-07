from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
import xml.etree.ElementTree as ET

import httpx
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA

from monitor.config import Settings

logger = logging.getLogger(__name__)

_AUTH_URL = "https://auth.10jqka.com.cn/verify2"
_COOKIE_URL = "https://upass.10jqka.com.cn/docookie2.php"
_QUERY_URL = "https://ugc.10jqka.com.cn/optdata/selfstock/open/api/v1/query"
_MODIFY_URL = "https://t.10jqka.com.cn/newcircle/group/modifySelfStock/"
_GROUP_URL = "https://ugc.10jqka.com.cn/optdata/selfgroup/open/api"
_LOGIN_AGENT = "同花顺/7.0.10 CFNetwork/1333.0.4 Darwin/21.5.0".encode("utf-8")
_API_AGENT = "hevo"
_GROUP_AGENT = "Hexin_Gphone/11.28.03 (Royal Flush) okhttp/3.14.9"
_SESSION_SECONDS = 12 * 60 * 60
# Most common US market id in our cache when 自选 add/del cannot resolve a code.
_DEFAULT_US_MARKET = "186"
# Session keys → 今日盘前/盘中/盘后分组 (disabled: do not create, sync-keep, or write).
# Singles go to rule groups + 今日自选 (cleared once per ET day). 我的自选 is unused.
_SESSION_WATCHLIST_ENABLED = False
_SESSION_WATCHLIST_GROUP = {
    "盘前": "今日盘前分组",
    "盘中": "今日盘中分组",
    "盘后": "今日盘后分组",
    "夜盘": "今日夜盘分组",
}
_SESSION_WATCHLIST_GROUPS = tuple(_SESSION_WATCHLIST_GROUP.values())
# Shared rule groups: when the next session starts, drop names tagged for the previous one.
_PREVIOUS_WATCHLIST_SESSION = {
    "盘前": "夜盘",
    "盘中": "盘前",
    "盘后": "盘中",
    "夜盘": "盘后",
}
_DEFAULT_IMPORTANT_GROUP = "今日自选"
_DEFAULT_LATE_GROUP = "我的自选"


def _session_watchlist_group(session: str) -> str:
    """Map 盘前/盘中/盘后 → 今日盘前/盘中/盘后分组."""
    cleaned = (session or "").strip()
    return _SESSION_WATCHLIST_GROUP.get(cleaned, _SESSION_WATCHLIST_GROUP["盘中"])


def previous_watchlist_session(session: str) -> str | None:
    """Session whose shared-rule-group tags should clear when ``session`` begins."""
    return _PREVIOUS_WATCHLIST_SESSION.get((session or "").strip())


def summary_group_order(
    existing: list[str], symbols: list[str], *, bump: bool
) -> list[str]:
    """Order for 今日自选 / 今日盘x分组 after adding ``symbols``.

    ``bump=True``: alert order — put ``symbols`` (deduped, including repeats) at the
    front and keep the rest in place. ``bump=False``: append only missing names.
    """
    leading: list[str] = []
    seen: set[str] = set()
    for symbol in symbols:
        key = symbol.strip().upper()
        if not key or key in seen:
            continue
        seen.add(key)
        leading.append(key)
    if bump:
        rest = [code for code in existing if code not in seen]
        return leading + rest
    existing_set = set(existing)
    new_only = [code for code in leading if code not in existing_set]
    return list(existing) + new_only


class TonghuashunError(RuntimeError):
    pass


def parse_selfstock(raw: str) -> list[tuple[str, str]]:
    """'AAPL|600519,185|17' -> [('AAPL', '185'), ('600519', '17')]."""
    if not raw:
        return []
    comma = raw.rfind(",")
    if comma < 0:
        return []
    codes = [code for code in raw[:comma].split("|") if code]
    markets = [market for market in raw[comma + 1 :].split("|") if market]
    return [(code, markets[index] if index < len(markets) else "") for index, code in enumerate(codes)]


def format_selfstock(rows: list[tuple[str, str]]) -> str:
    return "|".join(code for code, _ in rows) + "," + "|".join(market for _, market in rows)


def _xml_item(text: str, action: str) -> ET.Element:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise TonghuashunError(f"同花顺{action}响应无法解析") from exc
    ret = root.find("ret")
    if ret is None or str(ret.attrib.get("code")) != "0":
        message = ret.attrib.get("msg") if ret is not None else ""
        raise TonghuashunError(f"同花顺{action}失败: {message or '未知错误'}")
    item = root.find("item")
    if item is None:
        raise TonghuashunError(f"同花顺{action}响应缺少内容")
    return item


def _encrypt(pubkey: str, value: str) -> str:
    # 同花顺 sends the PEM on one line, with spaces where the line breaks belong.
    body = pubkey.replace("-----BEGIN PUBLIC KEY-----", "").replace("-----END PUBLIC KEY-----", "")
    cipher = PKCS1_v1_5.new(RSA.import_key(base64.b64decode("".join(body.split()))))
    return base64.b64encode(cipher.encrypt(value.encode("utf-8"))).decode("ascii")


class TonghuashunClient:
    """Adds alerted names to a rule group, 今日盘x分组, and 今日自选 (singles)."""

    def __init__(self, settings: Settings) -> None:
        self._username = settings.ths_username
        self._password = settings.ths_password
        self._session_path = settings.data_dir / "ths_session.json"
        self._markets_path = settings.data_dir / "ths_markets.json"
        self._cookies: dict[str, str] | None = None
        self._saved_at = 0.0
        self._days_path = settings.data_dir / "ths_group_days.json"
        self._managed_groups_path = settings.data_dir / "ths_managed_groups.json"
        self._watchlist_sessions_path = settings.data_dir / "ths_watchlist_sessions.json"
        self._important_sessions_path = settings.data_dir / "ths_important_watchlist_sessions.json"
        self._late_sessions_path = settings.data_dir / "ths_late_watchlist_sessions.json"
        self._rule_group_sessions_path = settings.data_dir / "ths_rule_group_sessions.json"
        self._lock = threading.Lock()
        self._markets: dict[str, str] | None = None
        self._days: dict[str, str] | None = None
        self._managed_groups: set[str] | None = None
        self._watchlist_sessions: dict[str, str] | None = None
        self._important_sessions: dict[str, str] | None = None
        self._late_sessions: dict[str, str] | None = None
        self._rule_group_sessions: dict[str, dict[str, str]] | None = None
        self._important_group = _DEFAULT_IMPORTANT_GROUP
        self._late_group = _DEFAULT_LATE_GROUP
        # Reuse one Client so singles don't pay a fresh TLS handshake each write.
        self._http: httpx.Client | None = None

    @property
    def configured(self) -> bool:
        return bool(self._username and self._password)

    def _http_client(self) -> httpx.Client:
        if self._http is None or self._http.is_closed:
            # connect separate from read: handshake is what singles were dying on.
            self._http = httpx.Client(
                timeout=httpx.Timeout(120.0, connect=120.0),
                follow_redirects=True,
                trust_env=False,
            )
        return self._http

    def _reset_http_client(self) -> None:
        client = self._http
        self._http = None
        if client is not None and not client.is_closed:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def set_important_group(self, name: str) -> None:
        cleaned = (name or "").strip() or _DEFAULT_IMPORTANT_GROUP
        self._important_group = cleaned

    def set_late_group(self, name: str) -> None:
        cleaned = (name or "").strip() or _DEFAULT_LATE_GROUP
        self._late_group = cleaned

    @property
    def important_group(self) -> str:
        return self._important_group

    @property
    def late_group(self) -> str:
        return self._late_group

    def _load_session(self) -> None:
        if self._cookies is not None or not self._session_path.exists():
            return
        try:
            payload = json.loads(self._session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        cookies = payload.get("cookies")
        saved_at = float(payload.get("saved_at") or 0)
        if isinstance(cookies, dict) and cookies and time.time() - saved_at < _SESSION_SECONDS:
            self._cookies = {str(key): str(value) for key, value in cookies.items()}
            self._saved_at = saved_at

    def _save_session(self) -> None:
        self._session_path.parent.mkdir(parents=True, exist_ok=True)
        self._session_path.write_text(
            json.dumps({"cookies": self._cookies, "saved_at": self._saved_at}), encoding="utf-8"
        )
        self._session_path.chmod(0o600)

    def _login(self, http: httpx.Client) -> None:
        headers = {"User-Agent": _LOGIN_AGENT}
        key = _xml_item(
            http.get(_AUTH_URL, params={"reqtype": "do_rsa", "type": "get_pubkey"}, headers=headers).text,
            "取登录密钥",
        )
        pubkey = key.attrib.get("pubkey") or ""
        rsa_version = key.attrib.get("rsa_version") or "default_5"
        if not pubkey:
            raise TonghuashunError("同花顺取登录密钥失败")
        login = _xml_item(
            http.get(
                _AUTH_URL,
                params={
                    "account": _encrypt(pubkey, self._username),
                    "passwd": _encrypt(pubkey, self._password),
                    "msg": "1",
                    "reqtype": "unified_login",
                    "rsa_version": rsa_version,
                    "ta_appid": "2022021114090152",
                },
                headers=headers,
            ).text,
            "登录",
        )
        userid = login.attrib.get("userid") or ""
        sessionid = login.attrib.get("sessionid") or ""
        if not userid or not sessionid:
            raise TonghuashunError("同花顺登录没有返回会话")
        verify = _xml_item(
            http.get(
                _AUTH_URL,
                params={
                    "reqtype": "mainverify",
                    "userid": userid,
                    "sessionid": sessionid,
                    "qsid": "8003",
                    "product": "S01",
                    "version": "11.4.1.3",
                    "imei": "ZjI6MDY6NGE6NzI6MjQ6NTA=",
                    "sdsn": "",
                    "rsa_version": login.attrib.get("rsa_version") or rsa_version,
                    "nohqlist": "0",
                    "securities": "%E5%90%8C%E8%8A%B1%E9%A1%BA%E8%BF%9C%E8%88%AA%E7%89%88",
                },
                headers=headers,
            ).text,
            "验证",
        )
        passport = dict(
            chunk.split("=", 1) for chunk in (verify.attrib.get("passport") or "").split("|") if "=" in chunk
        )
        signvalid = passport.get("signvalid", "").strip()
        if not signvalid:
            raise TonghuashunError("同花顺验证没有返回签名")
        response = http.get(
            _COOKIE_URL,
            params={"userid": userid, "sessionid": sessionid, "signvalid": signvalid},
            headers=headers,
        )
        response.raise_for_status()
        cookies = dict(response.cookies.items())
        if not cookies:
            raise TonghuashunError("同花顺登录没有返回 Cookie")
        cookies.setdefault("userid", userid)
        self._cookies = cookies
        self._saved_at = time.time()
        self._save_session()
        logger.info("同花顺 logged in")

    def _api_headers(self) -> dict[str, str]:
        headers = {"User-Agent": _API_AGENT}
        userid = (self._cookies or {}).get("userid")
        if userid:
            headers["userid"] = userid
        return headers

    def _query(self, http: httpx.Client) -> tuple[str, list[tuple[str, str]]]:
        response = http.get(
            _QUERY_URL,
            params={"support_all": "0", "from": "thspc_hevo"},
            headers=self._api_headers(),
            cookies=self._cookies,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("status_code") != 0:
            raise TonghuashunError(f"同花顺读自选失败: {payload.get('status_msg') or '未知错误'}")
        data = payload.get("data") or {}
        return str(data.get("version", "")), parse_selfstock(str(data.get("selfstock") or ""))

    def _modify(self, http: httpx.Client, op: str, symbol: str) -> None:
        # 同花顺 resolves the market from the code, e.g. KO lands on NYSE (169).
        response = http.get(
            _MODIFY_URL,
            params={"op": op, "stockcode": symbol},
            headers={"User-Agent": _API_AGENT},
            cookies=self._cookies,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("errorCode") != 0:
            raise TonghuashunError(f"同花顺加自选失败: {payload.get('errorMsg') or '未知错误'}")

    def _with_session(self, work):
        # Full group arrange can take 40–60s on a slow link; keep headroom.
        # Retry transport/timeouts: slow NZ→同花顺 links often fail the first handshake.
        with self._lock:
            last_exc: Exception | None = None
            for attempt in range(3):
                http = self._http_client()
                self._load_session()
                if self._cookies is None:
                    try:
                        self._login(http)
                    except (httpx.TimeoutException, httpx.TransportError) as exc:
                        last_exc = exc
                        self._reset_http_client()
                        if attempt < 2:
                            time.sleep(1.5 * (attempt + 1))
                            continue
                        raise
                try:
                    return work(http)
                except (TonghuashunError, httpx.HTTPStatusError):
                    # Expired sessions fail as a business error; log in again once.
                    self._cookies = None
                    self._login(http)
                    return work(http)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    logger.warning(
                        "同花顺 transport attempt %s/3 failed: %s", attempt + 1, exc
                    )
                    self._reset_http_client()
                    if attempt < 2:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise
            assert last_exc is not None
            raise last_exc

    def _known_markets(self) -> dict[str, str]:
        if self._markets is None:
            try:
                self._markets = json.loads(self._markets_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._markets = {}
        return self._markets

    def _market(self, http: httpx.Client, symbol: str) -> str:
        """同花顺 market id. Group writes need it, and it does not follow the exchange."""
        known = self._known_markets()
        if symbol in known:
            return known[symbol]
        _version, items = self._query(http)
        market = next((m for code, m in items if code.upper() == symbol), "")
        if not market:
            # Only the default 自选股 list resolves a bare code. Add, read id, then remove.
            # When modify is blocked (errorMsg 修改失败), fall back to the common US id so
            # board refreshes still write instead of failing the whole group every few minutes.
            try:
                self._modify(http, "add", symbol)
                _version, items = self._query(http)
                market = next((m for code, m in items if code.upper() == symbol), "")
                try:
                    self._modify(http, "del", symbol)
                except TonghuashunError:
                    pass
            except TonghuashunError as exc:
                logger.warning("同花顺 market lookup via 自选 failed for %s: %s", symbol, exc)
                market = ""
        if not market:
            # 186 is the most common US code in our cache (NASDAQ-heavy); wrong id still
            # usually displays, while aborting the board rewrite spam-alerts every slot.
            market = _DEFAULT_US_MARKET
            logger.warning(
                "同花顺 using fallback market %s for %s", market, symbol
            )
        known[symbol] = market
        self._markets_path.write_text(json.dumps(known, indent=2, sort_keys=True), encoding="utf-8")
        return market

    def _session_tags(self, *, important: bool, late: bool = False) -> dict[str, str]:
        if late:
            if self._late_sessions is None:
                self._late_sessions = self._load_session_tags(self._late_sessions_path)
            return self._late_sessions
        if important:
            if self._important_sessions is None:
                self._important_sessions = self._load_session_tags(self._important_sessions_path)
            return self._important_sessions
        if self._watchlist_sessions is None:
            self._watchlist_sessions = self._load_session_tags(self._watchlist_sessions_path)
        return self._watchlist_sessions

    def _load_session_tags(self, path) -> dict[str, str]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return {
                str(symbol).upper(): str(session)
                for symbol, session in raw.items()
                if symbol and session
            }
        except (OSError, ValueError, AttributeError):
            return {}

    def _save_session_tags(self, *, important: bool, late: bool = False) -> None:
        tags = self._session_tags(important=important, late=late)
        if late:
            path = self._late_sessions_path
        elif important:
            path = self._important_sessions_path
        else:
            path = self._watchlist_sessions_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(tags, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def _rule_group_tags(self) -> dict[str, dict[str, str]]:
        if self._rule_group_sessions is None:
            try:
                raw = json.loads(self._rule_group_sessions_path.read_text(encoding="utf-8"))
                parsed: dict[str, dict[str, str]] = {}
                if isinstance(raw, dict):
                    for group, tags in raw.items():
                        if not group or not isinstance(tags, dict):
                            continue
                        parsed[str(group)] = {
                            str(symbol).upper(): str(session)
                            for symbol, session in tags.items()
                            if symbol and session
                        }
                self._rule_group_sessions = parsed
            except (OSError, ValueError, AttributeError):
                self._rule_group_sessions = {}
        return self._rule_group_sessions

    def _save_rule_group_tags(self) -> None:
        tags = self._rule_group_tags()
        self._rule_group_sessions_path.parent.mkdir(parents=True, exist_ok=True)
        self._rule_group_sessions_path.write_text(
            json.dumps(tags, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def _tag_rule_group_symbols(
        self, group_name: str, symbols: list[str], session: str, members: list[str] | None = None
    ) -> None:
        """Remember which session added each symbol in a (possibly shared) rule group."""
        session_key = (session or "").strip()
        if session_key not in _SESSION_WATCHLIST_GROUP:
            session_key = "盘中"
        group_tags = self._rule_group_tags().setdefault(group_name, {})
        for symbol in symbols:
            key = symbol.strip().upper()
            if key:
                group_tags[key] = session_key
        if members is not None:
            keep = {symbol.strip().upper() for symbol in members if symbol and str(symbol).strip()}
            for symbol in list(group_tags):
                if symbol not in keep:
                    del group_tags[symbol]
        if not group_tags:
            self._rule_group_tags().pop(group_name, None)
        self._save_rule_group_tags()

    def _clear_rule_group_tags(self, group_name: str) -> None:
        tags = self._rule_group_tags()
        if group_name in tags:
            del tags[group_name]
            self._save_rule_group_tags()

    def _dedupe_symbols(self, symbols: list[str]) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()
        for symbol in symbols:
            key = symbol.strip().upper()
            if not key or key in seen:
                continue
            seen.add(key)
            ordered.append(key)
        return ordered

    def _replace_summary_group(
        self,
        http: httpx.Client,
        group_name: str,
        symbols: list[str],
        session: str,
        *,
        important: bool,
    ) -> None:
        """Empty a summary group and write ``symbols`` in the given high→low order."""
        ordered = self._dedupe_symbols(symbols)
        group_id, rows = self._group(http, group_name)
        known = self._known_markets()
        for code, market in rows:
            known.setdefault(code.upper(), market)
        for symbol in ordered:
            if symbol not in known:
                self._market(http, symbol)
        tags = self._session_tags(important=important)
        if important:
            for symbol in list(tags):
                del tags[symbol]
        else:
            for symbol in list(tags):
                if tags.get(symbol) == session:
                    del tags[symbol]
        for symbol in ordered:
            tags[symbol] = session
        self._save_session_tags(important=important)
        existing = [code.upper() for code, _ in rows]
        if existing == ordered:
            return
        self._write(http, "/content/v1/delete", group_id, rows)
        if ordered:
            self._write(
                http, "/content/v1/add", group_id, [(code, known[code]) for code in ordered]
            )
        logger.info(
            "同花顺 %s: %s",
            group_name,
            ", ".join(ordered) if ordered else "(empty)",
        )

    def _ensure_summary_group(
        self,
        http: httpx.Client,
        group_name: str,
        symbols: list[str],
        session: str,
        *,
        important: bool,
        late: bool = False,
        bump: bool = True,
    ) -> None:
        """Keep alerted names in 今日自选 or 今日盘x分组.

        With ``bump=True`` (default), alerted names — including repeats — move to the top.
        With ``bump=False``, only append names that are missing; leave order alone.
        """
        if not symbols:
            return
        group_id, rows = self._group(http, group_name)
        known = self._known_markets()
        for code, market in rows:
            known.setdefault(code.upper(), market)
        existing = [code.upper() for code, _ in rows]
        leading = self._dedupe_symbols(symbols)
        if not leading:
            return
        tags = self._session_tags(important=important, late=late)
        for symbol in leading:
            tags[symbol] = session
        self._save_session_tags(important=important, late=late)
        ordered = summary_group_order(existing, leading, bump=bump)
        if ordered == existing:
            return
        for symbol in ordered:
            if symbol not in known:
                self._market(http, symbol)
        self._write(http, "/content/v1/delete", group_id, rows)
        self._write(http, "/content/v1/add", group_id, [(code, known[code]) for code in ordered])
        shown = leading if bump else [code for code in leading if code not in set(existing)]
        if shown:
            logger.info("同花顺 %s: %s", group_name, ", ".join(shown))

    def _clear_summary_session_sync(
        self,
        session: str,
        group_name: str,
        *,
        important: bool,
        late: bool = False,
    ) -> list[str]:
        """Remove summary-group names that were added in ``session`` (previous period)."""

        def work(http: httpx.Client) -> list[str]:
            group_id, rows = self._group(http, group_name)
            if not rows:
                tags = self._session_tags(important=important, late=late)
                stale = [symbol for symbol, tagged in list(tags.items()) if tagged == session]
                for symbol in stale:
                    del tags[symbol]
                if stale:
                    self._save_session_tags(important=important, late=late)
                return []
            tags = self._session_tags(important=important, late=late)
            known = self._known_markets()
            keep_rows: list[tuple[str, str]] = []
            removed: list[str] = []
            for code, market in rows:
                symbol = code.upper()
                known.setdefault(symbol, market)
                tagged = tags.get(symbol)
                # Untagged leftovers count as the session being cleared once.
                if tagged == session or tagged is None:
                    removed.append(symbol)
                    tags.pop(symbol, None)
                else:
                    keep_rows.append((symbol, known[symbol]))
            if not removed:
                return []
            self._write(http, "/content/v1/delete", group_id, rows)
            if keep_rows:
                self._write(http, "/content/v1/add", group_id, keep_rows)
            self._save_session_tags(important=important, late=late)
            logger.info("同花顺 %s cleared %s: %s", group_name, session, ", ".join(removed))
            return removed

        return self._with_session(work)

    def _group_call(self, http: httpx.Client, method: str, path: str, data: dict[str, str]) -> dict:
        headers = {"User-Agent": _GROUP_AGENT}
        if method == "GET":
            response = http.get(_GROUP_URL + path, params=data, headers=headers, cookies=self._cookies)
        else:
            response = http.post(_GROUP_URL + path, data=data, headers=headers, cookies=self._cookies)
        response.raise_for_status()
        payload = response.json()
        if payload.get("status_code") != 0:
            raise TonghuashunError(f"同花顺分组操作失败: {payload.get('status_msg') or '未知错误'}")
        return payload.get("data") or {}

    def _groups(self, http: httpx.Client) -> tuple[str, list[dict]]:
        data = self._group_call(
            http, "GET", "/group/v1/query", {"from": "sjcg_gphone", "types": "0,1"}
        )
        return str(data.get("version", "")), list(data.get("group_list") or [])

    def _group_days(self) -> dict[str, str]:
        if self._days is None:
            try:
                self._days = json.loads(self._days_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._days = {}
        return self._days

    def _save_group_days(self) -> None:
        days = self._group_days()
        self._days_path.parent.mkdir(parents=True, exist_ok=True)
        self._days_path.write_text(json.dumps(days, ensure_ascii=False, indent=2), encoding="utf-8")

    def _managed_group_names(self) -> set[str]:
        """Custom groups this monitor created (safe to delete when unused)."""
        if self._managed_groups is None:
            try:
                raw = json.loads(self._managed_groups_path.read_text(encoding="utf-8"))
                names = raw if isinstance(raw, list) else raw.get("names", [])
                self._managed_groups = {
                    str(name).strip() for name in names if str(name).strip()
                }
            except (OSError, ValueError, AttributeError, TypeError):
                self._managed_groups = set()
        return self._managed_groups

    def _save_managed_groups(self) -> None:
        names = sorted(self._managed_group_names())
        self._managed_groups_path.parent.mkdir(parents=True, exist_ok=True)
        self._managed_groups_path.write_text(
            json.dumps({"names": names}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _mark_managed_group(self, name: str) -> None:
        cleaned = name.strip()
        if not cleaned:
            return
        managed = self._managed_group_names()
        if cleaned in managed:
            return
        managed.add(cleaned)
        self._save_managed_groups()

    def _unmanage_group(self, name: str) -> None:
        cleaned = name.strip()
        managed = self._managed_group_names()
        if cleaned not in managed:
            return
        managed.discard(cleaned)
        self._save_managed_groups()

    def _custom_groups(self, http: httpx.Client) -> list[dict]:
        _version, groups = self._groups(http)
        return [g for g in groups if str(g.get("id", "")).startswith("0_")]

    def _clear_group_rows(
        self,
        http: httpx.Client,
        name: str,
        group_id: str,
        rows: list[tuple[str, str]],
        day: str,
        *,
        reason: str = "earlier day",
    ) -> None:
        self._write(http, "/content/v1/delete", group_id, rows)
        if rows:
            logger.info("同花顺 cleared %s (%s)", name, reason)
        days = self._group_days()
        days[name] = day
        self._save_group_days()
        self._clear_rule_group_tags(name)

    def _find_group(
        self, http: httpx.Client, name: str
    ) -> tuple[str, list[tuple[str, str]]] | None:
        """Group id and rows if the custom group already exists; otherwise None."""
        _version, groups = self._groups(http)
        found = next(
            (g for g in groups if g.get("name") == name and str(g.get("id", "")).startswith("0_")),
            None,
        )
        if found is None:
            return None
        return str(found["id"]), parse_selfstock(str(found.get("content") or ""))

    def _group(self, http: httpx.Client, name: str) -> tuple[str, list[tuple[str, str]]]:
        """Group id and its (code, market) rows, newest first. Creates the group if needed."""
        existing = self._find_group(http, name)
        if existing is not None:
            return existing
        version, _groups = self._groups(http)
        created = self._group_call(
            http,
            "POST",
            "/group/v1/add",
            {"name": name, "type": "0", "version": version, "from": "sjcg_gphone"},
        )
        group_id = str(created.get("id") or "")
        if not group_id:
            raise TonghuashunError(f"同花顺建分组没有返回编号: {name}")
        self._mark_managed_group(name)
        logger.info("同花顺 created group %s", name)
        return group_id, []

    def _write(self, http: httpx.Client, path: str, group_id: str, rows: list[tuple[str, str]]) -> None:
        if not rows:
            return
        version, _groups = self._groups(http)
        self._group_call(
            http,
            "POST",
            path,
            {
                "id": group_id,
                "content": format_selfstock(rows),
                "num": str(len(rows)),
                "version": version,
                "from": "sjcg_gphone",
            },
        )

    def _delete_custom_group(self, http: httpx.Client, group_id: str, name: str) -> None:
        """Delete one type-0 custom group (never type-1 dynamic formula groups)."""
        version, _groups = self._groups(http)
        self._group_call(
            http,
            "POST",
            "/group/v1/delete",
            {"ids": group_id, "version": version, "from": "sjcg_gphone"},
        )
        logger.info("同花顺 deleted group %s", name)
        days = self._group_days()
        if name in days:
            days.pop(name, None)
            self._save_group_days()
        self._clear_rule_group_tags(name)
        self._unmanage_group(name)

    def _sync_groups_sync(self, keep_names: list[str]) -> dict[str, list[str]]:
        """Ensure rule groups + 今日自选 exist. Never delete any Tonghuashun groups.

        User-built customs and type-1 动态分组 are left alone. Unused monitor rule
        groups are also kept (rename leftovers) so manual groups are never removed.
        今日盘前/盘中/盘后分组 are not kept while ``_SESSION_WATCHLIST_ENABLED`` is off.
        """
        keep = {
            self._important_group,
            *(name.strip() for name in keep_names if name.strip()),
        }
        if _SESSION_WATCHLIST_ENABLED:
            keep.update(_SESSION_WATCHLIST_GROUPS)

        def work(http: httpx.Client) -> dict[str, list[str]]:
            created: list[str] = []
            customs = self._custom_groups(http)
            present = {str(g.get("name") or ""): g for g in customs}
            for name in sorted(keep):
                if name not in present:
                    self._group(http, name)
                    created.append(name)
            return {"keep": sorted(keep), "created": created, "deleted": []}

        return self._with_session(work)

    def _clear_day_sync(self, names: list[str], day: str) -> list[str]:
        """Clear only the given session groups when their stored day is not ``day``.

        Missing groups are skipped (never recreated) — e.g. IXIC / skip_ths leftovers.
        """
        targets = {name.strip() for name in names if name.strip()}

        def work(http: httpx.Client) -> list[str]:
            cleared: list[str] = []
            days = self._group_days()
            for name in sorted(targets):
                if days.get(name) == day:
                    continue
                found = self._find_group(http, name)
                if found is None:
                    days.pop(name, None)
                    self._save_group_days()
                    self._clear_rule_group_tags(name)
                    continue
                group_id, rows = found
                self._clear_group_rows(http, name, group_id, rows, day)
                cleared.append(name)
            return cleared

        return self._with_session(work)

    def _members_sync(
        self,
        name: str,
        day: str,
        symbols: list[str],
        session: str,
        bump_symbols: list[str] | None = None,
        replace: bool = False,
    ) -> list[str]:
        def work(http: httpx.Client) -> list[str]:
            group_id, rows = self._group(http, name)
            days = self._group_days()
            if replace or days.get(name) != day:
                self._clear_group_rows(
                    http,
                    name,
                    group_id,
                    rows,
                    day,
                    reason="replace" if replace else "earlier day",
                )
                rows = []
            known = self._known_markets()
            for code, market in rows:
                known.setdefault(code.upper(), market)
            if replace:
                # Peak top-N boards replace the rule group; session groups bump separately.
                members = []
                for symbol in symbols:
                    if not symbol or symbol in members:
                        continue
                    self._market(http, symbol)
                    members.append(symbol)
                return members
            members = [code.upper() for code, _ in rows]
            for symbol in symbols:
                if symbol not in members:
                    self._market(http, symbol)
                    members.append(symbol)
            return members

        return self._with_session(work)

    def _add_summary_sync(
        self, symbols: list[str], session: str, *, important: bool
    ) -> None:
        fresh = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
        if not fresh:
            return
        session_key = session.strip()
        if session_key not in _SESSION_WATCHLIST_GROUP:
            session_key = "盘中"
        group_name = (
            self._important_group if important else _session_watchlist_group(session_key)
        )

        def work(http: httpx.Client) -> None:
            self._ensure_summary_group(
                http, group_name, fresh, session_key, important=important
            )

        self._with_session(work)

    def _arrange_sync(
        self,
        name: str,
        ordered: list[str],
        session: str | None = None,
        tag_symbols: list[str] | None = None,
    ) -> None:
        def work(http: httpx.Client) -> None:
            group_id, rows = self._group(http, name)
            if [code.upper() for code, _ in rows] != ordered:
                known = self._known_markets()
                # A batch add lands at the top in the order given, so clear and add the full list.
                self._write(http, "/content/v1/delete", group_id, rows)
                self._write(
                    http, "/content/v1/add", group_id, [(code, known[code]) for code in ordered]
                )
                logger.info("同花顺 %s: %s", name, ", ".join(ordered))
            if session:
                tagged = tag_symbols if tag_symbols is not None else ordered
                self._tag_rule_group_symbols(name, tagged, session, members=ordered)

        self._with_session(work)

    def _clear_rule_group_session_sync(self, group_name: str, session: str) -> list[str]:
        """Remove rule-group names tagged for ``session`` (previous period on shared groups)."""

        def work(http: httpx.Client) -> list[str]:
            found = self._find_group(http, group_name)
            group_tags = self._rule_group_tags().setdefault(group_name, {})
            if found is None:
                # Do not recreate retired groups (e.g. halt-or-day50 / 5d-boost).
                stale = [symbol for symbol, tagged in list(group_tags.items()) if tagged == session]
                for symbol in stale:
                    del group_tags[symbol]
                if not group_tags:
                    self._rule_group_tags().pop(group_name, None)
                if stale:
                    self._save_rule_group_tags()
                return []
            group_id, rows = found
            if not rows:
                stale = [symbol for symbol, tagged in list(group_tags.items()) if tagged == session]
                for symbol in stale:
                    del group_tags[symbol]
                if not group_tags:
                    self._rule_group_tags().pop(group_name, None)
                if stale:
                    self._save_rule_group_tags()
                return []
            known = self._known_markets()
            keep_rows: list[tuple[str, str]] = []
            removed: list[str] = []
            for code, market in rows:
                symbol = code.upper()
                known.setdefault(symbol, market)
                tagged = group_tags.get(symbol)
                # Untagged leftovers count as the session being cleared once.
                if tagged == session or tagged is None:
                    removed.append(symbol)
                    group_tags.pop(symbol, None)
                else:
                    keep_rows.append((symbol, known[symbol]))
            if not removed:
                return []
            self._write(http, "/content/v1/delete", group_id, rows)
            if keep_rows:
                self._write(http, "/content/v1/add", group_id, keep_rows)
            if not group_tags:
                self._rule_group_tags().pop(group_name, None)
            self._save_rule_group_tags()
            logger.info(
                "同花顺 %s cleared %s: %s", group_name, session, ", ".join(removed)
            )
            return removed

        return self._with_session(work)

    async def members(
        self,
        group: str,
        day: str,
        symbols: list[str],
        session: str,
        bump_symbols: list[str] | None = None,
        *,
        replace: bool = False,
    ) -> list[str]:
        """Clears the group on a new day, then returns its names plus the new ones.

        ``bump_symbols`` (default: all ``symbols``) are moved to the top of 盘x分组.
        Other ``symbols`` are only appended if missing, so pool refreshes do not bury repeats.
        With ``replace=True``, the group is emptied first and only ``symbols`` remain.
        """
        fresh = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
        bump = (
            None
            if bump_symbols is None
            else [symbol.strip().upper() for symbol in bump_symbols if symbol.strip()]
        )
        return await asyncio.to_thread(
            self._members_sync,
            group.strip(),
            day,
            fresh,
            session.strip(),
            bump,
            replace,
        )

    async def arrange(
        self,
        group: str,
        ordered: list[str],
        *,
        session: str | None = None,
        tag_symbols: list[str] | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._arrange_sync,
            group.strip(),
            ordered,
            (session or "").strip() or None,
            (
                None
                if tag_symbols is None
                else [symbol.strip().upper() for symbol in tag_symbols if symbol.strip()]
            ),
        )

    def _group_symbols_sync(self, name: str) -> list[str]:
        def work(http: httpx.Client) -> list[str]:
            _group_id, rows = self._group(http, name)
            return [code.upper() for code, _ in rows]

        return self._with_session(work)

    async def group_symbols(self, group: str) -> list[str]:
        """Current symbols in a custom group, top to bottom."""
        return await asyncio.to_thread(self._group_symbols_sync, group.strip())

    async def sync_groups(self, keep_names: list[str]) -> dict[str, list[str]]:
        """Create missing rule groups and delete unused custom groups."""
        return await asyncio.to_thread(self._sync_groups_sync, keep_names)

    async def clear_for_day(self, names: list[str], day: str) -> list[str]:
        """Empty yesterday's names from the given session groups only."""
        return await asyncio.to_thread(self._clear_day_sync, names, day)

    async def add_daily(self, symbols: list[str], session: str) -> None:
        """Bump names into 今日盘前/盘中/盘后分组 (no-op while session groups are disabled)."""
        if not _SESSION_WATCHLIST_ENABLED:
            return
        await asyncio.to_thread(self._add_summary_sync, symbols, session, important=False)

    async def add_important(self, symbols: list[str], session: str) -> None:
        """Keep names in the primary summary group (今日自选)."""
        await asyncio.to_thread(self._add_summary_sync, symbols, session, important=True)

    def _add_late_sync(self, symbols: list[str], session: str) -> None:
        fresh = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
        if not fresh:
            return
        session_key = session.strip()
        if session_key not in _SESSION_WATCHLIST_GROUP:
            session_key = "盘中"
        group_name = self._late_group

        def work(http: httpx.Client) -> None:
            self._ensure_summary_group(
                http,
                group_name,
                fresh,
                session_key,
                important=False,
                late=True,
            )

        self._with_session(work)

    async def add_late_watchlist(self, symbols: list[str], session: str) -> None:
        """Keep names in the late-half summary group (我的自选)."""
        await asyncio.to_thread(self._add_late_sync, symbols, session)

    def _replace_summary_sync(
        self, symbols: list[str], session: str, *, important: bool
    ) -> None:
        fresh = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
        session_key = session.strip()
        if session_key not in _SESSION_WATCHLIST_GROUP:
            session_key = "盘中"
        group_name = (
            self._important_group if important else _session_watchlist_group(session_key)
        )

        def work(http: httpx.Client) -> None:
            self._replace_summary_group(
                http, group_name, fresh, session_key, important=important
            )

        self._with_session(work)

    async def replace_important(self, symbols: list[str], session: str) -> None:
        """Clear 今日自选 and write ``symbols`` in the given order."""
        await asyncio.to_thread(
            self._replace_summary_sync, symbols, session, important=True
        )

    def _clear_session_watchlist_tags(self, session: str) -> None:
        tags = self._session_tags(important=False)
        stale = [symbol for symbol, tagged in list(tags.items()) if tagged == session]
        if not stale:
            return
        for symbol in stale:
            del tags[symbol]
        self._save_session_tags(important=False)

    def _clear_important_day_sync(self, day: str) -> list[str]:
        """Empty 今日自选 once per ET day (full group clear, not per-session tags)."""
        name = self._important_group
        days = self._group_days()
        if days.get(name) == day:
            return []
        cleared = self._clear_day_sync([name], day)
        tags = self._session_tags(important=True)
        if tags:
            tags.clear()
            self._save_session_tags(important=True)
        return cleared

    def _clear_session_day_sync(
        self,
        session: str,
        day: str,
        rule_names: list[str],
        shared_rule_names: list[str] | None = None,
        daily_clear_names: list[str] | None = None,
    ) -> list[str]:
        """Clear this session's rule groups for the new ET day.

        Shared rule groups: drop the previous session's symbols when this session starts.
        今日自选 + ``daily_clear_names`` (e.g. 今日重点): full clear once per ET day.
        """
        session_key = session.strip()
        names = [name.strip() for name in rule_names if name.strip()]
        if _SESSION_WATCHLIST_ENABLED and session_key in _SESSION_WATCHLIST_GROUP:
            names.append(_session_watchlist_group(session_key))
        cleared = self._clear_day_sync(names, day)
        if _SESSION_WATCHLIST_ENABLED and session_key in _SESSION_WATCHLIST_GROUP:
            self._clear_session_watchlist_tags(session_key)
        prev = previous_watchlist_session(session_key)
        shared = [
            name.strip()
            for name in (shared_rule_names or [])
            if name and str(name).strip()
        ]
        if prev and shared:
            for name in shared:
                removed = self._clear_rule_group_session_sync(name, prev)
                if removed and name not in cleared:
                    cleared.append(name)
        for name in self._clear_important_day_sync(day):
            if name not in cleared:
                cleared.append(name)
        days = self._group_days()
        daily = [
            name.strip()
            for name in (daily_clear_names or [])
            if name and str(name).strip()
        ]
        pending_daily = [name for name in daily if days.get(name) != day]
        for name in self._clear_day_sync(pending_daily, day):
            if name not in cleared:
                cleared.append(name)
        return cleared

    async def clear_session_day(
        self,
        session: str,
        day: str,
        rule_names: list[str],
        shared_rule_names: list[str] | None = None,
        daily_clear_names: list[str] | None = None,
    ) -> list[str]:
        """Clear this session's rule + 今日盘x分组; 今日自选/指定分组 clears once per ET day."""
        return await asyncio.to_thread(
            self._clear_session_day_sync,
            session,
            day,
            rule_names,
            shared_rule_names,
            daily_clear_names,
        )

    def list_sync(self) -> list[tuple[str, str]]:
        return self._with_session(lambda http: self._query(http)[1])
