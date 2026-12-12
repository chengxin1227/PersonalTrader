from datetime import datetime, timezone

from monitor.marketcap import yesterday_market_cap
from monitor.models import Condition, ConditionType, Quote, Rule, RulesConfig
from monitor.rules import (
    FIELD_GAP,
    evaluate_afterhours_scan,
    evaluate_stable_afterhours,
    evaluate_last_hour_scan,
    evaluate_premarket_scan,
    evaluate_regular_day_scan,
    hour_change_pct,
    leaderboard_line,
    render_message,
)


def _scan_rule() -> Rule:
    return Rule(
        id="premarket-smallcap-10pct",
        name="盘前涨幅超10% 且总市值不超过1亿美元",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=10,
            max_market_cap=100_000_000,
            min_volume=10_000,
        ),
        slack_message="{symbol} 盘前 {change_pct:+.1f}%  ${price:.2f}",
    )


def _quote(
    symbol: str = "ABCD",
    price: float = 2.2,
    prev_close: float = 2.0,
    volume: int = 20_000,
) -> Quote:
    return Quote(
        symbol=symbol,
        price=price,
        prev_close=prev_close,
        change_pct=((price - prev_close) / prev_close) * 100,
        volume=volume,
        updated_at=datetime.now(timezone.utc),
    )


def test_scanner_rejects_total_cap_at_or_under_min_market_cap():
    rule = Rule(
        id="premarket-min-cap",
        name="min cap",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=10,
            min_market_cap=1_000_000,
            max_market_cap=1_000_000_000,
        ),
    )
    quote = _quote()
    assert evaluate_premarket_scan(
        rule, quote, market_cap=1_000_000, in_premarket=True
    ).matched is False
    assert evaluate_premarket_scan(
        rule, quote, market_cap=1_000_001, in_premarket=True
    ).matched
    assert evaluate_afterhours_scan(
        rule.model_copy(
            update={
                "condition": rule.condition.model_copy(
                    update={"type": ConditionType.AFTERHOURS_GAIN}
                )
            }
        ),
        quote,
        market_cap=500_000,
        in_afterhours=True,
    ).matched is False


def test_scanner_requires_gain_and_total_cap_at_or_under_the_limit():
    rule = _scan_rule()
    quote = _quote()
    assert evaluate_premarket_scan(rule, quote, market_cap=100_000_000, in_premarket=True).matched
    assert not evaluate_premarket_scan(rule, quote, market_cap=100_000_000, in_premarket=False).matched
    assert not evaluate_premarket_scan(rule, quote, market_cap=100_000_001, in_premarket=True).matched
    assert evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    small_move = _quote(price=2.05, prev_close=2.0)
    assert not evaluate_premarket_scan(
        rule, small_move, market_cap=45_000_000, in_premarket=True
    ).matched
    thin = _quote(volume=10_000)
    assert not evaluate_premarket_scan(
        rule, thin, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        rule, _quote(volume=10_001), market_cap=None, in_premarket=True, cap_filtered=True
    ).matched


def test_pullback_needs_current_gain_at_or_above_25_and_an_earlier_spike():
    rule = Rule(
        id="premarket-smallcap-10pct",
        name="盘前",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=25,
            max_market_cap=100_000_000,
            min_volume=100_000,
            min_prior_change=30,
            prior_change_lag_minutes=15,
        ),
    )
    quote = _quote(price=1.25, prev_close=1.0, volume=100_001)
    quote.change_pct = 25
    quote.prior_session_spike = True
    assert evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    quote.change_pct = 24.9999
    assert not evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    quote.change_pct = 26
    quote.prior_session_spike = False
    assert not evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    quote.prior_session_spike = None
    assert not evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched


def test_afterhours_scan_allows_cap_at_the_limit():
    rule = Rule(
        id="afterhours-smallcap-10pct",
        name="盘后涨幅超10% 且总市值不超过1亿美元",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=10, max_market_cap=100_000_000),
        slack_message="{symbol} 盘后 {change_pct:+.1f}%  ${price:.2f}  总市值 ${market_cap_m:.1f}M",
    )
    quote = _quote()
    assert evaluate_afterhours_scan(rule, quote, market_cap=100_000_000, in_afterhours=True).matched
    assert not evaluate_afterhours_scan(rule, quote, market_cap=100_000_001, in_afterhours=True).matched
    assert not evaluate_afterhours_scan(rule, quote, market_cap=45_000_000, in_afterhours=False).matched
    assert rule.is_scanner


def test_afterhours_followthrough_requires_regular_gain_above_30():
    rule = Rule(
        id="afterhours-day30-ah4",
        name="盘中涨幅超30%，盘后涨幅超4%，市值低于1亿美元",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=4,
            max_market_cap=100_000_000,
            min_regular_change=30,
        ),
    )
    quote = _quote(volume=1)
    quote.change_pct = 4.1
    quote.regular_change_pct = 30.1
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.regular_change_pct = 30
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.regular_change_pct = 40
    quote.change_pct = 4
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched


def test_afterhours_today_drop40_requires_regular_below_minus_40():
    rule = Rule(
        id="afterhours-today-drop40-5",
        name="盘后涨超5%今天跌超40%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            max_market_cap=1_000_000_000,
            min_market_cap=1_000_000,
            min_volume=10_000,
            max_regular_change=-40,
            intraday_touch=True,
        ),
    )
    quote = _quote(volume=20_000)
    quote.change_pct = 6.0
    quote.session_high_pct = 8.0
    quote.regular_change_pct = -40.1
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=50_000_000, in_afterhours=True, cap_filtered=True
    ).matched
    quote.regular_change_pct = -40.0
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=50_000_000, in_afterhours=True, cap_filtered=True
    ).matched
    quote.regular_change_pct = -39.0
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=50_000_000, in_afterhours=True, cap_filtered=True
    ).matched
    quote.regular_change_pct = -50.0
    quote.change_pct = 4.0
    quote.session_high_pct = 4.5
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=50_000_000, in_afterhours=True, cap_filtered=True
    ).matched


def test_day30_stable_band_is_inclusive_through_the_open():
    rule = Rule(
        id="afterhours-day30-ah3",
        name="盘中涨幅超30%，盘后5分钟内涨幅保持在-5%到5%，市值低于1亿美元",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            min_regular_change=30,
            max_market_cap=100_000_000,
            min_volume=100_000,
            stable_minutes=5,
            stable_low=-5,
            stable_high=5,
        ),
    )
    quote = _quote(price=10.0, volume=100_001)
    quote.change_pct = 1.2
    quote.regular_change_pct = 30.1
    quote.session_low_pct = -5
    quote.session_high_pct = 5
    assert evaluate_stable_afterhours(rule, quote, cap_filtered=True).matched
    quote.session_high_pct = 5.01
    assert not evaluate_stable_afterhours(rule, quote, cap_filtered=True).matched
    quote.session_high_pct = 5
    quote.session_low_pct = -5.01
    assert not evaluate_stable_afterhours(rule, quote, cap_filtered=True).matched
    quote.session_low_pct = -4
    quote.regular_change_pct = 30
    assert not evaluate_stable_afterhours(rule, quote, cap_filtered=True).matched
    quote.regular_change_pct = 40
    quote.volume = 100_000
    assert not evaluate_stable_afterhours(rule, quote, cap_filtered=True).matched


def test_uptrend_afterhours_rule_uses_regular_volume_and_market_cap():
    rule = Rule(
        id="afterhours-uptrend-day10-ah5",
        name="盘中涨幅超10%且走势向上，成交量超100万，盘后涨幅超5%",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            min_regular_change=10,
            min_regular_volume=1_000_000,
            min_volume=100_000,
            max_market_cap=100_000_000,
            require_uptrend=True,
        ),
    )
    quote = _quote(volume=100_001)
    quote.change_pct = 5.1
    quote.regular_change_pct = 10.1
    quote.regular_volume = 1_000_001
    quote.session_uptrend = True
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=100_000_000, in_afterhours=True
    ).matched
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=100_000_001, in_afterhours=True
    ).matched
    quote.regular_volume = 1_000_000
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.regular_volume = 1_000_001
    quote.session_uptrend = False
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.session_uptrend = True
    quote.change_pct = 5
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.change_pct = 8
    quote.regular_change_pct = 10
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.regular_change_pct = 10.1
    quote.volume = 100_000
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched


