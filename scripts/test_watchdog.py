"""Offline watchdog tests with synthetic metadata, never external streams."""
import datetime as dt
import json
import os
from pathlib import Path
from unittest.mock import patch

import guide
import public_watchdog as watchdog
import run
import validate_publication as vp
import input_safety
import guide_cache
import tempfile
import urllib.request
import urllib.error
from email.utils import format_datetime


def main():
    now = dt.datetime(2026, 12, 25, 6, tzinfo=dt.timezone.utc)
    watchdog.check_age(now.isoformat(), now, dt.timedelta(hours=2), "fixture")
    for invalid in ((now-dt.timedelta(hours=3)).isoformat(), "2026-12-25T06:00:00"):
        try:
            watchdog.check_age(invalid, now, dt.timedelta(hours=2), "fixture")
        except ValueError:
            pass
        else:
            raise AssertionError("accepted invalid age")
    config = {**guide.taxonomy.CONFIG, "priority_network_epg":{"fox":{"source_id":"station.fixture","call_sign":"TEST"}}}
    manifest = {"priority_networks":[{"id":"primary","name":"Fox","source_tvg_id":"station.fixture","guide_verified":True},
                                     {"id":"alt","name":"Fox","source_tvg_id":"alternate.fixture","guide_verified":False}]}
    data = {"priority_networks":[{"id":"primary","name":"Fox","current_real":True},
                                 {"id":"alt","name":"Fox","current_real":False}]}
    with patch.object(guide.taxonomy, "CONFIG", config):
        failed, warnings = watchdog.priority_quality(data, manifest)
        assert not failed and len(warnings)==1 and "Alternate feed" in warnings[0]
        data["priority_networks"][0]["current_real"] = False
        assert watchdog.priority_quality(data, manifest)[0] == ["Fox"]
    with patch.dict(os.environ, {"GITHUB_REPOSITORY":"fixture/repo"}), patch.object(watchdog, "check_once", side_effect=watchdog.GuideQualityError("fixture")) as check, patch.object(watchdog.time,"sleep"):
        assert watchdog.main()==1 and check.call_count==1
    def unavailable(retry=""):
        return urllib.error.HTTPError("https://example.org", 503, "Backend.max_conn reached",
                                     {"Retry-After":retry}, None)

    with patch.object(watchdog.random, "uniform", return_value=2):
        assert watchdog.retry_delay(unavailable("invalid"), 0) == 17
        assert watchdog.retry_delay(unavailable("59"), 0) == 59
        future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=85)
        assert 80 < watchdog.retry_delay(unavailable(format_datetime(future)), 1) <= 85
        assert watchdog.retry_delay(ValueError("mismatch"), 2) is None
        with patch.dict(os.environ, {"GITHUB_REPOSITORY":"fixture/repo"}), patch.object(
                watchdog, "check_once", side_effect=[unavailable() for _ in range(4)]+[{}]
        ) as check, patch.object(watchdog.time,"sleep") as sleep:
            assert watchdog.main() == 0 and check.call_count == 5
            assert [c.args[0] for c in sleep.call_args_list] == [17,32,62,92]
        for failure, attempts in ((unavailable("3600"),1), (unavailable(),5), (ValueError("bad digest"),3)):
            with patch.dict(os.environ, {"GITHUB_REPOSITORY":"fixture/repo"}), patch.object(
                    watchdog, "check_once", side_effect=failure
            ) as check, patch.object(watchdog.time,"sleep") as sleep:
                assert watchdog.main() == 1 and check.call_count == attempts
                assert sleep.call_count == attempts-1
    # The decoder must not emit a truncated URL, token or provider response.
    assert run.safe_decode_reason("prefix-secret-fragment. HTTP error 403 Forbidden") == "HTTP 403"
    assert run.safe_decode_reason("opaque-secret 429 Too Many Requests") == "HTTP 429"
    assert run.safe_decode_reason("opaque-secret invalid data found when processing input") == "invalid data found when processing input"
    assert run.safe_decode_reason("opaque-secret unknown server response") == "unclassified decoder error"
    # Cross-origin and HTTPS downgrade must strip all potentially sensitive
    # headers, including custom mixed-case keys and referrer tokens.
    request=urllib.request.Request("https://example.org/start", headers={
        "Authorization":"fixture", "Proxy-Authorization":"fixture",
        "Cookie":"fixture", "Origin":"fixture", "Referer":"fixture",
        "X-Api-Key":"fixture", "Range":"bytes=0-99", "User-Agent":"fixture"})
    handler=input_safety.PublicRedirect()
    for destination in ("https://example.net/next","http://example.org/next",
                        "https://example.org:8443/next"):
        redirected=handler.redirect_request(request,None,302,"Found",{},destination)
        assert {h.lower() for h in redirected.headers} == {"range","user-agent"}
    same=handler.redirect_request(request,None,302,"Found",{},"https://example.org:443/next")
    assert same.get_header("Authorization") == "fixture"
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/"cache.json"
        p.write_text(json.dumps({"retry_after":"bad","fetched":float("inf"),
                                "ETag":"bad\r\nheader","Last-Modified":"valid"}))
        assert guide_cache.meta(p)=={"Last-Modified":"valid"}
    for name,group in (("Fixture","EN - News"),("Fixture","Sports - Events"),
                       ("24/7: Fixture","24/7 - Series"),("Fixture","24/7 - Series"),
                       ("Fixture (24/7)","News")):
        try:
            vp.validate_group(name,group)
        except ValueError:
            continue
        raise AssertionError("invalid publication group was accepted")
    for name,group in (("Fixture (24/7)","24/7 - Series"),
                       ("Fixture (24/7)","Music"),("Fixture (24/7)","Not Working"),
                       ("Fixture","News")):
        vp.validate_group(name,group)
    print("Watchdog timestamps, priority identity, non-retry quality failure and decoder redaction passed.")


if __name__ == "__main__":
    main()
