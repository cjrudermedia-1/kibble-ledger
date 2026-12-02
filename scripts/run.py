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
  WINDOW         number of recent checks remembered per stream, default "6".
  MAX_FAILS      a stream is left out if more than this many of its recent
                 checks failed, default "1". Catches streams that flap
                 between working and failing. A stream must pass its first
                 check to be added.
  NEW_CLEAN      a stream with fewer than this many checks must have no
                 failures at all, default "3".
  DECODE_SECONDS seconds of video ffmpeg must actually decode, default "4".
  STRICT         "1" to also fail streams that cannot be verified (403,
                 5xx, timeouts, no audio or video), default "1".
  MIN_SPEED      HLS segments must download at least this many times faster
                 than they play, default "2.0". Lower means laggier.
  MAX_STARTUP    seconds from first request to a full segment, default "8".
  CHECK_FROZEN   "1" to fail live streams whose playlist stops advancing,
                 default "1".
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
import random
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
from urllib.parse import urljoin
from dataclasses import dataclass, field
from pathlib import Path

SOURCES_FILE = Path(os.getenv("SOURCES_FILE", "playlists.txt"))
OUTPUT = Path(os.getenv("OUTPUT", "ledger.m3u"))
# GitHub rejects files over 100 MB.
MAX_OUTPUT_BYTES = 95 * 1024 * 1024
CACHE_DIR = Path(os.getenv("CACHE_DIR", "cache"))
CHECK_LINKS = os.getenv("CHECK_LINKS", "0") == "1"
LINK_TIMEOUT = float(os.getenv("LINK_TIMEOUT", "10"))
LINK_BUDGET = float(os.getenv("LINK_BUDGET", "420"))
DEDUPE_BY_ID = os.getenv("DEDUPE_BY_ID", "0") == "1"
SKIP_LABELS = [s.strip().lower() for s in os.getenv("SKIP_LABELS", "").split(",") if s.strip()]
MAX_DEAD_RATIO = float(os.getenv("MAX_DEAD_RATIO", "0.5"))
STRICT = os.getenv("STRICT", "1") == "1"
MIN_SPEED = float(os.getenv("MIN_SPEED", "2.0"))
MAX_STARTUP = float(os.getenv("MAX_STARTUP", "8"))
CHECK_FROZEN = os.getenv("CHECK_FROZEN", "1") == "1"
MAX_SEGMENT_BYTES = 40 * 1024 * 1024
HEALTH_FILE = Path(os.getenv("HEALTH_FILE", ".schedule/health.json"))
FFPROBE = shutil.which("ffprobe")
FFMPEG = shutil.which("ffmpeg")
WINDOW = max(2, int(os.getenv("WINDOW", "6")))
MAX_FAILS = max(0, int(os.getenv("MAX_FAILS", "1")))
NEW_CLEAN = max(1, int(os.getenv("NEW_CLEAN", "3")))
DECODE_SECONDS = float(os.getenv("DECODE_SECONDS", "4"))
FETCH_TIMEOUT = 30
FETCH_RETRIES = 3
LINK_WORKERS = 24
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


SLOW, FROZEN, BROKEN = "slow", "frozen", "broken"

FRAME_RE = re.compile(r"^frame=(\d+)", re.M)
OUT_RE = re.compile(r"^out_time_us=(\d+)", re.M)


def check_decode(entry: Entry) -> tuple[str, str]:
    """Decode a few seconds like a player would; the picture must render."""
    url = entry.url.split("|", 1)[0]
    headers = entry.headers()
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-v", "error",
           "-rw_timeout", str(int(LINK_TIMEOUT * 1_000_000))]
    if url.startswith(("http://", "https://")):
        cmd += ["-user_agent", headers.pop("User-Agent", USER_AGENT)]
        extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        if extra:
            cmd += ["-headers", extra]
    cmd += ["-i", url, "-t", str(DECODE_SECONDS), "-map", "0:v:0?", "-map", "0:a:0?",
            "-f", "null", "-progress", "pipe:1", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=LINK_TIMEOUT + DECODE_SECONDS + 15)
    except subprocess.TimeoutExpired:
        return UNKNOWN, "decode timed out"
    frames = max((int(n) for n in FRAME_RE.findall(proc.stdout)), default=0)
    decoded_us = max((int(n) for n in OUT_RE.findall(proc.stdout)), default=0)
    if decoded_us <= 0 and "does not contain any stream" in proc.stderr:
        return UNKNOWN, "no audio or video track found"
    if decoded_us <= 0:
        tail = " ".join(proc.stderr.split())[-140:] or "nothing decoded"
        return BROKEN, f"could not decode: {tail}"
    clean_end = proc.returncode == 0 and not proc.stderr.strip()
    if decoded_us < DECODE_SECONDS * 1_000_000 * 0.5 and not clean_end:
        return BROKEN, f"only {decoded_us / 1e6:.1f}s decoded of {DECODE_SECONDS:g}s"
    return ALIVE, f"{frames} frames"

