#!/usr/bin/env python3
"""Merge the playlists listed in playlists.txt into one M3U file (ledger.m3u).

- Each line of playlists.txt is "Source Label | Playlist URL".
- Each channel keeps the group-title from its own playlist.
- Each channel gets a source="<Source Label>" attribute, and the file header
  lists every merged playlist, so you can tell where a channel came from.
- Fetches each source with retries. If a fetch fails or returns no channels,
  the last good copy in cache/ is used.
- Removes duplicate stream URLs (first occurrence wins). Optional tvg-id
  duplicate removal (DEDUPE_BY_ID=1).
- Sources can be URLs or paths to .m3u files in this repo. Handles gzip,
  a UTF-8 BOM and Windows line endings.
- Carries over EPG links (x-tvg-url / url-tvg) from the source playlists.
- Writes a per-source report to the GitHub Actions run summary.
- Optional label filter (SKIP_LABELS) and dead-link check (CHECK_LINKS).
- If the link check would drop more than half the channels, its result is
  ignored (that points to a network problem on the runner, not dead streams).
- Writes the output only when its content changed.

Environment variables (all optional):
  SOURCES_FILE   default "playlists.txt"
  OUTPUT         default "ledger.m3u"
  CACHE_DIR      default "cache"
  CHECK_LINKS    "1" to drop streams that are clearly dead, default "0".
                 Uses ffprobe (FFmpeg) when installed: it opens each stream
                 and confirms it holds audio or video. Without ffprobe, only
                 an HTTP check is done.
  STRIKES        a stream is dropped after this many dead checks in a row,
                 default "2". Kept again as soon as it passes.
  LINK_TIMEOUT   seconds per link check, default "10"
  LINK_BUDGET    total seconds for the link check, default "240". Streams not
                 checked in time are kept.
  DEDUPE_BY_ID   "1" to also drop channels whose tvg-id was already seen, default "0"
  SKIP_LABELS    comma list of name labels to drop, e.g. "Not 24/7,Geo-blocked"
  MAX_DEAD_RATIO ignore the link check if it marks more than this share of
                 channels dead, default "0.5"
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import subprocess
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

SOURCES_FILE = Path(os.getenv("SOURCES_FILE", "playlists.txt"))
OUTPUT = Path(os.getenv("OUTPUT", "ledger.m3u"))
# GitHub rejects files over 100 MB.
MAX_OUTPUT_BYTES = 95 * 1024 * 1024
CACHE_DIR = Path(os.getenv("CACHE_DIR", "cache"))
CHECK_LINKS = os.getenv("CHECK_LINKS", "0") == "1"
LINK_TIMEOUT = float(os.getenv("LINK_TIMEOUT", "10"))
LINK_BUDGET = float(os.getenv("LINK_BUDGET", "240"))
DEDUPE_BY_ID = os.getenv("DEDUPE_BY_ID", "0") == "1"
SKIP_LABELS = [s.strip().lower() for s in os.getenv("SKIP_LABELS", "").split(",") if s.strip()]
MAX_DEAD_RATIO = float(os.getenv("MAX_DEAD_RATIO", "0.5"))
STRIKES = max(1, int(os.getenv("STRIKES", "2")))
HEALTH_FILE = Path(os.getenv("HEALTH_FILE", ".schedule/health.json"))
FFPROBE = shutil.which("ffprobe")
FETCH_TIMEOUT = 30
FETCH_RETRIES = 3
LINK_WORKERS = 16 if FFPROBE else 32
FETCH_WORKERS = 8
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# HTTP codes that mean the stream is gone. Other errors (401, 403, 429, 5xx)
# are often geo, referrer or load related, so those streams are kept.
DEAD_STATUS = {404, 410}

ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
EPG_RE = re.compile(r'(?:x-tvg-url|url-tvg)="([^"]*)"')
REPO_ROOT = Path(__file__).resolve().parent.parent


def name_start(extinf: str) -> int:
    """Index of the comma that starts the display name in an #EXTINF line."""
    last = None
    for last in ATTR_RE.finditer(extinf):
        pass
    return extinf.find(",", last.end() if last else len("#EXTINF:"))