def test_yesterday_market_cap_prefers_shares_times_prev_close():
    assert yesterday_market_cap(
        prev_close=2.0,
        price=2.2,
        shares_outstanding=20_000_000,
        current_market_cap=50_000_000,
    ) == 40_000_000
    estimated = yesterday_market_cap(
        prev_close=2.0,
        price=2.2,
        shares_outstanding=None,
        current_market_cap=44_000_000,
    )
    assert estimated == 40_000_000


def test_watchlist_skips_scanner_wildcard():
    config = RulesConfig(
        watchlist=["AAPL"],
        rules=[_scan_rule(), Rule(id="spy", name="SPY", symbol="SPY", condition=Condition(type=ConditionType.PRICE_ABOVE, value=1))],
    )
    assert config.all_symbols() == ["AAPL", "SPY"]
    assert _scan_rule().is_scanner


def test_render_includes_market_cap():
    rule = Rule(
        id="afterhours-smallcap-10pct",
        name="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=10, max_market_cap=100_000_000),
        slack_message="{symbol} 盘后 {change_pct:+.1f}%  ${price:.2f}  总市值 ${market_cap_m:.1f}M",
    )
    quote = _quote()
    quote.company = "Acme"
    message = render_message(rule, quote, {"market_cap": 45_000_000, "market_cap_m": 45})
    assert "ABCD" in message
    assert "45.0M" in message
    named = render_message(
        Rule(
            id="premarket",
            name="盘前",
            symbol="*",
            condition=Condition(type=ConditionType.PREMARKET_GAIN, value=20),
            slack_message="{stock_name}   {change_pct:+.1f}%   {price_text}",
        ),
        quote,
    )
    assert named == "Acme   +10.0%   $2.20\n盘前"


def test_message_uses_the_other_session_change():
    quote = _quote()
    quote.company = "Acme"
    quote.regular_change_pct = -3.2
    quote.regular_price = 1.8
    quote.after_hours_change_pct = 8.5
    quote.after_hours_price = 2.05
    rule = Rule(
        id="afterhours-smallcap-10pct",
        name="盘后",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, value=20),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    afterhours = render_message(rule, quote)
    trigger = render_message(rule, quote, headline="trigger")
    premarket = render_message(
        Rule(
            id="premarket-smallcap-10pct",
            name="盘前",
            symbol="*",
            condition=Condition(type=ConditionType.PREMARKET_GAIN, value=20),
            slack_message="{stock_name}{field_gap}{move_text}{price_text}",
        ),
        quote,
    )
    assert afterhours == f"Acme{FIELD_GAP}-3.2%{FIELD_GAP}$1.80\n盘后"
    assert trigger == f"Acme{FIELD_GAP}+10.0%{FIELD_GAP}$2.20\n盘后"
    assert premarket == f"Acme{FIELD_GAP}+8.5%{FIELD_GAP}$2.05\n盘前"
    assert "盘后涨幅" not in premarket
    assert "+10.0%" not in afterhours
    assert "+10.0%" not in premarket
    quote.premarket_change_pct = 4.5
    quote.premarket_price = 2.4
    regular = render_message(
        Rule(
            id="regular-gain80",
            name="盘中",
            symbol="*",
            group="盘中",
            condition=Condition(type=ConditionType.REGULAR_GAIN, value=80),
            slack_message="{stock_name}{field_gap}{move_text}{price_text}",
        ),
        quote,
    )
    assert regular == f"Acme{FIELD_GAP}+4.5%{FIELD_GAP}$2.40\n盘中"
    assert "$2.20" not in regular


def test_leaderboard_line_keeps_ticker_unless_company_requested():
    from monitor.rules import fade_leaderboard_line, peak_leaderboard_line

    quote = _quote(price=1.12, prev_close=1.0)
    quote.company = "Acme"
    quote.change_pct = 18.4
    assert leaderboard_line(quote) == f"ABCD{FIELD_GAP}+18.4%{FIELD_GAP}$1.12"
    assert leaderboard_line(quote, company=True) == f"Acme{FIELD_GAP}+18.4%{FIELD_GAP}$1.12"
    quote.session_high_pct = 45.2
    assert peak_leaderboard_line(quote) == (
        f"ABCD{FIELD_GAP}+18.4%{FIELD_GAP}+45.2%{FIELD_GAP}$1.12"
    )
    assert peak_leaderboard_line(quote, company=True) == (
        f"Acme{FIELD_GAP}+18.4%{FIELD_GAP}+45.2%{FIELD_GAP}$1.12"
    )
    quote.change_pct = 40.0
    quote.session_high_pct = 70.0
    assert fade_leaderboard_line(quote) == (
        f"ABCD{FIELD_GAP}+40.0%{FIELD_GAP}峰值70%回落30pp{FIELD_GAP}$1.12"
    )
    assert fade_leaderboard_line(quote, company=True) == (
        f"Acme{FIELD_GAP}+40.0%{FIELD_GAP}峰值70%回落30pp{FIELD_GAP}$1.12"
    )


def test_peak_fade_score_ranks_bigger_givebacks_first():
    from monitor.engine import peak_fade_score

    assert peak_fade_score(120.0, 40.0) > peak_fade_score(90.0, 80.0)
    assert peak_fade_score(None, 40.0) == float("-inf")
    assert peak_fade_score(120.0, None) == float("-inf")
    names = ["KEEP", "FADE", "MID"]
    scores = {
        "FADE": peak_fade_score(150.0, 20.0),
        "MID": peak_fade_score(100.0, 60.0),
        "KEEP": peak_fade_score(85.0, 82.0),
    }
    assert sorted(names, key=lambda s: scores[s], reverse=True) == ["FADE", "MID", "KEEP"]


def test_entity_change_pct_matches_tonghuashun():
    from monitor.engine import _sorts_ths_by_entity_change, entity_change_pct
    from monitor.models import Condition, ConditionType, Rule

    # (10 − 8) / 8 × 100 = 25%
    assert entity_change_pct(10.0, 8.0) == 25.0
    assert entity_change_pct(7.0, 8.0) == -12.5
    assert entity_change_pct(10.0, None) == float("-inf")
    assert entity_change_pct(None, 8.0) == float("-inf")
    fade = Rule(
        id="regular-halt50-fade-board",
        name="fade",
        symbol="*",
        condition=Condition(type=ConditionType.REGULAR_GAIN, value=0, top_n=50),
    )
    rebound = Rule(
        id="regular-halt50-rebound",
        name="rebound",
        symbol="*",
        condition=Condition(type=ConditionType.REGULAR_GAIN, value=0),
    )
    pm_rebound = Rule(
        id="premarket-50-rebound",
        name="盘前涨超50%回升的股票",
        symbol="*",
        condition=Condition(type=ConditionType.PREMARKET_GAIN, value=50),
    )
    on_rebound = Rule(
        id="overnight-50-rebound",
        name="夜盘涨超50%回升的股票",
        symbol="*",
        condition=Condition(type=ConditionType.OVERNIGHT_GAIN, value=50),
    )
    other = Rule(
        id="regular-5d100-board",
        name="other",
        symbol="*",
        condition=Condition(type=ConditionType.REGULAR_GAIN, value=0, top_n=50),
    )
    assert _sorts_ths_by_entity_change(fade)
    assert _sorts_ths_by_entity_change(rebound)
    assert _sorts_ths_by_entity_change(pm_rebound)
    assert _sorts_ths_by_entity_change(on_rebound)
    assert not _sorts_ths_by_entity_change(other)
    # Groups keep only 实体涨幅 > 0, ranked high→low.
    members = ["UP", "FLAT", "DOWN"]
    scores = {"UP": 5.0, "FLAT": 0.0, "DOWN": -3.0}
    kept = sorted(
        (symbol for symbol in members if scores.get(symbol, float("-inf")) > 0),
        key=lambda symbol: scores.get(symbol, float("-inf")),
        reverse=True,
    )
    assert kept == ["UP"]


