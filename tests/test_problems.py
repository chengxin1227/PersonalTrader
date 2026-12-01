from datetime import datetime, timedelta, timezone

from monitor.problems import ProblemLatch, problem_notice


def test_rate_limit_and_quota_are_notices():
    limit = problem_notice(
        "Moomoo after-hours rank failed: Get US After-Hours Rank request failed "
        "due to high frequency. Maximum 60 times per 30 seconds."
    )
    assert limit is not None
    assert limit[0] == "limit:after-hours-rank"
    assert limit[1] == "OpenD 超限"
    assert "盘后涨幅榜" in limit[2]
    assert "60 times per 30 seconds" in limit[2]

    snapshot = problem_notice(
        "Get Market Snapshot request failed due to high frequency. "
        "Maximum 60 times per 30 seconds."
    )
    assert snapshot is not None
    assert snapshot[0] == "limit:snapshot"
    assert snapshot[1] == "OpenD 超限"
    assert "快照" in snapshot[2]

    quota = problem_notice(
        "Insufficient historical K-line quota. Request failed (stock: 100/100, option: 0/20)."
    )
    assert quota is not None
    assert quota[0] == "quota:kline"
    assert quota[1] == "OpenD 额度用完"
    assert "100/100" in quota[2]


def test_disconnects_are_left_to_the_opend_alert():
    assert problem_notice("Moomoo after-hours rank failed: Network interruption.") is None
    assert problem_notice("Moomoo quote context connect timeout") is None


def test_other_errors_notify_once_until_the_problem_goes_quiet():
    notice = problem_notice("Trend scan failed: unexpected payload")
    assert notice is not None
    assert notice[1] == "扫描出错"
    latch = ProblemLatch(quiet_seconds=120, remind_seconds=None)
    now = datetime(2026, 10, 7, 0, 0, tzinfo=timezone.utc)
    assert latch.should_send(notice[0], now)
    assert not latch.should_send(notice[0], now + timedelta(seconds=5))
    # Quiet for 2+ minutes, then a new occurrence alerts again.
    assert latch.should_send(notice[0], now + timedelta(seconds=5 + 121))


def test_open_problems_remind_every_half_hour():
    latch = ProblemLatch(quiet_seconds=120, remind_seconds=1800)
    key = "error:tonghuashun:timeout"
    now = datetime(2026, 10, 7, 0, 0, tzinfo=timezone.utc)
    assert latch.should_send(key, now)
    # Still failing every few minutes — no spam (gaps < remind, and < would-be quiet reset after sent).
    assert not latch.should_send(key, now + timedelta(minutes=5))
    assert not latch.should_send(key, now + timedelta(minutes=29))
    # Same ongoing problem: remind once per 30 minutes.
    assert latch.should_send(key, now + timedelta(minutes=30))
    assert not latch.should_send(key, now + timedelta(minutes=40))


def test_state_json_corrupt_is_a_clear_pause_notice():
    notice = problem_notice(
        "Expecting ':' delimiter: line 1029 column 32 (char 73863)"
    )
    assert notice is not None
    assert notice[0] == "error:state-corrupt"
    assert notice[1] == "监控已暂停"
    assert "state.json" in notice[2]


def test_tonghuashun_timeouts_share_one_notice_key():
    a = problem_notice("Tonghuashun add failed for pepg: timeout")
    b = problem_notice(
        "Tonghuashun add failed for AAA, BBB: The read operation timed out"
    )
    c = problem_notice("Tonghuashun add failed for XYZ: SSL handshake failed")
    assert a is not None and b is not None and c is not None
    assert a[0] == b[0] == c[0] == "error:tonghuashun:timeout"
    assert a[1] == "加自选超时"


def test_tonghuashun_add_failure_includes_symbols():
    notice = problem_notice("Tonghuashun add failed for pepg: 同花顺加自选失败: 网络错误")
    assert notice is not None
    assert notice[0] == "error:tonghuashun:PEPG"
    assert notice[1] == "加自选失败 PEPG"
    assert notice[2] == "同花顺加自选失败：PEPG。"


def test_tonghuashun_modify_failure_shares_one_notice_key():
    a = problem_notice(
        "Tonghuashun add failed for GLXG, CIRC: 同花顺加自选失败: 修改失败"
    )
    b = problem_notice(
        "Tonghuashun add failed for BGL, YRD, APUS: 同花顺加自选失败: 修改失败"
    )
    assert a is not None and b is not None
    assert a[0] == b[0] == "error:tonghuashun:modify"
    assert a[1] == "加自选失败"
