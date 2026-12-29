"""Read-only check of the Boomerang guide independent of stream availability."""
from __future__ import annotations

import datetime as dt
import json
import os
import urllib.request
from pathlib import Path

STATUS_URL = "https://raw.githubusercontent.com/cjrudermedia-1/boomerang-classic-epg/main/guide-status.json"
MAX_REPORT = 64 * 1024
MAX_AGE = dt.timedelta(minutes=30)
MIN_COVERAGE = dt.timedelta(minutes=60)


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Missing timezone")
    return parsed


def assess(data, now):
    checked = timestamp(data["checked_at"])
    age = now - checked
    if age < -dt.timedelta(minutes=5):
        raise ValueError("Future guide heartbeat")
    reasons = []
    if age >= MAX_AGE:
        reasons.append("guide heartbeat stale")
    end = data.get("current_real_until")
    if data.get("status") != "current" or not end or timestamp(end) <= now:
        reasons.append("no verified current listings")
    elif timestamp(end) - now <= MIN_COVERAGE:
        reasons.append("verified schedule expires within one hour")
    if data.get("source_status") == "failed":
        reasons.append("last source check failed")
    elif data.get("source_status") == "partial":
        reasons.append("last source check was partial")
    return reasons


def download():
    request = urllib.request.Request(STATUS_URL, headers={
        "Cache-Control": "no-cache", "User-Agent": "ledger-boomerang-guide-health"})
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read(MAX_REPORT + 1)
    if len(body) > MAX_REPORT:
        raise ValueError("Guide report exceeds limit")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("Invalid guide report")
    return data


def channel_present(path):
    # This is only presence, not playback verification.
    return any(line.startswith("#EXTINF:") and
               line.rsplit(",", 1)[-1].strip().casefold() == "boomerang classic"
               for line in path.read_text(encoding="utf-8-sig").splitlines())


def main():
    try:
        reasons = assess(download(), dt.datetime.now(dt.timezone.utc))
    except Exception:
        reasons = ["guide health report unavailable or invalid"]
    try:
        present = channel_present(Path("ledger.m3u"))
        playlist = "present" if present else "absent"
    except (OSError, UnicodeError):
        playlist = "unavailable"
    result = "healthy" if not reasons else "; ".join(reasons)
    message = f"Boomerang Classic: published playlist {playlist}; guide {result}."
    print(message)
    if reasons:
        print("::warning::" + message)
    if playlist == "absent":
        print("::notice::The channel is not in the published lineup. Guide freshness is independent of playback.")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write("needs_refresh=" + ("true" if reasons else "false") + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("### Boomerang Classic\n\n" + message + "\n")
    # Do not block unrelated Ledger publication or force a channel into it.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