def test_ah50_matches_sort_by_fade_descending():
    from monitor.engine import peak_fade_score

    quotes = [
        _quote(symbol="SMALL", price=1.5, prev_close=1.0, volume=100_001),
        _quote(symbol="BIG", price=1.4, prev_close=1.0, volume=100_001),
        _quote(symbol="MID", price=1.45, prev_close=1.0, volume=100_001),
    ]
    quotes[0].change_pct = 50.0
    quotes[0].session_high_pct = 60.0  # fade 10
    quotes[1].change_pct = 40.0
    quotes[1].session_high_pct = 80.0  # fade 40
    quotes[2].change_pct = 45.0
    quotes[2].session_high_pct = 70.0  # fade 25
    ordered = sorted(
        quotes,
        key=lambda quote: peak_fade_score(quote.session_high_pct, quote.change_pct),
        reverse=True,
    )
    assert [quote.symbol for quote in ordered] == ["BIG", "MID", "SMALL"]


def test_afterhours_ah50_singles_need_volume_after_the_open():
    rule = Rule(
        id="afterhours-ah50",
        name="盘后冲高回落的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=50,
            min_fade_from_high=20,
            max_market_cap=500_000_000,
            min_volume=100_000,
        ),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    quote = _quote(price=1.12, prev_close=1.0, volume=100_001)
    quote.change_pct = 52.0
    quote.session_high_pct = 75.0
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.volume = 100_000
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched


def test_afterhours_ah50_peak_fade_thresholds():
    from monitor.rules import evaluate_regular_peak_fade

    afterhours = Rule(
        id="afterhours-ah50",
        name="盘后冲高回落的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=50,
            min_fade_from_high=20,
            max_market_cap=500_000_000,
            min_volume=100_000,
        ),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    premarket = Rule(
        id="premarket-ah50",
        name="盘前冲高回落的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=50,
            min_fade_from_high=20,
            max_market_cap=500_000_000,
            min_volume=100_000,
        ),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    regular = Rule(
        id="regular-ah50",
        name="盘中冲高回落的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=50,
            min_fade_from_high=20,
            max_market_cap=500_000_000,
            min_volume=100_000,
        ),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    quote = _quote(price=1.5, prev_close=1.0, volume=100_001)
    # peak 70 / current 50 → fade 20 → hit
    quote.change_pct = 50.0
    quote.session_high_pct = 70.0
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert evaluate_regular_peak_fade(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched
    # peak 65 / current 50 → fade 15 → miss
    quote.session_high_pct = 65.0
    assert not evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert not evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert not evaluate_regular_peak_fade(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched
    # peak 65 / current 40 → fade 25 → hit even below 50%
    quote.change_pct = 40.0
    quote.session_high_pct = 65.0
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert evaluate_regular_peak_fade(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched
    # peak never cleared 50 → miss
    quote.change_pct = 30.0
    quote.session_high_pct = 49.0
    assert not evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert not evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert not evaluate_regular_peak_fade(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched


def test_afterhours_halt_or_day80_matches_either_condition():
    rule = Rule(
        id="afterhours-halt-or-day50",
        name="盘中熔断或涨超50%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            max_market_cap=500_000_000,
            min_volume=100_000,
            top_n=5,
            min_regular_touch=50,
            include_circuit_breaker=True,
            require_circuit_breaker=True,
            min_recent_day_change=50,
            recent_day_count=1,
            intraday_touch=True,
        ),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    quote = _quote(price=1.12, prev_close=1.0, volume=100_001)
    quote.change_pct = 6.2
    quote.session_circuit_breaker = True
    quote.recent_day_spike = False
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.session_circuit_breaker = False
    quote.recent_day_spike = True
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.volume = 100_000
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.volume = 100_001
    quote.recent_day_spike = False
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched


def test_afterhours_circuit_breaker_needs_regular_gain_and_a_halt():
    rule = Rule(
        id="afterhours-circuit-breaker-day10-ah5",
        name="盘中收盘涨幅超10%并触发涨幅熔断，盘后涨幅超5%，市值不超过1亿美元",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            min_regular_change=10,
            require_circuit_breaker=True,
        ),
        slack_message="{stock_name}{field_gap}{move_text}{price_text}",
    )
    quote = _quote(price=1.12, prev_close=1.0)
    quote.company = "Acme"
    quote.change_pct = 6.2
    quote.regular_change_pct = 12.4
    quote.regular_price = 1.05
    quote.session_circuit_breaker = True

    assert evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    capped = rule.model_copy(deep=True)
    capped.condition.max_market_cap = 100_000_000
    assert evaluate_afterhours_scan(
        capped, quote, market_cap=100_000_000, in_afterhours=True
    ).matched
    assert not evaluate_afterhours_scan(
        capped, quote, market_cap=100_000_001, in_afterhours=True
    ).matched
    assert evaluate_afterhours_scan(
        capped, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched

    quote.session_circuit_breaker = False
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.session_circuit_breaker = None
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched

    quote.session_circuit_breaker = True
    quote.change_pct = 5
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.change_pct = 6.2
    quote.regular_change_pct = 10
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True
    ).matched
    quote.regular_change_pct = 12.4
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=False
    ).matched

    message = render_message(rule, quote)
    assert message == (
        f"Acme{FIELD_GAP}+12.4%{FIELD_GAP}$1.05\n盘中收盘涨幅超10%并触发涨幅熔断，盘后涨幅超5%，市值不超过1亿美元"
    )
    assert "+6.2%" not in message
    assert "+12.0%" not in message


def test_last_hour_gain_is_strict_and_needs_volume():
    assert hour_change_pct(1.0, 1.2) == 20
    assert hour_change_pct(1.0, 1.25) == 25
    assert hour_change_pct(0, 1.2) is None
    rule = Rule(
        id="regular-last-hour-20",
        name="盘中收盘前1小时突然涨幅超20%",
        symbol="*",
        condition=Condition(
            type=ConditionType.LATE_SESSION_GAIN,
            value=20,
            max_market_cap=100_000_000,
            min_volume=100_000,
        ),
    )
    quote = _quote(price=1.21, prev_close=1.0, volume=100_001)
    quote.change_pct = 21
    assert evaluate_last_hour_scan(
        rule, quote, in_last_hour=True, market_cap=None, cap_filtered=True
    ).matched
    quote.change_pct = 20
    assert not evaluate_last_hour_scan(
        rule, quote, in_last_hour=True, market_cap=None, cap_filtered=True
    ).matched
    quote.change_pct = 25
    quote.volume = 100_000
    assert not evaluate_last_hour_scan(
        rule, quote, in_last_hour=True, market_cap=None, cap_filtered=True
    ).matched
    quote.volume = 100_001
    assert not evaluate_last_hour_scan(
        rule, quote, in_last_hour=False, market_cap=None, cap_filtered=True
    ).matched
    assert not evaluate_last_hour_scan(
        rule, quote, in_last_hour=True, market_cap=100_000_001
    ).matched
    priced = rule.model_copy(deep=True)
    priced.condition.min_price = 0.1
    quote.price = 0.1
    quote.change_pct = 25
    assert not evaluate_last_hour_scan(
        priced, quote, in_last_hour=True, market_cap=None, cap_filtered=True
    ).matched
    quote.price = 0.11
    assert evaluate_last_hour_scan(
        priced, quote, in_last_hour=True, market_cap=None, cap_filtered=True
    ).matched


def _day_spike_rule(session: ConditionType) -> Rule:
    return Rule(
        id="day50-ext5",
        name="过去5天有一天涨幅超50%",
        symbol="*",
        condition=Condition(
            type=session,
            value=5,
            max_market_cap=100_000_000,
            min_volume=100_000,
            min_recent_day_change=50,
            recent_day_count=5,
        ),
    )


def test_5d100_5_intraday_touch_allows_once_high():
    """Once session high clears +5%, current fade still matches when intraday_touch."""
    rule = Rule(
        id="premarket-5d100-5",
        name="过去5日超100%且涨幅超5%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=5,
            min_volume=10_000,
            min_recent_day_change=100,
            recent_day_count=5,
            intraday_touch=True,
        ),
    )
    quote = _quote(volume=10_001)
    quote.change_pct = -3.6
    quote.session_high_pct = 5.2
    quote.recent_day_spike = True
    quote.recent_day_gain_floors = [100.0]
    assert evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    quote.session_high_pct = 4.9
    assert not evaluate_premarket_scan(
        rule, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    # Without the flag, current must still clear.
    strict = rule.model_copy(deep=True)
    strict.condition.intraday_touch = False
    quote.session_high_pct = 5.2
    assert not evaluate_premarket_scan(
        strict, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched


def test_recent_day_spike_requires_session_gain_volume_and_a_prior_day():
    rule = _day_spike_rule(ConditionType.AFTERHOURS_GAIN)
    quote = _quote(volume=100_001)
    quote.change_pct = 5.1
    quote.recent_day_spike = True
    assert evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.change_pct = 5
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.change_pct = 8
    quote.recent_day_spike = False
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.recent_day_spike = None
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    quote.recent_day_spike = True
    quote.volume = 100_000
    assert not evaluate_afterhours_scan(
        rule, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched

    premarket = _day_spike_rule(ConditionType.PREMARKET_GAIN)
    quote.volume = 100_001
    quote.change_pct = 5.1
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=100_000_000, in_premarket=True
    ).matched
    assert not evaluate_premarket_scan(
        premarket, quote, market_cap=100_000_001, in_premarket=True
    ).matched


def test_day_gain_tiers_or_across_50_and_100():
    from monitor.models import DayGainTier

    tiers = [
        DayGainTier(min_recent_day_change=50, value=10),
        DayGainTier(min_recent_day_change=100, value=5),
    ]
    afterhours = Rule(
        id="afterhours-halt-or-5d-boost",
        name="merged",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            max_market_cap=1_000_000_000,
            min_volume=10_000,
            day_gain_tiers=tiers,
            recent_day_count=5,
        ),
    )
    premarket = Rule(
        id="premarket-halt-or-5d-boost",
        name="merged",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=5,
            max_market_cap=1_000_000_000,
            min_volume=10_000,
            day_gain_tiers=tiers,
            recent_day_count=5,
        ),
    )
    quote = _quote(volume=10_001)
    # 50% day + session 10.1% → hit
    quote.change_pct = 10.1
    quote.recent_day_gain_floors = [50.0]
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    # 50% day + session 5.1% → miss (need >10)
    quote.change_pct = 5.1
    assert not evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert not evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    # 100% day + session 5.1% → hit
    quote.change_pct = 5.1
    quote.recent_day_gain_floors = [100.0]
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    # 100% day + session 5% → miss
    quote.change_pct = 5.0
    assert not evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert not evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    # 100% day + current 3.8% but session high 7.9% → still hit (touch, not only last)
    quote.change_pct = 3.8
    quote.session_high_pct = 7.9
    quote.recent_day_gain_floors = [100.0]
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched


def test_halt_or_5d_boost_breaker_leg_without_tier():
    """Merged rule: breaker + session>5% matches even when no day_gain tier."""
    from monitor.models import DayGainTier

    tiers = [
        DayGainTier(min_recent_day_change=50, value=10),
        DayGainTier(min_recent_day_change=100, value=5),
    ]
    common = dict(
        value=5,
        max_market_cap=1_000_000_000,
        min_volume=10_000,
        min_regular_touch=50,
        include_circuit_breaker=True,
        require_circuit_breaker=True,
        day_gain_tiers=tiers,
        recent_day_count=5,
        intraday_touch=True,
    )
    afterhours = Rule(
        id="afterhours-halt-or-5d-boost",
        name="merged",
        symbol="*",
        condition=Condition(type=ConditionType.AFTERHOURS_GAIN, **common),
    )
    premarket = Rule(
        id="premarket-halt-or-5d-boost",
        name="merged",
        symbol="*",
        condition=Condition(type=ConditionType.PREMARKET_GAIN, **common),
    )
    regular = Rule(
        id="regular-halt-or-5d-boost",
        name="merged",
        symbol="*",
        condition=Condition(type=ConditionType.REGULAR_GAIN, **common),
    )
    quote = _quote(volume=10_001)
    quote.change_pct = 5.1
    quote.session_circuit_breaker = True
    quote.recent_day_gain_floors = []
    quote.recent_day_spike = False
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert evaluate_regular_day_scan(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched
    # Breaker but session only 3% → miss
    quote.change_pct = 3.0
    assert not evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert not evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert not evaluate_regular_day_scan(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched
    # No breaker, only 100% day + session >5% → hit
    quote.session_circuit_breaker = False
    quote.change_pct = 5.1
    quote.recent_day_gain_floors = [100.0]
    assert evaluate_afterhours_scan(
        afterhours, quote, market_cap=None, in_afterhours=True, cap_filtered=True
    ).matched
    assert evaluate_premarket_scan(
        premarket, quote, market_cap=None, in_premarket=True, cap_filtered=True
    ).matched
    assert evaluate_regular_day_scan(
        regular, quote, market_cap=None, cap_filtered=True
    ).matched


def test_fade_leaders_rank_by_giveback():
    from monitor.engine import MonitorEngine

    quotes = [
        _quote(symbol="SMALL", price=1.5, prev_close=1.0, volume=100_001),
        _quote(symbol="BIG", price=1.4, prev_close=1.0, volume=100_001),
        _quote(symbol="MID", price=1.45, prev_close=1.0, volume=100_001),
        _quote(symbol="THIN", price=1.2, prev_close=1.0, volume=100),
    ]
    quotes[0].change_pct = 50.0
    quotes[0].session_high_pct = 60.0
    quotes[1].change_pct = 40.0
    quotes[1].session_high_pct = 80.0
    quotes[2].change_pct = 45.0
    quotes[2].session_high_pct = 70.0
    quotes[3].change_pct = 10.0
    quotes[3].session_high_pct = 90.0
    ordered = MonitorEngine._fade_leaders(quotes, limit=10, min_volume=10_000, min_fade=0)
    assert [quote.symbol for quote in ordered] == ["BIG", "MID", "SMALL"]


def test_fade_leaders_require_min_turnover():
    from monitor.engine import MonitorEngine

    thick = _quote(symbol="THICK", price=10.0, prev_close=5.0, volume=600_000)
    thin = _quote(symbol="THIN$", price=10.0, prev_close=5.0, volume=400_000)
    thick.change_pct = 40.0
    thick.session_high_pct = 80.0
    thin.change_pct = 30.0
    thin.session_high_pct = 90.0
    # $10 × 600k = $6M clears $5M; $10 × 400k = $4M does not.
    ordered = MonitorEngine._fade_leaders(
        [thick, thin], limit=10, min_fade=0, min_turnover=5_000_000
    )
    assert [quote.symbol for quote in ordered] == ["THICK"]


def test_reject_low_turnover():
    from monitor.rules import _reject_low_turnover, quote_turnover

    rule = Rule(
        id="regular-near-peak-35",
        name="near peak",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=35,
            min_turnover=5_000_000,
        ),
    )
    thin = _quote(price=10.0, prev_close=7.0, volume=400_000)  # $4M
    thick = _quote(price=10.0, prev_close=7.0, volume=600_000)  # $6M
    assert quote_turnover(thin) == 4_000_000.0
    assert quote_turnover(thick) == 6_000_000.0
    assert _reject_low_turnover(rule, thin) is not None
    assert _reject_low_turnover(rule, thick) is None


def test_peak_fade_board_is_not_a_single_fade_rule():
    from monitor.engine import (
        MonitorEngine,
        _is_peak_fade_board,
        _is_peak_fade_rule,
        _sorts_ths_by_peak_fade,
    )
    from monitor.rules import regular_halt50_fade_ths_groups

    rule = Rule(
        id="regular-halt50-fade-board",
        name="盘中熔断或50%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=0,
            top_n=50,
            board_interval_minutes=5,
            min_regular_touch=50,
            include_circuit_breaker=True,
            min_fade_from_high=0,
        ),
    )
    assert _is_peak_fade_board(rule)
    assert not _is_peak_fade_rule(rule)
    assert _sorts_ths_by_peak_fade(rule)
    assert MonitorEngine._ths_group_names_for_rule(rule) == list(
        regular_halt50_fade_ths_groups()
    )


def test_partition_halt50_fade_symbols(tmp_path):
    from datetime import datetime, timezone

    from monitor.engine import MonitorEngine
    from monitor.session import now_et
    from monitor.store import Store

    store = Store(tmp_path)
    day = now_et().date().isoformat()
    seen = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
    store.note_spike(day, "upward_halt", "HALT", seen)
    store.note_spike(day, "upward_halt", "BOTH", seen)
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    halt_syms, fifty_syms = engine._partition_halt50_fade_symbols(
        ["HALT", "FIFTY", "BOTH", "ONLY50"]
    )
    assert halt_syms == ["HALT", "BOTH"]
    assert fifty_syms == ["FIFTY", "ONLY50"]


def test_peak_rebound_rule_classifier():
    from monitor.engine import (
        MonitorEngine,
        _is_peak_fade_board,
        _is_peak_fade_rule,
        _is_peak_rebound_rule,
        _sorts_ths_by_peak_fade,
    )
    from monitor.rules import (
        REGULAR_HALT50_REBOUND_THS_50,
        REGULAR_HALT50_REBOUND_THS_HALT,
        regular_halt50_rebound_ths_group,
        regular_halt50_rebound_ths_groups,
    )

    rule = Rule(
        id="regular-halt50-rebound",
        name="盘中熔断或50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=0,
            min_regular_touch=50,
            include_circuit_breaker=True,
            min_rebound_from_trough=10,
            late_session_hours=3.75,
        ),
    )
    assert _is_peak_rebound_rule(rule)
    assert not _is_peak_fade_rule(rule)
    assert not _is_peak_fade_board(rule)
    assert not _sorts_ths_by_peak_fade(rule)
    assert MonitorEngine._ths_group_names_for_rule(rule) == list(
        regular_halt50_rebound_ths_groups()
    )
    assert (
        regular_halt50_rebound_ths_group("HALT", halted={"HALT", "BOTH"})
        == REGULAR_HALT50_REBOUND_THS_HALT
    )
    assert (
        regular_halt50_rebound_ths_group("BOTH", halted={"HALT", "BOTH"})
        == REGULAR_HALT50_REBOUND_THS_HALT
    )
    assert (
        regular_halt50_rebound_ths_group("FIFTY", halted={"HALT", "BOTH"})
        == REGULAR_HALT50_REBOUND_THS_50
    )

    ah = Rule(
        id="afterhours-50-rebound",
        name="盘后涨超50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=50,
            peak_hold_minutes=10,
            peak_hold_min_change=20,
            min_turnover=10_000,
            late_session="afterhours",
            late_session_hours=2.5,
        ),
    )
    pm = Rule(
        id="premarket-50-rebound",
        name="盘前涨超50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.PREMARKET_GAIN,
            value=50,
            peak_hold_minutes=10,
            peak_hold_min_change=20,
            min_turnover=10_000,
            late_session="premarket",
            late_session_hours=3.25,
        ),
    )
    overnight = Rule(
        id="overnight-50-rebound",
        name="夜盘涨超50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.OVERNIGHT_GAIN,
            value=50,
            peak_hold_minutes=10,
            peak_hold_min_change=20,
            min_turnover=10_000,
            late_session="overnight",
            late_session_hours=4.5,
        ),
    )
    assert _is_peak_rebound_rule(ah)
    assert _is_peak_rebound_rule(pm)
    assert _is_peak_rebound_rule(overnight)
    assert not _is_peak_fade_rule(ah)
    assert not _is_peak_fade_rule(pm)
    assert not _is_peak_fade_rule(overnight)