INF_RE = re.compile(r"#EXTINF:\s*([\d.]+)")
BW_RE = re.compile(r"BANDWIDTH=(\d+)")
SEQ_RE = re.compile(r"#EXT-X-MEDIA-SEQUENCE:\s*(\d+)")
TD_RE = re.compile(r"#EXT-X-TARGETDURATION:\s*([\d.]+)")


def http_get(url: str, headers: dict[str, str], limit: int) -> tuple[bytes, str]:
    """GET up to limit bytes. Returns (body, final URL after redirects)."""
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=LINK_TIMEOUT) as resp:
        body = resp.read(limit)
        return body, resp.geturl()


def media_segments(text: str, base: str) -> list[tuple[float, str]]:
    segs: list[tuple[float, str]] = []
    dur = None
    for line in text.splitlines():
        line = line.strip()
        m = INF_RE.match(line)
        if m:
            dur = float(m.group(1))
        elif line and not line.startswith("#") and dur is not None:
            segs.append((dur, urljoin(base, line)))
            dur = None
    return segs


def check_hls_quality(entry: Entry) -> tuple[str, str]:
    """Measure what a player sees: startup time, download speed against
    playback speed for the highest-quality variant, and whether a live
    playlist keeps advancing."""
    url = entry.url.split("|", 1)[0]
    headers = entry.headers()
    t0 = time.monotonic()
    body, base = http_get(url, headers, 512_000)
    text = decode(body)
    if not text.lstrip().startswith("#EXTM3U"):
        return ALIVE, "not HLS"  # progressive stream; ffprobe already confirmed it plays
    if "#EXT-X-STREAM-INF" in text:
        variants: list[tuple[int, str]] = []
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                bw = BW_RE.search(line)
                nxt = next((l.strip() for l in lines[i + 1:] if l.strip() and not l.startswith("#")), "")
                if nxt:
                    variants.append((int(bw.group(1)) if bw else 0, urljoin(base, nxt)))
        if not variants:
            return DEAD, "master playlist has no variants"
        media_url = max(variants)[1]  # the quality a player climbs to
        body, base = http_get(media_url, headers, 2_000_000)
        text = decode(body)
    else:
        media_url = url
    if "#EXT-X-BYTERANGE" in text:
        return ALIVE, ""  # rare layout; playability already confirmed by ffprobe
    segs = media_segments(text, base)
    if not segs:
        return DEAD, "playlist has no segments"
    live = "#EXT-X-ENDLIST" not in text
    seq0 = SEQ_RE.search(text)
    td = TD_RE.search(text)
    target = float(td.group(1)) if td else max(d for d, _ in segs)

    # Two consecutive segments near the live edge, like a player buffering.
    picks = segs[-3:-1] if len(segs) >= 3 else segs[-2:] if len(segs) >= 2 else segs[-1:]
    total_dur = total_dl = 0.0
    total_bytes = 0
    worst = float("inf")
    startup = 0.0
    for n, (dur, seg_url) in enumerate(picks):
        t1 = time.monotonic()
        data, _ = http_get(seg_url, headers, MAX_SEGMENT_BYTES)
        dl = max(time.monotonic() - t1, 0.001)
        if n == 0:
            startup = time.monotonic() - t0
        if not data:
            return DEAD, "empty segment"
        total_dur += dur
        total_dl += dl
        total_bytes += len(data)
        worst = min(worst, dur / dl)
    speed = total_dur / total_dl
    mbps = total_bytes * 8 / total_dl / 1e6
    if speed < MIN_SPEED or worst < MIN_SPEED * 0.75:
        return SLOW, (f"segments download at {speed:.1f}x playback speed (slowest {worst:.1f}x, "
                      f"{mbps:.1f} Mbps), need {MIN_SPEED:g}x")
    if startup > MAX_STARTUP:
        return SLOW, f"took {startup:.1f}s to load the first segment, limit {MAX_STARTUP:g}s"

    if live and CHECK_FROZEN:
        wait_for = min(max(target * 1.5, 4), 15) - (time.monotonic() - t0)
        if wait_for > 0:
            time.sleep(wait_for)
        body2, base2 = http_get(media_url, headers, 2_000_000)
        text2 = decode(body2)
        seq1 = SEQ_RE.search(text2)
        segs2 = media_segments(text2, base2)
        moved = (seq0 and seq1 and int(seq1.group(1)) > int(seq0.group(1))) or (
            segs2 and segs2[-1][1] != segs[-1][1]
        )
        if not moved:
            return FROZEN, f"live playlist did not advance in {min(max(target * 1.5, 4), 15):.0f}s"
    return ALIVE, f"{speed:.1f}x, {mbps:.1f} Mbps, start {startup:.1f}s"