@dataclass
class Entry:
    extinf: str
    url: str
    options: list[str] = field(default_factory=list)

    def attr(self, name: str) -> str:
        for key, value in ATTR_RE.findall(self.extinf):
            if key == name:
                return value
        return ""

    @property
    def name(self) -> str:
        i = name_start(self.extinf)
        return self.extinf[i + 1:].strip() if i != -1 else ""

    def headers(self) -> dict[str, str]:
        """Request headers the player would send, taken from the entry."""
        headers = {"User-Agent": self.attr("http-user-agent") or USER_AGENT}
        referrer = self.attr("http-referrer")
        for opt in self.options:
            if opt.startswith("#EXTVLCOPT:http-referrer="):
                referrer = opt.split("=", 1)[1]
            elif opt.startswith("#EXTVLCOPT:http-user-agent="):
                headers["User-Agent"] = opt.split("=", 1)[1]
        # Kodi style: url|referer=...&user-agent=...
        if "|" in self.url:
            for pair in self.url.split("|", 1)[1].split("&"):
                key, _, value = pair.partition("=")
                key = key.strip().lower()
                if key in ("referer", "referrer"):
                    referrer = value
                elif key == "user-agent":
                    headers["User-Agent"] = value
                elif key == "origin":
                    headers["Origin"] = value
        if referrer:
            headers["Referer"] = referrer
        return headers

    def render(self) -> str:
        return "\n".join([self.extinf, *self.options, self.url])


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def decode(data: bytes) -> str:
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8-sig", errors="replace")


def fetch(url: str) -> str:
    # A source without a scheme is a path to a file in this repo.
    if "://" not in url:
        path = (REPO_ROOT / url).resolve()
        try:
            text = decode(path.read_bytes())
        except OSError as err:
            raise RuntimeError(f"cannot read {url}: {err}") from err
        if "#EXTINF" not in text:
            raise RuntimeError(f"{url} is not an M3U playlist")
        return text
    last_err: Exception | None = None
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                text = decode(resp.read())
            if "#EXTINF" not in text:
                raise ValueError("response is not an M3U playlist")
            return text
        except (urllib.error.URLError, TimeoutError, ValueError, OSError, EOFError) as err:
            last_err = err
            log(f"  attempt {attempt}/{FETCH_RETRIES} failed for {url}: {err}")
            if attempt < FETCH_RETRIES:
                time.sleep(2 * attempt)
    raise RuntimeError(f"giving up on {url}: {last_err}")