def test_peak_rebound_tracks_trough_before_late_window(tmp_path):
    """Trough updates all session; matches only after late window."""
    import asyncio
    from datetime import datetime
    from unittest.mock import AsyncMock, patch
    from zoneinfo import ZoneInfo

    from monitor.engine import MonitorEngine
    from monitor.models import Quote
    from monitor.store import Store

    ET = ZoneInfo("America/New_York")
    store = Store(tmp_path)
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.verbose = False
    engine.moomoo = object()
    engine._trend_moomoo = None
    engine._scan_log = {}

    rule = Rule(
        id="regular-halt50-rebound",
        name="盘中熔断或50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=0,
            min_regular_touch=50,
            include_circuit_breaker=True,
            min_rebound_from_trough=10,
            late_session="regular",
            late_session_hours=3.75,
            min_volume=10_000,
        ),
    )
    day = "2026-11-23"
    store.note_day_gains(day, 50, ["BNAI"])

    # prev_close=5, daily_high=9 → touch +80% (matches change_pct peak)
    quote_high = Quote(
        symbol="BNAI",
        price=9.0,
        change_pct=80.0,
        volume=50_000,
        daily_high=9.0,
        prev_close=5.0,
    )
    quote_dip = Quote(
        symbol="BNAI",
        price=7.5,
        change_pct=50.0,
        volume=50_000,
        daily_high=9.0,
        prev_close=5.0,
    )
    quote_lift = Quote(
        symbol="BNAI",
        price=8.5,
        change_pct=70.0,
        volume=50_000,
        daily_high=9.0,
        prev_close=5.0,
    )

    async def run() -> None:
        early = datetime(2026, 11, 23, 11, 40, tzinfo=ET)  # before 12:15
        late = datetime(2026, 11, 23, 13, 30, tzinfo=ET)

        with (
            patch("monitor.engine.now_et", return_value=early),
            patch("monitor.engine.session_late_window", return_value=False),
            patch.object(
                engine,
                "_halt_or_day_pool_symbols",
                return_value=["BNAI"],
            ),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(return_value={"BNAI": quote_high}),
            ),
        ):
            matched = await engine._match_peak_rebound_rule(rule)
        assert matched == []
        assert store.peak_trough(day, "BNAI") == (80.0, 80.0)

        with (
            patch("monitor.engine.now_et", return_value=early),
            patch("monitor.engine.session_late_window", return_value=False),
            patch.object(
                engine,
                "_halt_or_day_pool_symbols",
                return_value=["BNAI"],
            ),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(return_value={"BNAI": quote_dip}),
            ),
        ):
            matched = await engine._match_peak_rebound_rule(rule)
        assert matched == []
        assert store.peak_trough(day, "BNAI") == (80.0, 50.0)

        with (
            patch("monitor.engine.now_et", return_value=late),
            patch("monitor.engine.session_late_window", return_value=True),
            patch.object(
                engine,
                "_halt_or_day_pool_symbols",
                return_value=["BNAI"],
            ),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(return_value={"BNAI": quote_lift}),
            ),
        ):
            matched = await engine._match_peak_rebound_rule(rule)
        assert [q.symbol for q in matched] == ["BNAI"]
        assert store.peak_trough(day, "BNAI") == (80.0, 50.0)

    asyncio.run(run())


def test_peak_rebound_skips_alert_when_entity_not_positive(tmp_path):
    """Rebound match with entity ≤0 must not fire or write 今日自选."""
    import asyncio
    from unittest.mock import AsyncMock

    from monitor.config import Settings
    from monitor.engine import MonitorEngine
    from monitor.models import Quote
    from monitor.store import Store

    store = Store(tmp_path)
    settings = Settings(data_dir=tmp_path, rules_path=tmp_path / "rules.yaml")
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.settings = settings
    engine.verbose = False
    engine.moomoo = None
    engine._trend_moomoo = None
    engine._ths_tasks = set()
    engine.ths = type("THS", (), {"configured": False})()

    rule = Rule(
        id="afterhours-50-rebound",
        name="盘后涨超50%回升的股票",
        symbol="*",
        notify="Important-reminder",
        once_per_session=True,
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=50,
            min_rebound_from_trough=10,
            late_session="afterhours",
            late_session_hours=2.5,
            min_volume=10_000,
        ),
    )
    # NXAT-style: rebound match but price still below AH open (entity negative).
    quote = Quote(
        symbol="NXAT",
        price=0.3861,
        change_pct=-12.1,
        after_hours_price=0.3861,
        regular_price=0.45,
        volume=50_000,
    )
    state: dict = {}
    fire = AsyncMock(return_value=None)
    engine._fire_alert = fire

    async def run() -> None:
        engine._entity_changes = AsyncMock(return_value={"NXAT": -14.2})
        fired = await engine._emit_trend_matches(rule, [quote], state)
        assert fired == []
        fire.assert_not_awaited()

        engine._entity_changes = AsyncMock(return_value={"NXAT": float("-inf")})
        fired = await engine._emit_trend_matches(rule, [quote], state)
        assert fired == []
        fire.assert_not_awaited()

        engine._entity_changes = AsyncMock(return_value={"NXAT": 5.0})
        fake_alert = object()
        fire.return_value = fake_alert
        fired = await engine._emit_trend_matches(rule, [quote], state)
        assert fired == [fake_alert]
        fire.assert_awaited_once()

    asyncio.run(run())


