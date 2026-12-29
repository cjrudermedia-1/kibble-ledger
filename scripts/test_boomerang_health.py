from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from boomerang_health import assess, channel_present

now = datetime(2026, 12, 29, 19, tzinfo=timezone.utc)
base = {"checked_at": now.isoformat(), "status": "current", "source_status": "available",
        "current_real_until": (now + timedelta(hours=2)).isoformat()}
assert not assess(base, now)
assert "guide heartbeat stale" in assess(dict(base, checked_at=(now-timedelta(minutes=31)).isoformat()), now)
assert "no verified current listings" in assess(dict(base, current_real_until=now.isoformat()), now)
assert "verified schedule expires within one hour" in assess(dict(base, current_real_until=(now+timedelta(minutes=30)).isoformat()), now)
assert "last source check failed" in assess(dict(base, source_status="failed"), now)
assert "last source check was partial" in assess(dict(base, source_status="partial"), now)
try:
    assess(dict(base, checked_at=(now+timedelta(hours=1)).isoformat()), now)
except ValueError:
    pass
else:
    raise AssertionError("future heartbeat accepted")
with TemporaryDirectory() as d:
    p = Path(d)/"ledger.m3u"
    p.write_text("#EXTM3U\n#EXTINF:-1,Boomerang HD3\nhttps://example.invalid\n")
    assert not channel_present(p)
    p.write_text("#EXTM3U\n#EXTINF:-1,Boomerang Classic\nhttps://example.invalid\n")
    assert channel_present(p)
print("Boomerang independent health guards passed.")