def read_sources() -> list[tuple[str, str]]:
    """Return (label, url) pairs from the sources file."""
    sources: list[tuple[str, str]] = []
    for n, raw in enumerate(SOURCES_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" not in line:
            log(f"{SOURCES_FILE}:{n}: expected 'Source Label | URL', skipping: {line}")
            continue
        title, url = (part.strip() for part in line.split("|", 1))
        if not title or not url:
            log(f"{SOURCES_FILE}:{n}: missing title or URL, skipping")
            continue
        title = title.replace('"', "'")
        if (title, url) in sources:
            log(f"{SOURCES_FILE}:{n}: same label and URL listed twice, skipping")
            continue
        sources.append((title, url))
    return sources


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "source"


def url_hash(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:8]


def cache_name(title: str, url: str) -> str:
    """Cache file per URL. The label is only there to make the name readable."""
    return f"{slug(title)}-{url_hash(url)}.m3u"


def find_cache(title: str, url: str) -> Path | None:
    """The cached copy for a URL, even if its label was renamed."""
    exact = CACHE_DIR / cache_name(title, url)
    if exact.exists():
        return exact
    matches = sorted(CACHE_DIR.glob(f"*-{url_hash(url)}.m3u")) if CACHE_DIR.is_dir() else []
    return matches[0] if matches else None


def prune_cache(sources: list[tuple[str, str]]) -> None:
    """Delete cached copies of playlists that are no longer listed."""
    if not CACHE_DIR.is_dir():
        return
    keep = {url_hash(u) for _, u in sources}
    for path in CACHE_DIR.glob("*.m3u"):
        if path.stem.rsplit("-", 1)[-1] not in keep:
            path.unlink()
            log(f"removed old cache file {path.name}")


def parse(text: str) -> list[Entry]:
    entries: list[Entry] = []
    current: Entry | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#EXTM3U"):
            continue
        if line.startswith("#EXTINF"):
            current = Entry(extinf=line, url="")
        elif line.startswith("#"):
            if current is not None:
                current.options.append(line)
        elif current is not None:
            current.url = line
            entries.append(current)
            current = None
    return entries


def load_source(title: str, url: str) -> tuple[list[Entry], str, str] | None:
    """Return (entries, raw text, status) or None."""
    cache_file = CACHE_DIR / cache_name(title, url)
    try:
        text = fetch(url)
        entries = parse(text)
        if not entries:
            raise RuntimeError(f"{url} returned no channels")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for old in CACHE_DIR.glob(f"*-{url_hash(url)}.m3u"):
            if old != cache_file:
                old.unlink()
        cache_file.write_text(text, encoding="utf-8")
        log(f"fetched {title}: {len(entries)} channels")
        return entries, text, "fetched"
    except RuntimeError as err:
        log(str(err))
        cached = find_cache(title, url)
        if cached is not None:
            text = cached.read_text(encoding="utf-8")
            entries = parse(text)
            log(f"using cached copy for {title}: {len(entries)} channels")
            return entries, text, "FAILED, used cached copy"
        log(f"no cache for {title}; skipping")
        return None


SOURCE_RE = re.compile(r'\s*source="[^"]*"')


def tag_source(entry: Entry, label: str) -> None:
    """Add source="<label>" to the #EXTINF attributes. Players ignore it."""
    extinf = SOURCE_RE.sub("", entry.extinf)
    comma = name_start(extinf)
    if comma == -1:
        entry.extinf = f'{extinf} source="{label}",'
    else:
        entry.extinf = f'{extinf[:comma].rstrip()} source="{label}"{extinf[comma:]}'




ALIVE, DEAD, UNKNOWN = "alive", "dead", "unknown"

# ffprobe messages that prove a stream is broken. Anything else (403, 5xx,
# timeouts) is often geo, referrer or load related, so it counts as unknown.
FFPROBE_DEAD = (
    "404 not found",
    "410 gone",
    "invalid data found when processing input",
    "connection refused",
    "failed to resolve hostname",
    "name or service not known",
    "no such file or directory",
)


def check_ffprobe(entry: Entry) -> tuple[str, str]:
    url = entry.url.split("|", 1)[0]
    headers = entry.headers()
    cmd = [
        FFPROBE, "-v", "error", "-hide_banner",
        "-rw_timeout", str(int(LINK_TIMEOUT * 1_000_000)),
        "-analyzeduration", "3000000", "-probesize", "2000000",
        "-show_entries", "stream=codec_type", "-of", "csv=p=0",
    ]
    if url.startswith(("http://", "https://")):
        cmd += ["-user_agent", headers.pop("User-Agent", USER_AGENT)]
        extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        if extra:
            cmd += ["-headers", extra]
    cmd += ["-i", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=LINK_TIMEOUT + 10)
    except subprocess.TimeoutExpired:
        return UNKNOWN, "timeout"
    if proc.returncode == 0 and proc.stdout.strip():
        return ALIVE, ""
    reason = " ".join(proc.stderr.split())[-160:]
    if proc.returncode == 0:
        # Opened but empty. Geo-restricted streams often answer datacenter
        # IPs (like GitHub's) this way, so this cannot prove the stream is dead.
        return UNKNOWN, "no audio or video"
    err = proc.stderr.lower()
    return (DEAD if any(sig in err for sig in FFPROBE_DEAD) else UNKNOWN), reason


def check_http(entry: Entry) -> tuple[str, str]:
    url = entry.url.split("|", 1)[0]
    if not url.startswith(("http://", "https://")):
        return UNKNOWN, "not http"
    headers = entry.headers()
    headers["Range"] = "bytes=0-2047"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=LINK_TIMEOUT) as resp:
            ctype = resp.headers.get("Content-Type", "").lower()
            head = resp.read(2048).lstrip()[:200].lower()
        # A web page where a stream should be is an offline or error page.
        if "text/html" in ctype or head.startswith((b"<!doctype", b"<html")):
            return DEAD, "web page instead of stream"
        return ALIVE, ""
    except urllib.error.HTTPError as err:
        return (DEAD if err.code in DEAD_STATUS else UNKNOWN), f"HTTP {err.code}"
    except urllib.error.URLError as err:
        reason = err.reason
        dead = isinstance(reason, (socket.gaierror, ConnectionRefusedError))
        return (DEAD if dead else UNKNOWN), str(reason)
    except Exception as err:
        return UNKNOWN, str(err)