def test_overnight_peak_hold_tracks_peak_before_late_window(tmp_path):
    """Overnight peak updates before late window; alerts only after late + peak hold."""
    import asyncio
    from datetime import date, datetime, timedelta, timezone
    from unittest.mock import AsyncMock, MagicMock, patch

    from monitor.engine import MonitorEngine
    from monitor.models import Quote
    from monitor.store import Store

    store = Store(tmp_path)
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.verbose = False
    engine.moomoo = MagicMock()
    engine._trend_moomoo = None
    engine._scan_log = {}

    rule = Rule(
        id="overnight-50-rebound",
        name="夜盘涨超50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.OVERNIGHT_GAIN,
            value=50,
            peak_hold_minutes=10,
            peak_hold_min_change=20,
            min_turnover=10_000,
            late_session="overnight",
            late_session_hours=4.5,
        ),
    )
    open_day = "2026-10-12"
    quote_high = Quote(
        symbol="ON50",
        price=1.8,
        change_pct=80.0,
        volume=50_000,
        session_high_pct=80.0,
        daily_open=1.0,
        prev_close=1.0,
    )
    quote_hold = Quote(
        symbol="ON50",
        price=1.4,
        change_pct=40.0,
        volume=50_000,
        session_high_pct=80.0,
        daily_open=1.0,
        prev_close=1.0,
    )

    async def run() -> None:
        with (
            patch("monitor.engine.overnight_session_day", return_value=date(2026, 10, 12)),
            patch("monitor.engine.session_late_window", return_value=False),
            patch.object(
                engine.moomoo,
                "scan_overnight",
                new=AsyncMock(return_value=[(quote_high, 10_000_000)]),
            ),
            patch.object(
                engine,
                "_saved_overnight_quotes",
                new=AsyncMock(return_value={"ON50": quote_high}),
            ),
        ):
            matched = await engine._match_peak_rebound_rule(rule)
        assert matched == []
        assert store.overnight_peaks(open_day)["ON50"] == 80.0
        assert store.peak_trough(open_day, "ON50", session="overnight") == (80.0, 80.0)

        old_peak = datetime.now(timezone.utc) - timedelta(minutes=15)
        store.note_peak_trough(
            open_day, "ON50", 81.0, session="overnight", when=old_peak
        )
        store.note_overnight_peak(open_day, "ON50", 81.0)
        held = quote_hold.model_copy(update={"session_high_pct": 81.0})

        with (
            patch("monitor.engine.overnight_session_day", return_value=date(2026, 10, 12)),
            patch("monitor.engine.session_late_window", return_value=True),
            patch.object(
                engine.moomoo,
                "scan_overnight",
                new=AsyncMock(return_value=[(held, 10_000_000)]),
            ),
            patch.object(
                engine,
                "_saved_overnight_quotes",
                new=AsyncMock(return_value={"ON50": held}),
            ),
        ):
            matched = await engine._match_peak_rebound_rule(rule)
        assert [q.symbol for q in matched] == ["ON50"]

    asyncio.run(run())


def test_overnight_peak_rebound_requires_peak_hold(tmp_path):
    """Late window still needs peak ≥10 min old and live gain > peak_hold_min_change."""
    import asyncio
    from datetime import date, datetime, timedelta, timezone
    from unittest.mock import AsyncMock, MagicMock, patch

    from monitor.engine import MonitorEngine
    from monitor.models import Quote
    from monitor.store import Store

    store = Store(tmp_path)
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.verbose = False
    engine.moomoo = MagicMock()
    engine._trend_moomoo = None
    engine._scan_log = {}

    rule = Rule(
        id="overnight-50-rebound",
        name="夜盘涨超50%回升的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.OVERNIGHT_GAIN,
            value=50,
            peak_hold_minutes=10,
            peak_hold_min_change=20,
            min_turnover=10_000,
            late_session="overnight",
            late_session_hours=4.5,
        ),
    )
    open_day = "2026-10-12"
    store.note_overnight_peak(open_day, "ON50", 80.0)

    quote_lift = Quote(
        symbol="ON50",
        price=1.7,
        change_pct=70.0,
        volume=50_000,
        session_high_pct=80.0,
        daily_open=1.0,
        prev_close=1.0,
    )
    quote_soft = Quote(
        symbol="ON50",
        price=1.18,
        change_pct=18.0,
        volume=50_000,
        session_high_pct=80.0,
        daily_open=1.0,
        prev_close=1.0,
    )
    quote_thin = Quote(
        symbol="ON50",
        price=0.5,
        change_pct=70.0,
        volume=10_000,  # $5k turnover ≤ $10k
        session_high_pct=81.0,
        daily_open=1.0,
        prev_close=1.0,
    )

    async def _match(quote: Quote) -> list:
        with (
            patch("monitor.engine.overnight_session_day", return_value=date(2026, 10, 12)),
            patch("monitor.engine.session_late_window", return_value=True),
            patch.object(
                engine.moomoo,
                "scan_overnight",
                new=AsyncMock(return_value=[(quote, 10_000_000)]),
            ),
            patch.object(
                engine,
                "_saved_overnight_quotes",
                new=AsyncMock(return_value={"ON50": quote}),
            ),
        ):
            return await engine._match_peak_rebound_rule(rule)

    async def run() -> None:
        young_peak = datetime.now(timezone.utc) - timedelta(minutes=3)
        store.note_peak_trough(
            open_day, "ON50", 80.0, session="overnight", when=young_peak
        )
        assert await _match(quote_lift) == []

        old_peak = datetime.now(timezone.utc) - timedelta(minutes=15)
        store.note_peak_trough(
            open_day, "ON50", 81.0, session="overnight", when=old_peak
        )
        store.note_overnight_peak(open_day, "ON50", 81.0)
        soft = quote_soft.model_copy(update={"session_high_pct": 81.0})
        lift = quote_lift.model_copy(update={"session_high_pct": 81.0})
        assert await _match(soft) == []
        assert await _match(quote_thin) == []
        assert [q.symbol for q in await _match(lift)] == ["ON50"]

    asyncio.run(run())


def test_overnight_peak_rebound_skips_alert_when_entity_not_positive(tmp_path):
    """Overnight peak-hold with entity ≤0 must not fire."""
    import asyncio
    from unittest.mock import AsyncMock

    from monitor.config import Settings
    from monitor.engine import MonitorEngine
    from monitor.models import Quote
    from monitor.store import Store

    store = Store(tmp_path)
    settings = Settings(data_dir=tmp_path, rules_path=tmp_path / "rules.yaml")
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.settings = settings
    engine.verbose = False
    engine.moomoo = None
    engine._trend_moomoo = None
    engine._ths_tasks = set()
    engine.ths = type("THS", (), {"configured": False})()

    rule = Rule(
        id="overnight-50-rebound",
        name="夜盘涨超50%回升的股票",
        symbol="*",
        notify="Overnight-50-rebound",
        once_per_session=True,
        condition=Condition(
            type=ConditionType.OVERNIGHT_GAIN,
            value=50,
            peak_hold_minutes=10,
            peak_hold_min_change=20,
            min_turnover=10_000,
            late_session="overnight",
            late_session_hours=4.5,
        ),
    )
    quote = Quote(
        symbol="ON50",
        price=0.9,
        change_pct=60.0,
        volume=50_000,
        daily_open=1.0,
        prev_close=0.56,
    )
    state: dict = {}
    fire = AsyncMock(return_value=None)
    engine._fire_alert = fire

    async def run() -> None:
        engine._entity_changes = AsyncMock(return_value={"ON50": -10.0})
        fired = await engine._emit_trend_matches(rule, [quote], state)
        assert fired == []
        fire.assert_not_awaited()

        engine._entity_changes = AsyncMock(return_value={"ON50": 5.0})
        fake_alert = object()
        fire.return_value = fake_alert
        fired = await engine._emit_trend_matches(rule, [quote], state)
        assert fired == [fake_alert]
        fire.assert_awaited_once()

    asyncio.run(run())


