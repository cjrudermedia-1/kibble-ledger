"""Read-only end-to-end monitor of the exact public client URLs."""
from __future__ import annotations
import datetime as dt
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import guide
import input_safety
import validate_publication as vp

MAX_SECONDS = 275
MAX_ATTEMPTS = 3


class GuideQualityError(ValueError):
    """The pair is intact, but a configured priority listing is missing."""


def download(url, path, limit, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Integrity check exceeded its total time budget")
    req = urllib.request.Request(url, headers={"Cache-Control":"no-cache",
                                                "User-Agent":"ledger-integrity-monitor"})
    with urllib.request.urlopen(req, timeout=min(20, remaining)) as f:
        data = input_safety.read_limited(f, limit, deadline)
    path.write_bytes(data)


def check_age(value, now, maximum, description):
    built = dt.datetime.fromisoformat(value)
    if built.tzinfo is None:
        raise ValueError(f"{description} timestamp is missing its timezone")
    if not dt.timedelta(minutes=-5) <= now - built <= maximum:
        raise ValueError(f"{description} timestamp is stale or in the future")


def priority_quality(data, manifest):
    # The publisher's configured priority is an exact station, not every
    # similarly named regional feed. Keep warnings on generic alternates
    # without triggering a full recovery for the wrong station.
    published = {row["id"]:row for row in manifest.get("priority_networks", [])}
    configured = set(guide.taxonomy.CONFIG.get("priority_network_epg", {}))
    seen = set()
    failed = []
    warnings = []
    for row in data.get("priority_networks", []):
        meta = published.get(row["id"], {})
        rule = guide.priority_network(row["name"], meta.get("source_tvg_id", ""))
        name = input_safety.redacted(row["name"])
        if rule:
            key = guide.taxonomy.norm(guide.taxonomy.plain_name(row["name"]))
            seen.add(key)
            if not row["current_real"] or not meta.get("guide_verified"):
                failed.append(name)
        elif not row["current_real"]:
            warnings.append(f"Alternate feed {name} has generic current EPG; no affiliate substitution.")
    for key in sorted(configured-seen):
        warnings.append(f"Configured priority station {key} is not present in this publication.")
    return failed, warnings


def check_once(base, expected, deadline):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        download(base+"/main/.schedule/publication.json", d/"manifest.json", 100000, deadline)
        manifest = json.loads((d/"manifest.json").read_text())
        now = dt.datetime.now(dt.timezone.utc)
        check_age(manifest["verified_at"], now, dt.timedelta(hours=2), "Publication")
        check_age(manifest["guide_built_at"], now, dt.timedelta(hours=24), "Full guide rebuild")
        download(base+"/main/ledger.m3u", d/"ledger.m3u", 95*1024*1024, deadline)
        download(expected, d/"ledger.xml.gz", 95*1024*1024, deadline)
        download(base+"/main/.schedule/publication.json", d/"manifest-after.json", 100000, deadline)
        if (d/"manifest.json").read_bytes() != (d/"manifest-after.json").read_bytes():
            raise ValueError("Publication changed during integrity verification")
        # Compare bytes before the expensive parser. A propagation mismatch is
        # not a malformed or stale guide, and merits a bounded retry.
        for file, field in (("ledger.m3u","playlist_sha256"),("ledger.xml.gz","guide_sha256")):
            if vp.digest(d/file) != manifest[field]:
                raise ValueError("Public bytes differ from verified publication manifest")
        data = vp.validate(d/"ledger.m3u", d/"ledger.xml.gz", expected, strict=True)
        for field in ("channels","guide_channels","programmes","invalid_intervals","overlaps"):
            if data[field] != manifest[field]:
                raise ValueError(f"Verified publication count mismatch: {field}")
        if "group_counts" in manifest and data["group_counts"] != manifest["group_counts"]:
            raise ValueError("Verified publication group counts do not match")
        failed, warnings = priority_quality(data, manifest)
        for warning in warnings:
            print("::warning::"+warning, file=sys.stderr)
        print(json.dumps(data, indent=2))
        if failed:
            raise GuideQualityError("Configured priority station lacks verified current real guide: "+", ".join(failed))
        return data


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    base = f"https://raw.githubusercontent.com/{repo}"
    expected = base+"/guide/ledger.xml.gz"
    deadline = time.monotonic()+MAX_SECONDS
    for i in range(MAX_ATTEMPTS):
        try:
            check_once(base, expected, deadline)
            return 0
        except GuideQualityError as err:
            # The same verified bytes will not improve on another immediate
            # read. Report the real quality issue and let recovery evaluate it.
            print(f"::error::EPG quality: {err}", file=sys.stderr)
            return 1
        except Exception as err:
            print(f"Public integrity attempt {i+1}/{MAX_ATTEMPTS}: {type(err).__name__}: {input_safety.redacted(err)}", file=sys.stderr)
            remaining = deadline-time.monotonic()
            if i+1 < MAX_ATTEMPTS and remaining > 35:
                time.sleep(30)
            else:
                break
    print("::error::Public playlist/guide availability, freshness or integrity check failed.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