def check_stream(entry: Entry) -> tuple[str, str]:
    try:
        return check_ffprobe(entry) if FFPROBE else check_http(entry)
    except Exception as err:
        return UNKNOWN, str(err)


def load_health() -> dict[str, int]:
    try:
        data = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
        return {k: int(v) for k, v in data.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def save_health(health: dict[str, int]) -> None:
    body = json.dumps(dict(sorted(health.items())), indent=0) + "\n"
    if HEALTH_FILE.exists() and HEALTH_FILE.read_text(encoding="utf-8") == body:
        return
    HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    HEALTH_FILE.write_text(body, encoding="utf-8")


def write_summary(rows: list[tuple[str, str, int, int, int]], total: int, note: str) -> None:
    """Add a per-source table to the GitHub Actions run summary page."""
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = [
        "### Sync",
        "",
        f"**{total} channels.** {note}",
        "",
        "| Source | Status | In source | Kept | Dead links removed |",
        "|---|---|---|---|---|",
    ]
    for label, status, found, kept, dead in rows:
        lines.append(f"| {label} | {status} | {found} | {kept} | {dead} |")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    sources = read_sources()
    if not sources:
        log(f"no playlists listed in {SOURCES_FILE}")
        write_summary([], 0, f"No playlists listed in {SOURCES_FILE}.")
        return 1

    merged: list[tuple[int, Entry]] = []
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    epg_urls: list[str] = []
    status = ["FAILED, no cache"] * len(sources)
    found = [0] * len(sources)
    skipped_dupes = skipped_labels = 0

    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        results = list(pool.map(lambda src: load_source(*src), sources))
    prune_cache(sources)

    for order, (title, url) in enumerate(sources):
        loaded = results[order]
        if loaded is None:
            continue
        entries, text, status[order] = loaded
        found[order] = len(entries)
        header_line = next((ln for ln in text.splitlines() if ln.startswith("#EXTM3U")), "")
        for epg in EPG_RE.findall(header_line):
            for one in epg.split(","):
                if one.strip() and one.strip() not in epg_urls:
                    epg_urls.append(one.strip())
        for entry in entries:
            if SKIP_LABELS and any(f"[{label}]" in entry.name.lower() for label in SKIP_LABELS):
                skipped_labels += 1
                continue
            url_key = entry.url.split("|", 1)[0]
            tvg_id = entry.attr("tvg-id") if DEDUPE_BY_ID else ""
            if url_key in seen_urls or (tvg_id and tvg_id in seen_ids):
                skipped_dupes += 1
                continue
            seen_urls.add(url_key)
            if tvg_id:
                seen_ids.add(tvg_id)
            tag_source(entry, title)
            merged.append((order, entry))

    log(f"removed {skipped_dupes} duplicates, {skipped_labels} by label")
    sources_ok = sum(1 for st in status if not st.startswith("FAILED, no"))

    if sources_ok == 0:
        log("no sources available; leaving existing output untouched")
        write_summary([(t, status[i], 0, 0, 0) for i, (t, _) in enumerate(sources)], 0,
                      "Every source failed. The existing playlist was left unchanged.")
        return 1

    dead_counts = [0] * len(sources)
    note = ""
    if CHECK_LINKS:
        log(f"checking {len(merged)} streams with {'ffprobe' if FFPROBE else 'HTTP only (ffprobe not found)'}")
        pool = ThreadPoolExecutor(max_workers=LINK_WORKERS)
        futures = [pool.submit(check_stream, entry) for _, entry in merged]
        done, pending = wait(futures, timeout=LINK_BUDGET)
        pool.shutdown(wait=False, cancel_futures=True)
        # Unfinished checks count as unknown.
        results = [f.result() if f in done else (UNKNOWN, "not checked in time") for f in futures]
        verdicts = [v for v, _ in results]
        if pending:
            msg = f"Link check hit its {int(LINK_BUDGET)}s limit; {len(pending)} streams were kept unchecked."
            log(msg)
            note = msg
        tally = {v: verdicts.count(v) for v in (ALIVE, DEAD, UNKNOWN)}
        log(f"link check: {tally[ALIVE]} alive, {tally[DEAD]} dead, {tally[UNKNOWN]} unknown")
        if merged and tally[DEAD] > len(merged) * MAX_DEAD_RATIO:
            msg = f"Link check marked {tally[DEAD]} of {len(merged)} dead, so it was ignored this run."
            log(msg)
            note = (note + " " + msg).strip()
        else:
            health = load_health()
            new_health: dict[str, int] = {}
            keep: list[tuple[int, Entry]] = []
            for item, (verdict, reason) in zip(merged, results):
                key = item[1].url.split("|", 1)[0]
                strikes = health.get(key, 0)
                if verdict == DEAD:
                    strikes = min(strikes + 1, STRIKES)
                    log(f"  dead ({strikes}/{STRIKES}): [{sources[item[0]][0]}] {item[1].name}: {reason}")
                elif verdict == ALIVE:
                    strikes = 0
                if strikes:
                    new_health[key] = strikes
                if strikes >= STRIKES:
                    dead_counts[item[0]] += 1
                    pass
                else:
                    keep.append(item)
            merged = keep
            save_health(new_health)
            log(f"dropped {sum(dead_counts)} streams; {len(new_health)} streams have strikes")

    # Sources keep the order of playlists.txt; channels are A to Z inside each source.
    merged.sort(key=lambda item: (item[0], item[1].name.lower()))
    kept = [0] * len(sources)
    for order, _ in merged:
        kept[order] += 1

    first = "#EXTM3U"
    if epg_urls:
        first += f' x-tvg-url="{",".join(epg_urls)}"'
    header = [first]
    for i, (title, url) in enumerate(sources):
        header.append(f"# source: {title} | {kept[i]} channels | {url}")
    content = "\n".join(header) + "\n" + "\n".join(entry.render() for _, entry in merged) + "\n"

    size = len(content.encode("utf-8"))
    if size > MAX_OUTPUT_BYTES:
        msg = f"Output would be {size // (1024 * 1024)} MB, over GitHub's 100 MB file limit. Kept the old file."
        log(msg)
        write_summary([], len(merged), msg)
        return 1

    old = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    if old == content:
        log(f"no changes ({len(merged)} channels)")
        note = (note + " No changes since the last run.").strip()
    else:
        OUTPUT.write_text(content, encoding="utf-8")
        log(f"wrote {OUTPUT} with {len(merged)} channels from {sources_ok}/{len(sources)} sources")
    write_summary(
        [(t, status[i], found[i], kept[i], dead_counts[i]) for i, (t, _) in enumerate(sources)],
        len(merged), note,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