def test_group_watch_alerts_on_baseline_gain(tmp_path):
    """THS group members alert when price rises >threshold from first-seen baseline."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from monitor.config import Settings
    from monitor.engine import MonitorEngine
    from monitor.models import GroupWatchConfig, Quote, RulesConfig
    from monitor.store import Store

    store = Store(tmp_path)
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.settings = Settings(data_dir=tmp_path)
    engine.verbose = False
    engine.moomoo = object()
    engine._lock = asyncio.Lock()
    engine._ths_lock = asyncio.Lock()
    engine.ths = MagicMock()
    engine.ths.configured = True
    engine.ths.group_symbols = AsyncMock(return_value=["SPWR"])
    engine._drain_client_problem = AsyncMock()
    fire = AsyncMock(return_value=None)
    engine._fire_alert = fire

    config = RulesConfig(
        group_watch=GroupWatchConfig(
            enabled=True,
            group_name="今日重点",
            gain_thresholds=[15, 25, 35],
            drop_thresholds=[10, 15],
            notify="Important-reminder",
        )
    )

    async def run() -> None:
        # First poll: establish baseline at $2, no alert yet.
        with (
            patch("monitor.engine.is_regular_session", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(
                    return_value={
                        "SPWR": Quote(symbol="SPWR", price=2.0, change_pct=5.0),
                    }
                ),
            ),
        ):
            await engine._run_group_watch(config)
        assert store.group_watch_baseline_price("今日重点", "SPWR", session="盘中") == 2.0
        fire.assert_not_awaited()

        # +10% from baseline — below first threshold.
        with (
            patch("monitor.engine.is_regular_session", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(
                    return_value={
                        "SPWR": Quote(symbol="SPWR", price=2.2, change_pct=10.0),
                    }
                ),
            ),
        ):
            await engine._run_group_watch(config)
        fire.assert_not_awaited()

        # -11% from baseline → only drop >10% tier (not yet >15%).
        with (
            patch("monitor.engine.is_regular_session", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(
                    return_value={
                        "SPWR": Quote(symbol="SPWR", price=1.78, change_pct=-10.0),
                    }
                ),
            ),
        ):
            await engine._run_group_watch(config)
        fire.assert_awaited_once()
        assert fire.await_args.args[0].id == "group-watch-baseline-drop-10"
        assert fire.await_args.args[0].label == "分组基准跌幅>10%"
        assert abs(fire.await_args.args[1].change_pct - (-11.0)) < 1e-9
        assert fire.await_args.kwargs["extra"]["group_watch_drop"] is True

        # +25% → only the 15% tier fires.
        fire.reset_mock()
        with (
            patch("monitor.engine.is_regular_session", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(
                    return_value={
                        "SPWR": Quote(symbol="SPWR", price=2.5, change_pct=15.0),
                    }
                ),
            ),
        ):
            await engine._run_group_watch(config)
        fire.assert_awaited_once()
        args = fire.await_args
        assert args.args[0].id == "group-watch-baseline-15"
        assert args.args[0].skip_ths_group is True
        assert args.args[1].symbol == "SPWR"
        assert args.args[1].change_pct == 25.0
        assert args.kwargs["extra"]["group_watch_threshold"] == 15.0

        # +55% → 30% and 50% tiers fire (15 already once_per_session if state tracked;
        # here _fire_alert is mocked so both remaining tiers are attempted).
        fire.reset_mock()
        with (
            patch("monitor.engine.is_regular_session", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(
                    return_value={
                        "SPWR": Quote(symbol="SPWR", price=3.1, change_pct=40.0),
                    }
                ),
            ),
        ):
            await engine._run_group_watch(config)
        assert fire.await_count == 3
        fired_ids = [call.args[0].id for call in fire.await_args_list]
        assert fired_ids == [
            "group-watch-baseline-15",
            "group-watch-baseline-25",
            "group-watch-baseline-35",
        ]
        assert fire.await_args_list[1].kwargs["extra"]["group_watch_threshold"] == 25.0
        assert fire.await_args_list[2].kwargs["extra"]["group_watch_threshold"] == 35.0

        # 盘中加入的票，盘后不监测、也不另建盘后基准。
        fire.reset_mock()
        with (
            patch("monitor.engine.is_regular_session", return_value=False),
            patch("monitor.engine.is_afterhours", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
        ):
            engine.moomoo = MagicMock()
            engine.moomoo.after_hours_quotes = AsyncMock(
                return_value={
                    "SPWR": Quote(
                        symbol="SPWR",
                        price=4.0,
                        after_hours_price=4.0,
                        change_pct=20.0,
                    ),
                }
            )
            await engine._run_group_watch(config)
        fire.assert_not_awaited()
        assert store.group_watch_baseline_price("今日重点", "SPWR", session="盘中") == 2.0
        assert store.group_watch_baseline_price("今日重点", "SPWR", session="盘后") is None

        # Remove then re-add during 盘后 → 盘后基准；只在盘后提醒。
        fire.reset_mock()
        engine.ths.group_symbols = AsyncMock(return_value=[])
        with (
            patch("monitor.engine.is_regular_session", return_value=False),
            patch("monitor.engine.is_afterhours", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
        ):
            engine.moomoo.after_hours_quotes = AsyncMock(return_value={})
            await engine._run_group_watch(config)
        assert store.group_watch_baseline_price("今日重点", "SPWR") is None

        engine.ths.group_symbols = AsyncMock(return_value=["SPWR"])
        with (
            patch("monitor.engine.is_regular_session", return_value=False),
            patch("monitor.engine.is_afterhours", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
        ):
            engine.moomoo.after_hours_quotes = AsyncMock(
                return_value={
                    "SPWR": Quote(
                        symbol="SPWR",
                        price=2.5,
                        after_hours_price=2.5,
                        change_pct=5.0,
                    ),
                }
            )
            await engine._run_group_watch(config)
        assert store.group_watch_baseline_price("今日重点", "SPWR", session="盘后") == 2.5
        fire.assert_not_awaited()

        with (
            patch("monitor.engine.is_regular_session", return_value=False),
            patch("monitor.engine.is_afterhours", return_value=True),
            patch("monitor.engine.session_open_window", return_value=False),
        ):
            engine.moomoo.after_hours_quotes = AsyncMock(
                return_value={
                    "SPWR": Quote(
                        symbol="SPWR",
                        price=3.0,
                        after_hours_price=3.0,
                        change_pct=8.0,
                    ),
                }
            )
            await engine._run_group_watch(config)
        fire.assert_awaited_once()
        assert fire.await_args.args[0].condition.type is ConditionType.AFTERHOURS_GAIN
        assert fire.await_args.args[1].change_pct == 20.0

        # 盘后加入的票，盘中不监测。
        fire.reset_mock()
        with (
            patch("monitor.engine.is_regular_session", return_value=True),
            patch("monitor.engine.is_afterhours", return_value=False),
            patch("monitor.engine.session_open_window", return_value=False),
            patch.object(
                engine,
                "_moomoo_snapshots",
                new=AsyncMock(
                    return_value={
                        "SPWR": Quote(symbol="SPWR", price=4.0, change_pct=30.0),
                    }
                ),
            ),
        ):
            await engine._run_group_watch(config)
        fire.assert_not_awaited()
        assert store.group_watch_baseline_price("今日重点", "SPWR", session="盘后") == 2.5
        assert store.group_watch_baseline_price("今日重点", "SPWR", session="盘中") is None

    asyncio.run(run())


def test_afterhours_top_board_uses_rank_not_full_scan(tmp_path):
    """半点榜 pulls the AH rank head only — never scan_afterhours the whole market."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from monitor.config import Settings
    from monitor.engine import MonitorEngine
    from monitor.models import Quote, Rule, Condition, ConditionType
    from monitor.store import Store

    store = Store(tmp_path)
    engine = MonitorEngine.__new__(MonitorEngine)
    engine.store = store
    engine.settings = Settings(data_dir=tmp_path)
    engine.moomoo = MagicMock()
    engine.moomoo.scan_afterhours = AsyncMock(
        side_effect=AssertionError("must not full-scan after-hours market")
    )
    engine.moomoo.top_afterhours = AsyncMock(
        return_value=[
            Quote(symbol="AAA", price=2.0, change_pct=40.0, volume=200_000),
            Quote(symbol="BBB", price=3.0, change_pct=30.0, volume=200_000),
        ]
    )
    engine._saved_afterhours_quotes = AsyncMock(
        return_value={
            "AAA": Quote(
                symbol="AAA",
                price=2.0,
                change_pct=40.0,
                session_high_pct=45.0,
                volume=200_000,
            ),
            "BBB": Quote(
                symbol="BBB",
                price=3.0,
                change_pct=30.0,
                session_high_pct=33.0,
                volume=200_000,
            ),
        }
    )

    rule = Rule(
        id="afterhours-top5",
        name="今日盘后涨幅最高前5的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=0,
            top_n=5,
            min_market_cap=1_000_000,
            max_market_cap=1_000_000_000,
            min_volume=100_000,
        ),
    )

    async def run() -> None:
        leaders = await engine._top_afterhours_by_peak(rule, 100_000)
        engine.moomoo.top_afterhours.assert_awaited_once()
        engine.moomoo.scan_afterhours.assert_not_awaited()
        # Only the short rank list is snapshotted for peak text.
        assert sorted(engine._saved_afterhours_quotes.await_args.args[1]) == [
            "AAA",
            "BBB",
        ]
        assert [quote.symbol for quote in leaders] == ["AAA", "BBB"]
        assert leaders[0].session_high_pct == 45.0

    asyncio.run(run())