def check_stream(entry: Entry) -> tuple[str, str]:
    try:
        verdict, reason = check_ffprobe(entry) if FFPROBE else check_http(entry)
    except Exception as err:
        return UNKNOWN, str(err)
    if verdict != ALIVE:
        return verdict, reason
    if FFMPEG:
        verdict, reason = check_decode(entry)
        if verdict != ALIVE:
            return verdict, reason
    url = entry.url.split("|", 1)[0]
    if not url.startswith(("http://", "https://")):
        return verdict, reason
    try:
        return check_hls_quality(entry)
    except urllib.error.HTTPError as err:
        return (DEAD if err.code in DEAD_STATUS else UNKNOWN), f"quality check: HTTP {err.code}"
    except UnicodeError:
        return ALIVE, "not HLS"
    except Exception as err:
        return UNKNOWN, f"quality check: {err}"


def is_failure(verdict: str) -> bool:
    if verdict in (DEAD, SLOW, FROZEN, BROKEN):
        return True
    return STRICT and verdict == UNKNOWN


def load_health() -> dict[str, dict]:
    try:
        data = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, dict] = {}
    for k, v in data.items() if isinstance(data, dict) else []:
        if isinstance(v, dict) and "h" in v:
            out[k] = v
        elif isinstance(v, dict):  # older format: fail/pass counters
            out[k] = {"h": "F" * min(int(v.get("f", 0)) or (2 if v.get("bad") else 0), WINDOW) or "P",
                      **({"why": v["why"]} if "why" in v else {})}
        elif isinstance(v, int):  # oldest format: strike count
            out[k] = {"h": "F" * min(v, WINDOW) or "P"}
    return out


def is_good(history: str) -> bool:
    """history: recent results, oldest first, P = pass, F = fail."""
    if not history:
        return False
    fails = history.count("F")
    if len(history) < NEW_CLEAN:
        return fails == 0
    return fails <= MAX_FAILS


def save_health(health: dict[str, dict]) -> None:
    body = json.dumps(dict(sorted(health.items())), indent=0, sort_keys=True) + "\n"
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
        health = load_health()
        # Check streams with no record first, then known-bad, then the rest at
        # random, so very large lists are fully covered over a few runs.
        order = list(range(len(merged)))
        random.shuffle(order)
        def priority(i: int) -> int:
            rec = health.get(merged[i][1].url.split("|", 1)[0])
            return 0 if rec is None else (1 if "F" in rec.get("h", "") else 2)
        order.sort(key=priority)
        log(f"checking {len(merged)} streams with {'ffprobe' if FFPROBE else 'HTTP only (ffprobe not found)'}"
            f"{', strict' if STRICT else ''}")
        pool = ThreadPoolExecutor(max_workers=LINK_WORKERS)
        futures = {i: pool.submit(check_stream, merged[i][1]) for i in order}
        done, pending = wait(futures.values(), timeout=LINK_BUDGET)
        pool.shutdown(wait=False, cancel_futures=True)
        results = [futures[i].result() if futures[i] in done else (None, "not checked in time")
                   for i in range(len(merged))]
        if pending:
            msg = f"Link check hit its {int(LINK_BUDGET)}s limit; {len(pending)} streams were not checked this run."
            log(msg)
            note = msg
        verdicts = [v for v, _ in results if v is not None]
        tally = {v: verdicts.count(v) for v in (ALIVE, DEAD, SLOW, FROZEN, UNKNOWN)}
        log("link check: " + ", ".join(f"{n} {v}" for v, n in tally.items()))
        if merged and tally[DEAD] > len(merged) * MAX_DEAD_RATIO:
            msg = (f"Link check marked {tally[DEAD]} of {len(merged)} dead, which points to a network "
                   f"problem on the runner. Kept the previous playlist.")
            log(msg)
            if OUTPUT.exists():
                write_summary([], 0, msg)
                return 0
            # First ever run: nothing to fall back on, so publish unchecked.
            note = (note + " " + msg + " No previous playlist, so streams were published unchecked.").strip()
            keep = list(merged)
        else:
            new_health: dict[str, dict] = {}
            keep = []
            for item, (verdict, reason) in zip(merged, results):
                key = item[1].url.split("|", 1)[0]
                rec = dict(health.get(key) or {})
                hist = rec.get("h", "")
                was_good = is_good(hist)
                if verdict is not None:
                    failed = is_failure(verdict)
                    hist = (hist + ("F" if failed else "P"))[-WINDOW:]
                    if failed:
                        rec["why"] = f"{verdict}: {reason}"[:200]
                        log(f"  {verdict} ({hist.count('F')}/{len(hist)} recent fails): "
                            f"[{sources[item[0]][0]}] {item[1].name}: {reason}")
                    elif "F" not in hist:
                        rec.pop("why", None)
                rec["h"] = hist
                good = is_good(hist)
                if good and not was_good and len(hist) > 1:
                    log(f"  back in: [{sources[item[0]][0]}] {item[1].name}")
                if good:
                    keep.append(item)
                else:
                    dead_counts[item[0]] += 1
                if hist:
                    new_health[key] = {k: rec[k] for k in ("h", "why") if k in rec}
            save_health(new_health)
        merged = keep
        log(f"left out {sum(dead_counts)} streams")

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

    if not merged and OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8").count("#EXTINF"):
        msg = "No streams passed this run. Kept the previous playlist instead of publishing an empty one."
        log(msg)
        write_summary([], 0, msg)
        return 1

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
