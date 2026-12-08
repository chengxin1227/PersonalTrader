from datetime import datetime, timedelta, timezone

from monitor.engine import HEARTBEAT_STALE_SECONDS, _heartbeat_stale


def test_heartbeat_stale_predicate():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    assert not _heartbeat_stale(now, None)
    assert not _heartbeat_stale(now, now)
    assert not _heartbeat_stale(now, now - timedelta(seconds=HEARTBEAT_STALE_SECONDS))
    assert _heartbeat_stale(
        now, now - timedelta(seconds=HEARTBEAT_STALE_SECONDS + 1)
    )
    assert not _heartbeat_stale(
        now,
        now - timedelta(seconds=10),
        limit_seconds=30,
    )
    assert _heartbeat_stale(
        now,
        now - timedelta(seconds=31),
        limit_seconds=30,
    )