def test_near_peak_rule_classifier():
    from monitor.engine import _is_near_peak_rule, _is_peak_fade_rule, _is_peak_rebound_rule

    rule = Rule(
        id="regular-near-peak-35",
        name="盘中涨超35%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=35,
            max_fade_from_high=10,
            late_session_hours=3.75,
            min_turnover=5_000_000,
        ),
    )
    assert _is_near_peak_rule(rule)
    assert not _is_peak_fade_rule(rule)
    assert not _is_peak_rebound_rule(rule)


def test_halt_or_5d_boost_uses_ths_rule_group():
    from monitor.engine import (
        MonitorEngine,
        _is_halt_or_day_rule,
        _skips_ths_rule_group,
        _sorts_ths_by_peak_fade,
    )
    from monitor.models import DayGainTier
    from monitor.rules import halt_or_5d_ah_ths_groups

    rule = Rule(
        id="regular-halt-or-5d-boost",
        name="熔断或5日涨超50%后续超10%或曾涨超100%后续超5%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.REGULAR_GAIN,
            value=5,
            min_regular_touch=50,
            include_circuit_breaker=True,
            require_circuit_breaker=True,
            day_gain_tiers=[
                DayGainTier(min_recent_day_change=50, value=10),
                DayGainTier(min_recent_day_change=100, value=5),
            ],
            recent_day_count=5,
            intraday_touch=True,
        ),
    )
    assert _is_halt_or_day_rule(rule)
    assert not _skips_ths_rule_group(rule)
    assert not _sorts_ths_by_peak_fade(rule)
    board = Rule(
        id="afterhours-5d50-board",
        name="5日曾涨超50%的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=0,
            top_n=50,
            min_recent_day_change=50,
            recent_day_count=5,
        ),
    )
    assert not _skips_ths_rule_group(board)
    ah = Rule(
        id="afterhours-halt-or-5d-boost",
        name="熔断或5日盘后的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            min_regular_touch=50,
            include_circuit_breaker=True,
            require_circuit_breaker=True,
            day_gain_tiers=[
                DayGainTier(min_recent_day_change=50, value=10),
                DayGainTier(min_recent_day_change=100, value=5),
            ],
            recent_day_count=5,
            intraday_touch=True,
        ),
    )
    assert MonitorEngine._ths_group_names_for_rule(ah) == list(halt_or_5d_ah_ths_groups())
    assert MonitorEngine._ths_group_names_for_rule(rule) == [rule.name]


def test_halt_or_5d_ths_group_priority():
    from monitor.models import DayGainTier
    from monitor.rules import (
        HALT_OR_5D_AH_THS_PAST_100,
        HALT_OR_5D_AH_THS_PAST_50,
        HALT_OR_5D_AH_THS_TODAY_100_OR_HALT,
        HALT_OR_5D_AH_THS_TODAY_50,
        halt_or_5d_ths_group,
    )

    rule = Rule(
        id="afterhours-halt-or-5d-boost",
        name="熔断或5日盘后的股票",
        symbol="*",
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=5,
            day_gain_tiers=[
                DayGainTier(min_recent_day_change=50, value=10),
                DayGainTier(min_recent_day_change=100, value=5),
            ],
            recent_day_count=5,
        ),
    )
    # Past 100
    q = Quote(symbol="A", change_pct=6.0, recent_day_gain_floors=[100.0])
    assert halt_or_5d_ths_group(rule, q, today_floors=set()) == HALT_OR_5D_AH_THS_PAST_100
    # Past 50
    q = Quote(symbol="B", change_pct=11.0, recent_day_gain_floors=[50.0])
    assert halt_or_5d_ths_group(rule, q, today_floors=set()) == HALT_OR_5D_AH_THS_PAST_50
    # Today 50
    q = Quote(symbol="C", change_pct=11.0, recent_day_gain_floors=[50.0])
    assert (
        halt_or_5d_ths_group(rule, q, today_floors={50.0}) == HALT_OR_5D_AH_THS_TODAY_50
    )
    # Today 100
    q = Quote(symbol="D", change_pct=6.0, recent_day_gain_floors=[100.0, 50.0])
    assert (
        halt_or_5d_ths_group(rule, q, today_floors={100.0, 50.0})
        == HALT_OR_5D_AH_THS_TODAY_100_OR_HALT
    )
    # Halt only
    q = Quote(
        symbol="E",
        change_pct=6.0,
        session_circuit_breaker=True,
        recent_day_gain_floors=[],
    )
    assert (
        halt_or_5d_ths_group(rule, q, today_floors=set())
        == HALT_OR_5D_AH_THS_TODAY_100_OR_HALT
    )
    # Past 100 beats today 50
    q = Quote(symbol="F", change_pct=12.0, recent_day_gain_floors=[100.0, 50.0])
    assert (
        halt_or_5d_ths_group(rule, q, today_floors={50.0}) == HALT_OR_5D_AH_THS_PAST_100
    )
    # Premarket rule does not split
    pm = rule.model_copy(update={"id": "premarket-halt-or-5d-boost"})
    assert halt_or_5d_ths_group(pm, q, today_floors=set()) is None


def test_session50_singles_use_ths_rule_group_and_live_yaml():
    from pathlib import Path

    from monitor.engine import _skips_ths_rule_group
    from monitor.rules import load_rules

    with_skip = Rule(
        id="afterhours-session50",
        name="盘后涨超50%的股票",
        symbol="*",
        skip_ths_group=True,
        once_per_session=True,
        condition=Condition(
            type=ConditionType.AFTERHOURS_GAIN,
            value=50,
            min_market_cap=1_000_000,
            max_market_cap=1_000_000_000,
            min_volume=10_000,
        ),
    )
    assert _skips_ths_rule_group(with_skip)

    root = Path(__file__).resolve().parent.parent
    config = load_rules(root / "config" / "rules.yaml")
    session50 = [rule for rule in config.rules if rule.id.endswith("-session50")]
    assert session50 == []
    # Review rebuild: live yaml currently has halt50 pool board + rebound only.
    assert {rule.id for rule in config.rules} >= {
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
    }
