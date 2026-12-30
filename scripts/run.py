#!/usr/bin/env python3
"""Merge the playlists listed in playlists.txt into one M3U file (ledger.m3u).

- Each line of playlists.txt is "Source Label | Playlist URL".
- Each channel is filed under one shared category (scripts/categories.py),
  written as its group-title. Categories are A to Z (Other last) and
  channels are A to Z inside each category.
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
                 Uses FFmpeg when installed: it opens each stream and decodes
                 real audio/video. Without FFmpeg, only an HTTP check is done.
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
  LINK_BUDGET    seconds a check run (or shard) may spend, default "1200".
  LINK_WORKERS   streams checked at once per run or shard, default "48".
  PER_HOST       streams checked at once per server, default "8", so one
                 server is not flooded and does not start refusing.
  RETRY_FAILURES "1" to re-test every failed stream once before counting it,
                 default "1". Filters out one-off network blips.

Stages (for splitting checks across parallel GitHub jobs):
  run.py                         fetch, check and publish in one go
  run.py --stage fetch           write work/prep.json
  run.py --stage check --shard I --shards N
                                 check every Nth stream, write work/results-I.json
  run.py --stage publish         read work/*.json, update health, write output
  DEDUPE_BY_ID   "1" to also drop channels whose tvg-id was already seen, default "0"
  SKIP_LABELS    comma list of name labels to drop, e.g. "Not 24/7,Geo-blocked"
  MAX_DEAD_RATIO ignore the link check if it marks more than this share of
                 channels dead, default "0.5"
"""

from __future__ import annotations

import gzip
import datetime as dt
import math
import hashlib
import argparse
import fnmatch
import json
import threading
import random
import shutil
import subprocess
import os
import re
import socket
import sync_policy
import lineup_policy
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urlsplit, unquote
from urllib.parse import urljoin
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import categories  # noqa: E402  (same folder)
import events  # noqa: E402
import event_time  # noqa: E402
import input_safety  # noqa: E402

SOURCES_FILE = Path(os.getenv("SOURCES_FILE", "playlists.txt"))
# A failing channel that played within this many hours stays listed under
# "Not Working" so scheduled TiviMate recordings still find it.
KEEP_LISTED_H = float(os.getenv("KEEP_LISTED_H", "24"))
LINEUP_FILE = Path(os.getenv("LINEUP_FILE", "lineup.txt"))
OUTPUT = Path(os.getenv("OUTPUT", "ledger.m3u"))
# GitHub rejects files over 100 MB.
MAX_OUTPUT_BYTES = 95 * 1024 * 1024
CACHE_DIR = Path(os.getenv("CACHE_DIR", "cache"))
CHECK_LINKS = os.getenv("CHECK_LINKS", "0") == "1"
LINK_TIMEOUT = float(os.getenv("LINK_TIMEOUT", "10"))
LINK_BUDGET = float(os.getenv("LINK_BUDGET", "1200"))
DEDUPE_BY_ID = os.getenv("DEDUPE_BY_ID", "0") == "1"
SKIP_LABELS = [s.strip().lower() for s in os.getenv("SKIP_LABELS", "").split(",") if s.strip()]
MAX_DEAD_RATIO = float(os.getenv("MAX_DEAD_RATIO", "0.5"))
MIN_CHECK_COVERAGE = float(os.getenv("MIN_CHECK_COVERAGE", "0.5"))
STRICT = os.getenv("STRICT", "1") == "1"
MIN_SPEED = float(os.getenv("MIN_SPEED", "2.0"))
MAX_STARTUP = float(os.getenv("MAX_STARTUP", "8"))
CHECK_FROZEN = os.getenv("CHECK_FROZEN", "1") == "1"
MAX_SEGMENT_BYTES = 40 * 1024 * 1024
HEALTH_FILE = Path(os.getenv("HEALTH_FILE", ".schedule/health.json"))
FFMPEG = shutil.which("ffmpeg")
WINDOW = max(2, int(os.getenv("WINDOW", "6")))
MAX_FAILS = max(0, int(os.getenv("MAX_FAILS", "1")))
NEW_CLEAN = max(1, int(os.getenv("NEW_CLEAN", "3")))
DECODE_SECONDS = float(os.getenv("DECODE_SECONDS", "4"))
FETCH_TIMEOUT = 30
FETCH_RETRIES = 3
LINK_WORKERS = int(os.getenv("LINK_WORKERS", "48"))
PER_HOST = max(1, int(os.getenv("PER_HOST", "8")))
DECODE_SLOTS = max(4, (os.cpu_count() or 2) * 4)
RETRY_FAILURES = os.getenv("RETRY_FAILURES", "1") == "1"
# In the workflow, a check job without FFmpeg reports its streams as "not
# checked" (they keep their last status) instead of judging them with the
# weaker HTTP-only test.
REQUIRE_FFMPEG = os.getenv("REQUIRE_FFMPEG", "0") == "1"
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
    quoted=False
    for i in range(len("#EXTINF:"),len(extinf)):
        ch=extinf[i]
        if ch=='"':quoted=not quoted
        elif ch=="," and not quoted:return i
    return -1


@dataclass
class Entry:
    extinf: str
    url: str
    options: list[str] = field(default_factory=list)

    def attr(self, name: str) -> str:
        end=name_start(self.extinf)
        if end<0:return ""
        for key, value in ATTR_RE.findall(self.extinf[:end]):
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
            if opt.startswith("#EXTVLCOPT:http-origin="):
                headers["Origin"] = opt.split("=",1)[1]
            elif opt.startswith("#EXTVLCOPT:http-referrer="):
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
        return {k:v for k,v in headers.items() if input_safety.safe_header(v)}

    def render(self) -> str:
        return "\n".join([self.extinf, *self.options, self.url])

    def rename(self, new: str) -> None:
        i = name_start(self.extinf)
        if i != -1:
            self.extinf = self.extinf[:i + 1] + new


def log(msg: str) -> None:
    print(input_safety.redacted(msg), file=sys.stderr, flush=True)


def warn(msg: str) -> None:
    """Log, and on GitHub also show the message as a yellow note on the run
    (a warning never fails the run)."""
    log(msg)
    if os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("SYNC_WARNINGS", "1") == "1":
        # stderr: the fetch step reads stdout for the stream count.
        print(f"::warning::{input_safety.redacted(msg)}", file=sys.stderr, flush=True)


def decode(data: bytes) -> str:
    return input_safety.decode_playlist(data)


def is_hls_manifest(text):
    """HLS master/media playlists describe one stream, not separate TV channels."""
    lines=text.lstrip("\ufeff \t\r\n").splitlines()
    return bool(lines and lines[0].strip()=="#EXTM3U" and any(
        re.match(r"^#EXT-X-(?:STREAM-INF|I-FRAME-STREAM-INF|TARGETDURATION|MEDIA-SEQUENCE|PART-INF|PART|MAP|PLAYLIST-TYPE|ENDLIST)(?::|$)",line.strip())
        for line in lines[1:]))

def is_playlist(text):
    return text.lstrip("\ufeff \t\r\n").startswith("#EXTM3U") and ("#EXTINF:" in text or is_hls_manifest(text))

def direct_stream(title,url):
    """Synthetic one-channel M3U; keep the original manifest URL and stable ID."""
    label=re.sub(r"^STREAM\s*:\s*","",title,flags=re.I).strip()
    if not label or not input_safety.public_url(url.split("|",1)[0]):
        raise ValueError("Direct stream requires a name and a public HTTP(S) URL")
    if not input_safety.safe_header(label):
        raise ValueError("Invalid direct stream name")
    entry=Entry("#EXTINF:-1,"+label,url)
    return [entry], "#EXTM3U\n"+entry.render()+"\n", "direct stream"

def fetch(url: str) -> str:
    # A source without a scheme is a path to a file in this repo.
    if "://" not in url:
        path = input_safety.local_path(REPO_ROOT,url)
        try:
            with path.open("rb") as stream:
                text = input_safety.decode_playlist(input_safety.read_limited(stream,input_safety.PLAYLIST_LIMIT))
        except OSError as err:
            raise RuntimeError(f"cannot read {url}: {err}") from err
        if not is_playlist(text):
            raise RuntimeError(f"{url} is not an M3U playlist")
        return text
    last_err: Exception | None = None
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            with input_safety.open_url(req, timeout=FETCH_TIMEOUT) as resp:
                text = input_safety.decode_playlist(input_safety.read_limited(resp,input_safety.PLAYLIST_LIMIT,time.monotonic()+FETCH_TIMEOUT*2))
            if not is_playlist(text):
                raise ValueError("response is not an M3U playlist")
            return text
        except (urllib.error.URLError, TimeoutError, ValueError, OSError, EOFError) as err:
            last_err = err
            log(f"  attempt {attempt}/{FETCH_RETRIES} failed for {url}: {err}")
            if attempt < FETCH_RETRIES:
                time.sleep(2 * attempt)
    raise RuntimeError(f"giving up on {url}: {last_err}")


def is_epg_label(label: str) -> bool:
    """Lines whose label starts with EPG are guide sources, not playlists."""
    return label.strip().lower().startswith("epg")


BLOCK_LABELS = {"block", "blocked", "block host", "blocked host", "block hosts", "blocked hosts"}
INLINE_COMMENT_RE = re.compile(r"\s+#.*$")


def is_block_label(label: str) -> bool:
    """Lines whose label is BLOCK name a stream host to leave out of every playlist."""
    return " ".join(label.strip().lower().split()) in BLOCK_LABELS


def normalize_url(value: str) -> str:
    """Accept a URL typed without https://, but keep repo file paths as they are."""
    value = value.strip().strip("<>").strip()
    if "://" in value or not value:
        return value
    if (REPO_ROOT / value).exists() or value.startswith(("sources/", "./")):
        return value
    first = value.split("/", 1)[0]
    if "." in first and " " not in first:
        return "https://" + value
    return value


def source_lines(quiet: bool = True) -> list[tuple[int, str, str]]:
    """(line number, label, value) for every active 'Label | value' line in
    playlists.txt. Tolerates a byte-order mark, Windows line endings, tabs,
    extra spaces and a trailing '# note' after the value. With quiet=False,
    lines that cannot be understood are reported as warnings."""
    try:
        text = SOURCES_FILE.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError as err:
        if not quiet:
            warn(f"cannot read {SOURCES_FILE}: {err}")
        return []
    out: list[tuple[int, str, str]] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.replace("\u00a0", " ").replace("\uff5c", "|").strip()
        if not line or line.startswith("#"):
            continue
        if "|" not in line:
            if not quiet:
                warn(f"{SOURCES_FILE.name} line {n} ignored (needs 'Label | URL'): {line[:80]}")
            continue
        label, value = (part.strip() for part in line.split("|", 1))
        value = INLINE_COMMENT_RE.sub("", value).strip()
        if not label or not value:
            if not quiet:
                warn(f"{SOURCES_FILE.name} line {n} ignored (label or URL missing): {line[:80]}")
            continue
        out.append((n, label, value))
    return out


def read_blocked_hosts() -> list[str]:
    """Hosts from 'BLOCK | host' lines. A host also blocks its subdomains."""
    hosts: list[str] = []
    for _, label, value in source_lines():
        if is_block_label(label):
            host = urlsplit(value if "//" in value else "//" + value).hostname or ""
            if host and host.lower() not in hosts:
                hosts.append(host.lower())
    return hosts


def is_blocked(url: str, hosts: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


def read_sources(quiet: bool = True) -> list[tuple[str, str]]:
    """Return (label, url) pairs for the playlist lines."""
    sources: list[tuple[str, str]] = []
    seen_urls=set()
    for n, title, url in source_lines(quiet):
        if is_epg_label(title) or is_block_label(title):
            continue
        title = title.replace('"', "'")
        url = normalize_url(url)
        if url in seen_urls:
            if not quiet:
                warn(f"{SOURCES_FILE.name} line {n}: same playlist listed twice; using it once")
            continue
        sources.append((title, url))
        seen_urls.add(url)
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
    for path in list(CACHE_DIR.glob("*.m3u"))+list(CACHE_DIR.glob("*.quarantine.json")):
        stem=path.name.split(".quarantine.json")[0] if path.name.endswith(".quarantine.json") else path.stem
        if stem.rsplit("-", 1)[-1] not in keep:
            path.unlink()
            log(f"removed old cache file {path.name}")


def parse(text: str) -> list[Entry]:
    if is_hls_manifest(text):
        return []  # never turn transient media segments into channels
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


def vod_reason(entry: Entry) -> str:
    """Ledger is live-TV only. Reject explicit VOD and standalone video files.
    Do not confuse a linear movie channel, or its EPG genres, with VOD."""
    end = name_start(entry.extinf)
    attrs = [(k.casefold(), v.strip().casefold()) for k,v in ATTR_RE.findall(entry.extinf[:end])]
    for k,v in attrs:
        if k in ("tvg-type", "type", "media-type", "stream-type", "content-type") and v in (
                "movie", "movies", "vod", "video", "series", "tvshow", "tvshows", "episode"):
            return "explicit on-demand type"
    try:
        parsed = urlsplit(entry.url.split("|",1)[0])
        path = unquote(parsed.path).lower().rstrip("/")
    except ValueError:
        return "invalid media URL"
    # Explicit client-compatibility exception: this path is reported in
    # TiviMate's Movies section even though it is formatted as live HLS.
    if parsed.hostname == "api.toonamiaftermath.com" and re.match(r"^/movies(?:/|$)", path):
        return "TiviMate movie-route exclusion"
    if re.search(r"/(?:vod|videos?|videoclip|replay|catchup)(?:/|$)", path) and path.endswith((".m3u8",".mpd")):
        return "on-demand HLS/DASH route"
    if re.search(r"\.(?:mp4|m4v|mkv|avi|mov|webm|wmv|flv|mpeg|mpg)$", path):
        return "standalone video file"
    if re.search(r"/(?:movie|series)/[^/]+/[^/]+/[^/]+$", path):
        return "on-demand provider route"
    return ""


def live_tv_group(group: str) -> str:
    if group == "Movies":
        return "Movie Channels"
    if group.startswith("Live: "):
        if group.endswith(" (Ended)"):
            return "Sports - Completed Events"
        group = re.sub(r"\s+\(Unverified\)$", "", group, flags=re.I)
        if group in ("Live: Events", "Live: Unclassified Events"):
            return "Sports - Unclassified Events"
        return group
    return group


def normalize_live_tv(entry: Entry) -> None:
    """Enforce TV playlist format at publication; keep names and URLs intact."""
    end = name_start(entry.extinf)
    if end < 0:
        return
    head, tail = entry.extinf[:end], entry.extinf[end:]
    head = re.sub(r"^#EXTINF:\s*-?\d+(?:\.\d+)?", "#EXTINF:-1", head)
    head = re.sub(r'\s+(?:tvg-type|media-type|stream-type|content-type|type)="[^"]*"', "", head, flags=re.I)
    entry.extinf = head + tail
    set_attr(entry, "tvg-type", "live")
    set_attr(entry, "group-title", live_tv_group(entry.attr("group-title")))


def usable_entries(text):
    return [e for e in parse(text) if e.name and input_safety.public_url(e.url.split("|",1)[0])]

def fallback_source(title, url, cached_text=""):
    """Supplement last-good primary data with checked immutable public files.
    Never overwrite the primary cache with a partial recovery catalog."""
    rule=events.taxonomy.CONFIG.get("source_fallbacks",{}).get(url)
    if not rule:return None
    urls=rule.get("urls",[])
    def get(one):
        try:
            raw=fetch(one)
            if is_hls_manifest(raw):return ""
            return raw if usable_entries(raw) else ""
        except Exception as err:
            warn(f"backup file for {title} unavailable: {input_safety.redacted(err)}")
            return ""
    with ThreadPoolExecutor(max_workers=min(5,max(1,len(urls)))) as pool:
        raws=list(pool.map(get,urls))
    guides=[]
    if rule.get("epg"):guides.append(rule["epg"])
    entries=[];seen=set();available=0
    for raw in [cached_text]+raws:
        if not raw:continue
        if raw is not cached_text:available+=1
        for line in raw.splitlines()[:5]:
            if line.startswith("#EXTM3U"):
                for value in EPG_RE.findall(line):
                    for g in value.split(","):
                        g=g.strip()
                        if g and input_safety.public_url(g) and g not in guides:guides.append(g)
        for entry in usable_entries(raw):
            key=entry.url.split("|",1)[0]
            if key in seen:continue
            seen.add(key);entries.append(entry)
    if not entries:return None
    text='#EXTM3U'+(' x-tvg-url="'+','.join(guides)+'"' if guides else '')+'\n'+'\n'.join(e.render() for e in entries)+'\n'
    if len(text.encode("utf-8"))>input_safety.PLAYLIST_LIMIT:
        if cached_text:return usable_entries(cached_text),cached_text,"FAILED, used cached copy (backup exceeds limit)"
        return None
    warn(f"playlist {title}: primary unavailable; {available}/{len(urls)} backup files, {len(entries)} unique recovery candidates; cached primary preserved")
    return entries,text,f"FAILED, used {'cached copy + ' if cached_text else ''}pinned backup ({available}/{len(urls)} files)"


def source_policy_reason(title, entry):
    """Provider-specific bad-catalog flags, in addition to global VOD rules."""
    if title!="LiveDemon":return ""
    group=entry.attr("group-title").strip().casefold()
    if group.startswith("z - "):return "provider offline/wrong-info group"
    return ""


def load_source(title: str, url: str) -> tuple[list[Entry], str, str] | None:
    """Return (entries, raw text, status) or None."""
    if re.match(r"^STREAM\s*:",title,re.I):
        try:
            return direct_stream(title,url)
        except ValueError as err:
            warn(str(err));return None
    cache_file = CACHE_DIR / cache_name(title, url)
    prior_cache=find_cache(title,url)
    try:
        text = fetch(url)
        if is_hls_manifest(text):
            if url in events.taxonomy.CONFIG.get("source_fallbacks",{}):raise ValueError("Expected a channel catalog, not HLS")
            if "://" not in url:
                raise ValueError("Local HLS manifests cannot be used as public stream URLs")
            entries,text,_=direct_stream(title,url)
        else:
            entries = usable_entries(text)
        if not entries:
            raise RuntimeError(f"{url} returned no channels")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        # Quarantine large accidental truncations, but accept a persistent
        # shrink after three observations so legitimate changes converge.
        quarantine=cache_file.with_suffix(".quarantine.json")
        if prior_cache and prior_cache.exists():
            old_text=prior_cache.read_text(encoding="utf-8")
            old_entries=usable_entries(old_text)
            if len(old_entries)>=50 and len(entries)<len(old_entries)*0.5:
                prior=events.load_json(quarantine)
                count=(prior.get("observations") if isinstance(prior.get("observations"),int) else 0)+1
                if not isinstance(prior.get("count"),int) or abs(prior.get("count",0)-len(entries))>max(5,len(entries)*0.15):
                    count=1
                quarantine.write_text(json.dumps({"observations":count,"count":len(entries)}),encoding="utf-8")
                if count<3:
                    warn(f"source {title}: unusually small download ({len(entries)} vs {len(old_entries)}); retained cached copy ({count}/3)")
                    return old_entries,old_text,"FAILED, used cached copy (shrink quarantine)"
                warn(f"source {title}: persistent shrink confirmed after three observations")
        quarantine.unlink(missing_ok=True)
        for old in CACHE_DIR.glob(f"*-{url_hash(url)}.m3u"):
            if old != cache_file:
                old.unlink()
        tmp=cache_file.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(cache_file)
        log(f"fetched {title}: {len(entries)} channels")
        return entries, text, "fetched"
    except Exception as err:  # any download or parse problem: fall back to the last good copy
        log(str(err) or type(err).__name__)
        try:
            cached = find_cache(title, url)
            if cached is not None:
                text = cached.read_text(encoding="utf-8")
                entries = usable_entries(text)
                if not entries:raise ValueError("No usable cached streams")
                recovered=fallback_source(title,url,text)
                if recovered:return recovered
                warn(f"playlist '{title}' could not be downloaded; used its last good copy "
                     f"({len(entries)} channels)")
                return entries, text, "FAILED, used cached copy"
        except Exception as err2:
            log(f"cached copy for {title} unreadable: {err2}")
        recovered=fallback_source(title,url)
        if recovered:return recovered
        warn(f"playlist '{title}' could not be downloaded and has no saved copy; skipped this run")
        return None


SOURCE_RE = re.compile(r'\s*source="[^"]*"')


def stable_id(url_key: str) -> str:
    """Permanent guide id for a stream. The playlist and the guide both derive
    it from the stream URL, so they can never point at different ids."""
    return "ch." + hashlib.sha1(url_key.encode()).hexdigest()[:12]


def set_attr(entry: Entry, name: str, value: str) -> None:
    """Set a header attribute only; never rewrite a similarly named title."""
    end=name_start(entry.extinf)
    if end<0:return
    head,tail=entry.extinf[:end],entry.extinf[end:]
    pattern=re.compile(rf'\b{re.escape(name)}="[^"]*"')
    new=f'{name}="{value.replace(chr(34),"")}"'
    matches=list(pattern.finditer(head))
    if matches:
        for m in reversed(matches[1:]):
            head=head[:m.start()]+head[m.end():]
        head=pattern.sub(lambda _:new,head,count=1)
    else:
        m=re.match(r"(#EXTINF:\s*-?\d+(?:\.\d+)?)",head)
        if not m:return
        head=head[:m.end()]+" "+new+head[m.end():]
    entry.extinf=head+tail

def tag_source(entry: Entry, label: str) -> None:
    """Add source="<label>" to the #EXTINF attributes. Players ignore it."""
    set_attr(entry,"source",label)




ALIVE, DEAD, UNKNOWN = "alive", "dead", "unknown"
SLOW, FROZEN, BROKEN = "slow", "frozen", "broken"
VOD = "vod"  # positive on-demand evidence, never publish in live TV

# Messages from FFmpeg (and the HTTP check) that prove a stream is broken.
# Anything else (403, 5xx, timeouts) is often geo, referrer or load related,
# so it counts as unknown.
DEAD_SIGNS = (
    "404 not found",
    "410 gone",
    "invalid data found when processing input",
    "connection refused",
    "failed to resolve hostname",
    "name or service not known",
    "no such file or directory",
)
UNKNOWN_SIGNS = (
    "403 forbidden", "5xx server error", "4xx client error", "timed out", "connection reset",
    "input/output error", "server returned", "tls", "ssl", "certificate", "end of file",
)

FRAME_RE = re.compile(r"^frame=(\d+)", re.M)
OUT_RE = re.compile(r"^out_time_us=(\d+)", re.M)
INF_RE = re.compile(r"#EXTINF:\s*([\d.]+)")
BW_RE = re.compile(r"BANDWIDTH=(\d+)")
SEQ_RE = re.compile(r"#EXT-X-MEDIA-SEQUENCE:\s*(\d+)")
TD_RE = re.compile(r"#EXT-X-TARGETDURATION:\s*([\d.]+)")

_host_locks: dict[str, threading.Semaphore] = {}
_host_guard = threading.Lock()
_decode_slots = threading.Semaphore(DECODE_SLOTS)


def host_slot(url: str) -> threading.Semaphore:
    host = sync_policy.host(url)
    with _host_guard:
        if host not in _host_locks:
            _host_locks[host] = threading.Semaphore(PER_HOST)
        return _host_locks[host]


def check_http(entry: Entry) -> tuple[str, str]:
    """Fallback when FFmpeg is not installed."""
    url = entry.url.split("|", 1)[0]
    if not input_safety.public_url(url):
        return UNKNOWN, "unsafe or unsupported URL"
    headers = entry.headers()
    headers["Range"] = "bytes=0-2047"
    try:
        req = urllib.request.Request(url, headers=headers)
        with input_safety.open_url(req, timeout=LINK_TIMEOUT) as resp:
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


def _hls_extra_opts() -> list[str]:
    """Newer FFmpeg refuses HLS segments whose URL does not end in a known
    extension (ad-stitched FAST feeds such as Amagi use URLs like that), so
    the decode test reported 'no audio or video track found' for streams
    that play fine in TiviMate. Turn that check off when FFmpeg has it."""
    global _HLS_OPTS
    if _HLS_OPTS is None:
        _HLS_OPTS = []
        if FFMPEG:
            try:
                out = subprocess.run([FFMPEG, "-hide_banner", "-h", "demuxer=hls"],
                                     capture_output=True, text=True, timeout=20).stdout
                if "extension_picky" in out:
                    _HLS_OPTS = ["-extension_picky", "0"]
            except Exception:
                pass
    return _HLS_OPTS


_HLS_OPTS: list[str] | None = None


def safe_decode_reason(stderr: str) -> str:
    """Return only fixed diagnostics: FFmpeg can echo URL fragments and tokens."""
    message = stderr.lower()
    for status in (403, 404, 410, 429):
        # Match the status with its surrounding HTTP context, not URL digits.
        phrase = {403:"forbidden",404:"not found",410:"gone",429:"too many"}[status]
        if f"http {status}" in message or f"{status} {phrase}" in message:
            return f"HTTP {status}"
    for sig in DEAD_SIGNS + UNKNOWN_SIGNS:
        if sig in message:
            return sig
    return "unclassified decoder error"


def check_decode(entry: Entry, media_url: str | None = None) -> tuple[str, str]:
    """Open and decode a few seconds like a player would; the picture must render.
    media_url is the single HLS variant the speed test chose. Decoding that
    instead of the master playlist matters: with a master, FFmpeg opens every
    variant, their start times differ, and the 4-second limit can end before
    the chosen picture starts ('nothing decoded' on streams that play)."""
    url = media_url or entry.url.split("|", 1)[0]
    if not input_safety.public_url(url):return UNKNOWN,"unsafe or unsupported URL"
    headers = entry.headers()
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-v", "error",
           "-rw_timeout", str(int(LINK_TIMEOUT * 1_000_000)),
           "-protocol_whitelist", "http,https,tcp,tls,crypto,httpproxy"]
    if media_url:
        cmd += _hls_extra_opts()
    if url.startswith(("http://", "https://")):
        cmd += ["-user_agent", headers.pop("User-Agent", USER_AGENT)]
        extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        if extra:
            cmd += ["-headers", extra]
    # Stop after a number of frames rather than with -t: on live streams whose
    # timestamps start far from zero (Pluto, telvue, streamhoster, Wowza),
    # current FFmpeg ends a -t limited output before writing any frame, which
    # made playing streams look undecodable. Whichever track reaches its
    # count first ends the test (about DECODE_SECONDS of picture or sound).
    cmd += ["-i", url, "-map", "0:v:0?", "-map", "0:a:0?",
            "-frames:v", str(max(1, int(DECODE_SECONDS * 30))),
            "-frames:a", str(max(1, int(DECODE_SECONDS * 47))),
            "-f", "null", "-progress", "pipe:1", "-"]
    with _decode_slots:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=LINK_TIMEOUT + DECODE_SECONDS + 15)
        except subprocess.TimeoutExpired:
            return UNKNOWN, "decode timed out"
    frames = max((int(n) for n in FRAME_RE.findall(proc.stdout)), default=0)
    decoded_us = max((int(n) for n in OUT_RE.findall(proc.stdout)), default=0)
    err = proc.stderr.lower()
    detail = safe_decode_reason(err)
    if frames > 0 and decoded_us <= 0:
        decoded_us = int(frames / 30 * 1_000_000)  # picture decoded, clock not reported
    if decoded_us <= 0:
        if any(sig in err for sig in DEAD_SIGNS):
            return DEAD, detail
        if "does not contain any stream" in err:
            return UNKNOWN, "no audio or video track found"
        if not err.strip() or any(sig in err for sig in UNKNOWN_SIGNS):
            return UNKNOWN, detail if err.strip() else "nothing decoded"
        return BROKEN, f"could not decode: {detail}"
    clean_end = proc.returncode == 0 and not err.strip()
    if decoded_us < DECODE_SECONDS * 1_000_000 * 0.5 and not clean_end:
        return BROKEN, f"only {decoded_us / 1e6:.1f}s decoded of {DECODE_SECONDS:g}s"
    return ALIVE, f"{frames} frames"


def http_get(url: str, headers: dict[str, str], limit: int) -> tuple[bytes, str]:
    """GET up to limit bytes. Returns (body, final URL after redirects).
    LINK_TIMEOUT limits each wait; the whole download is also capped at
    3x LINK_TIMEOUT, so a server trickling data cannot hold a check open."""
    deadline = time.monotonic() + LINK_TIMEOUT * 3
    req = urllib.request.Request(url, headers=headers)
    with input_safety.open_url(req, timeout=LINK_TIMEOUT) as resp:
        chunks: list[bytes] = []
        got = 0
        while got < limit:
            # read1 returns whatever has arrived, so the deadline is checked
            # even when a server sends only a few bytes at a time.
            chunk = resp.read1(min(256 * 1024, limit - got))
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
            if time.monotonic() > deadline:
                raise TimeoutError(f"download took over {LINK_TIMEOUT * 3:g}s")
        return b"".join(chunks), resp.geturl()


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


def live_edge_age(text: str, now: dt.datetime | None = None) -> float | None:
    """Age of the end of the newest complete segment, using RFC 8216 PDT.
    No absolute clock evidence means abstain; discontinuities need a new anchor."""
    if "#EXT-X-ENDLIST" in text:
        return None
    cursor = end = duration = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            try:
                cursor = dt.datetime.fromisoformat(line.split(":", 1)[1].strip().replace("Z", "+00:00"))
                if cursor.tzinfo is None:
                    cursor = None
            except ValueError:
                cursor = None
            end = None
        elif line == "#EXT-X-DISCONTINUITY":
            cursor = end = None
        elif line.startswith("#EXTINF:"):
            try:
                duration = float(line.split(":", 1)[1].split(",", 1)[0])
                if not math.isfinite(duration) or duration <= 0:
                    duration = None
            except ValueError:
                duration = None
        elif line and not line.startswith("#"):
            if cursor is not None and duration is not None:
                cursor += dt.timedelta(seconds=duration)
                end = cursor
            else:
                cursor = end = None
            duration = None
    return ((now or dt.datetime.now(dt.timezone.utc)) - end).total_seconds() if end else None


def obvious_non_media(data: bytes) -> bool:
    """Reject plain images and HTML error bodies, not unfamiliar binary formats."""
    head = data[:512]
    lower = head.lstrip().lower()
    return (head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or lower.startswith((b"<!doctype html", b"<html", b"<svg", b"<?xml")))


def hls_speed(entry: Entry) -> tuple[str, str, dict | None]:
    """Startup time and download speed for the highest-quality variant.
    Returns (verdict, reason, state for the frozen check or None)."""
    url = entry.url.split("|", 1)[0]
    headers = entry.headers()
    t0 = time.monotonic()
    body, base = http_get(url, headers, 512_000)
    if vod_reason(Entry(entry.extinf,base)):
        return VOD, "redirected to an on-demand media URL", None
    # A standalone MP4/MOV response begins with a file-type box; HLS
    # fragmented media is fetched only at segment URLs, never here.
    if len(body)>=12 and body[4:8]==b"ftyp":
        return VOD, "standalone MP4 media response", None
    text = decode(body)
    if not text.lstrip().startswith("#EXTM3U"):
        head=body.lstrip()[:256].lower()
        if head.startswith((b"<!doctype",b"<html",b"{",b"[")):
            return UNKNOWN,"non-media response",None
        return ALIVE, "not HLS; decode check required", None
    if "#EXT-X-STREAM-INF" in text:
        variants: list[tuple[int, int, str]] = []
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                bw = re.search(r"(?:[:,])BANDWIDTH=(\d+)", line)
                res = re.search(r"(?:[:,])RESOLUTION=\d+x(\d+)", line)
                nxt = next((l.strip() for l in lines[i + 1:] if l.strip() and not l.startswith("#")), "")
                if nxt:
                    variants.append((int(res.group(1)) if res else 0, int(bw.group(1)) if bw else 0, urljoin(base, nxt)))
        if not variants:
            return DEAD, "master playlist has no variants", None
        ranked=sorted(set(variants),reverse=True)
        # Prefer higher resolution, but only accept a measured playable variant.
        # Bound the work: high, middle, then lowest distinct rendition.
        choices = list(dict.fromkeys([ranked[0], ranked[len(ranked)//2], ranked[-1]]))
        outcomes=[]
        for _,_,media_url in choices:
            try:
                variant_start=time.monotonic()
                body, media_base=http_get(media_url,headers,2_000_000)
                variant_text=decode(body)
                if not is_hls_manifest(variant_text) or "#EXT-X-STREAM-INF" in variant_text:
                    outcomes.append((UNKNOWN,"variant is not a media manifest",None));continue
                outcome=probe_media(variant_text,media_base,media_url,headers,variant_start)
                if outcome[0]==ALIVE:
                    verdict,note,state=outcome
                    if media_url!=choices[0][2]:note+=" (adaptive fallback)"
                    return verdict,note,state
                outcomes.append(outcome)
            except (urllib.error.URLError,TimeoutError,ValueError,OSError) as err:
                outcomes.append((UNKNOWN,input_safety.redacted(err),None))
        # An uncertain variant must not mask a confirmed finite one, nor
        # should a single finite rendition condemn an otherwise live master.
        if outcomes and all(x[0] == VOD for x in outcomes):
            return VOD, "all sampled renditions are finite HLS", None
        return next((x for x in outcomes if x[0] != VOD), (UNKNOWN,"no usable HLS variant",None))
    return probe_media(text,base,url,headers,t0)

def finite_manifest(text):
    return bool(re.search(r"(?m)^\s*#EXT-X-(?:ENDLIST\s*$|PLAYLIST-TYPE:\s*VOD\s*$)", text, re.I))


def probe_media(text,base,media_url,headers,t0):
    if finite_manifest(text):
        return VOD, "finite HLS manifest", None
    edge_age = live_edge_age(text)
    max_age = float(os.getenv("HLS_MAX_EDGE_AGE", "900"))
    if max_age > 0 and edge_age is not None and edge_age > max_age:
        return FROZEN, f"live edge {edge_age:.0f}s old (limit {max_age:g}s)", None
    if "#EXT-X-BYTERANGE" in text or "#EXT-X-PART:" in text:
        # FFmpeg decodes byte-range / low-latency HLS directly; a partial range
        # or incomplete low-latency segment is not an ordinary speed sample.
        return ALIVE, "specialized HLS; decode check required", None
    segs = media_segments(text, base)
    if not segs:
        return UNKNOWN, "playlist has no complete segments yet", None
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
            return UNKNOWN, "empty segment", None
        if obvious_non_media(data):
            return BROKEN, "image or HTML instead of media segment", None
        total_dur += dur
        total_dl += dl
        total_bytes += len(data)
        worst = min(worst, dur / dl)
    speed = total_dur / total_dl
    mbps = total_bytes * 8 / total_dl / 1e6
    if speed < MIN_SPEED or worst < MIN_SPEED * 0.75:
        return SLOW, (f"segments download at {speed:.1f}x playback speed (slowest {worst:.1f}x, "
                      f"{mbps:.1f} Mbps), need {MIN_SPEED:g}x"), None
    if startup > MAX_STARTUP:
        return SLOW, f"took {startup:.1f}s to load the first segment, limit {MAX_STARTUP:g}s", None
    seq = SEQ_RE.search(text)
    state = {"t0": t0, "url": media_url, "headers": headers, "target": target,
             "seq": int(seq.group(1)) if seq else None, "last": segs[-1][1],
             "live": "#EXT-X-ENDLIST" not in text}
    edge_note = f", live edge {edge_age:.0f}s" if edge_age is not None and edge_age >= 0 else ""
    return ALIVE, f"{speed:.1f}x, {mbps:.1f} Mbps, start {startup:.1f}s" + edge_note, state


def frozen_check(state: dict) -> tuple[str, str]:
    """A live playlist must move on within about 1.5 segment lengths."""
    window = min(max(state["target"] * 1.5, 4), 15)
    wait_for = window - (time.monotonic() - state["t0"])
    if wait_for > 0:
        time.sleep(wait_for)
    body, base = http_get(state["url"], state["headers"], 2_000_000)
    text = decode(body)
    if finite_manifest(text):
        return VOD, "HLS ended during validation"
    seq = SEQ_RE.search(text)
    segs = media_segments(text, base)
    moved = (state["seq"] is not None and seq and int(seq.group(1)) > state["seq"]) or (
        segs and segs[-1][1] != state["last"])
    if not moved:
        return FROZEN, f"live playlist did not advance in {window:.0f}s"
    return ALIVE, ""


def check_once(entry: Entry) -> tuple[str, str]:
    url = entry.url.split("|", 1)[0]
    is_http = url.startswith(("http://", "https://"))
    speed_note, state = "", None
    # 1. Speed first: its timer then also covers the decode, so the frozen
    #    check rarely has to wait.
    if is_http and CHECK_LINKS:
        try:
            verdict, speed_note, state = hls_speed(entry)
            if verdict != ALIVE:
                return verdict, speed_note
        except urllib.error.HTTPError as err:
            return (DEAD if err.code in DEAD_STATUS else UNKNOWN), f"HTTP {err.code}"
        except urllib.error.URLError as err:
            dead = isinstance(err.reason, (socket.gaierror, ConnectionRefusedError))
            return (DEAD if dead else UNKNOWN), f"{err.reason}"
        except Exception as err:
            return UNKNOWN, f"{type(err).__name__}: {err}"[:150]
    # 2. Decode real audio/video.
    if FFMPEG:
        verdict, reason = check_decode(entry, state["url"] if state else None)
    else:
        verdict, reason = check_http(entry)
    if verdict != ALIVE:
        return verdict, reason
    # 3. Live playlists must keep moving.
    if state and state.get("live") and CHECK_FROZEN:
        try:
            verdict, why = frozen_check(state)
            if verdict != ALIVE:
                return verdict, why
        except Exception as err:
            return UNKNOWN, f"frozen check: {err}"[:150]
    return ALIVE, speed_note or reason


def check_stream(entry: Entry) -> tuple[str, str]:
    """Check once; re-test a failure once so one network blip does not count."""
    url = entry.url.split("|", 1)[0]
    with host_slot(url):
        verdict, reason = check_once(entry)
        if RETRY_FAILURES and verdict != VOD and is_failure(verdict) and not is_permanent(reason) and not is_throttled(verdict,reason):
            time.sleep(random.uniform(1.5,4.0))
            verdict2, reason2 = check_once(entry)
            if not is_failure(verdict2):
                return verdict2, reason2 + " (passed on retry)"
            return verdict2, reason2
        return verdict, reason


PERMANENT_SIGNS = ("http 403", "http 404", "http 410", "403 forbidden", "404 not found", "410 gone",
                   "failed to resolve", "name or service not known", "nodename nor servname",
                   "errno -2", "errno -3", "connection refused")


def is_permanent(reason: str) -> bool:
    """Answers that will not change two seconds later; not worth a retry."""
    r = reason.lower()
    return any(sig in r for sig in PERMANENT_SIGNS)


def is_throttled(verdict: str, reason: str) -> bool:
    """HTTP 429 means the server is rate-limiting the checker, not that the
    stream is broken. Such results are dropped (stream counts as not checked)."""
    r = reason.lower()
    return verdict == UNKNOWN and ("http 429" in r or "429 too many" in r)


def is_failure(verdict: str) -> bool:
    if verdict in (DEAD, SLOW, FROZEN, BROKEN, VOD):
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


def health_metrics(history: str, reason: str = "") -> dict:
    """Observed health and measured HLS delivery, never advertised quality.
    Do not change channel order or identity based on a noisy single check."""
    result = {"checks": len(history), "uptime_pct": round(100 * history.count("P") / len(history), 1)} if history else {}
    measured = re.search(r"(\d+(?:\.\d+)?)x,\s+(\d+(?:\.\d+)?) Mbps,\s+start (\d+(?:\.\d+)?)s", reason)
    if measured:
        result.update(speed_ratio=float(measured[1]), download_mbps=float(measured[2]), startup_s=float(measured[3]))
    return result


def save_health(health: dict[str, dict]) -> None:
    body = json.dumps(dict(sorted(health.items())), indent=0, sort_keys=True) + "\n"
    if HEALTH_FILE.exists() and HEALTH_FILE.read_text(encoding="utf-8") == body:
        return
    HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    HEALTH_FILE.write_text(body, encoding="utf-8")


def write_summary(rows: list[tuple[str, str, int, int, int]], total: int, note: str,
                  reasons: dict[str, int] | None = None) -> None:
    """Add a per-source table to the GitHub Actions run summary page."""
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["### Sync", "", f"**{total} channels.** {note}", ""]
    if rows:
        lines += ["| Source | Status | In source | Kept | Left out |", "|---|---|---|---|---|"]
        for label, status, found, kept, dead in rows:
            lines.append(f"| {label} | {status} | {found} | {kept} | {dead} |")
    if reasons:
        lines += ["", "| Check result this run | Streams |", "|---|---|"]
        for name, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
            lines.append(f"| {name} | {count} |")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------- lineup

LINEUP_HEAD = """\
# LINEUP: every playlist, category and channel from the latest sync.
# Rewritten by every sync (about every 30 minutes). Channels are filed under
# shared categories; each playlist is listed in playlists.txt order, its
# categories A to Z (Other last) and its channels A to Z. Every copy of a
# channel is listed with its own status, so the counts match the lines.
#
# TO LEAVE SOMETHING OUT: cut its line from INCLUDED and paste it under EXCLUDED.
#   Playlist | Category           leaves out the whole category
#   Playlist | Category | Channel leaves out one channel
#   (the playlist's own original group names work here too)
#   * is a wildcard:  Texas | *   (a whole playlist)   * | Religious   (that group in every playlist)
#
# TO BRING IT BACK: delete the line from EXCLUDED (or move it back under INCLUDED).
# The sync rewrites INCLUDED every run. It never changes anything under EXCLUDED.
# Saving this file starts a sync.
"""
EXCLUDED_MARK = "[EXCLUDED]"
INCLUDED_MARK = "[INCLUDED]"
COUNT_RE = re.compile(r"\s+\(\d+ channels?[^)]*\)\s*$")
STATUS_RE = re.compile(r"\s+\[(?:OK|BAD|LISTED)[^\]]*\]\s*$", re.I)
STATUS_WORDS = {"dead": "dead", "broken": "broken", "slow": "slow", "frozen": "frozen",
                "unknown": "unverified"}
NO_GROUP = "(no group)"


def load_genres() -> dict[str, list[str]]:
    """Genres per stream from the last guide build (.schedule/epg-map.json)."""
    try:
        data = json.loads(Path(os.getenv("EPG_MAP_FILE", ".schedule/epg-map.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v["genres"] for k, v in data.items() if isinstance(v, dict) and v.get("genres")}


def disabled_playlists() -> list[str]:
    """Labels of playlist lines turned off with '#' in playlists.txt."""
    out = []
    try:
        text = SOURCES_FILE.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("#"):
            continue
        body = line.lstrip("#").strip()
        if "|" not in body:
            continue
        label, value = (p.strip() for p in body.split("|", 1))
        if label and "://" in value and not is_epg_label(label) and not is_block_label(label) \
                and " " not in value.split("#")[0].strip() and label not in out:
            out.append(label)
    return out


def recording_safety_check(old_text: str, merged: list, sources) -> None:
    """TiviMate recordings and favorites follow a channel's id, name and stream.
    Compare with the last published playlist and warn if this pipeline changed
    any of them for a channel that is still listed."""
    try:
        ids = [e.attr("tvg-id") for _, e in merged]
        dupes = len(ids) - len(set(ids))
        if dupes:
            warn(f"recording safety: {dupes} channels share a tvg-id")
        old = {}
        for ent in parse(old_text):
            old[ent.attr("tvg-id")] = (ent.name, ent.url)
        labels = tuple(f" ({t})" for t, _ in sources)
        changed = []
        for _, e in merged:
            prev = old.get(e.attr("tvg-id"))
            if not prev:
                continue
            if prev[1] != e.url:
                changed.append(f"{e.name}: stream URL changed")
            elif prev[0] != e.name:
                base_old = next((prev[0][:-len(x)] for x in labels if prev[0].endswith(x)), prev[0])
                base_new = next((e.name[:-len(x)] for x in labels if e.name.endswith(x)), e.name)
                if base_old == base_new:  # our duplicate label changed, not the source
                    changed.append(f"{prev[0]} -> {e.name}")
                else:
                    log(f"recording safety: source renamed '{prev[0]}' to '{e.name}'")
        if changed:
            warn(f"recording safety: {len(changed)} channel names/streams changed by the sync: "
                 + "; ".join(changed[:5]))
        else:
            log(f"recording safety: {len(merged)} channels keep their id, name and stream")
    except Exception as err:
        log(f"recording safety check skipped: {err}")


def lineup_time(ts: float) -> str:
    try:
        from zoneinfo import ZoneInfo
        import datetime as _dt
        return _dt.datetime.fromtimestamp(ts, ZoneInfo("America/Chicago")).strftime("%a %-I:%M %p CT")
    except Exception:
        return time.strftime("%a %H:%M UTC", time.gmtime(ts))


def lineup_summary(prep: dict, sources, status_list, listed, kept, not_working: int = 0) -> list[str]:
    """Header lines for lineup.txt: when it was built and what each playlist gave."""
    now = time.time()
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))
    try:
        from zoneinfo import ZoneInfo
        import datetime as _dt
        local = _dt.datetime.fromtimestamp(now, ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %-I:%M %p CT")
        stamp += f" ({local})"
    except Exception:
        pass
    total_listed, total_kept = sum(listed), sum(kept)
    lines = [f"Last sync: {stamp}",
             f"{len(sources)} playlists on, {len(prep.get('off', []))} off. "
             f"{total_listed} channels listed below, {total_kept} playing"
             + (f", {not_working} kept under Not Working for recordings" if not_working else "") + ".", ""]
    blocked = prep.get("blocked") or [0] * len(sources)
    dupes = prep.get("dupes") or [0] * len(sources)
    for i, (title, _) in enumerate(sources):
        extra = []
        if blocked[i]:
            extra.append(f"{blocked[i]} from blocked hosts left out")
        if dupes[i]:
            extra.append(f"{dupes[i]} same stream as an earlier playlist, listed there")
        if str(status_list[i]).startswith("FAILED"):
            extra.append(f"download {status_list[i].lower()}")
        lines.append(f"ON   {title}: {listed[i]} listed, {kept[i]} playing"
                     + (f" ({'; '.join(extra)})" if extra else ""))
    for title in prep.get("off", []):
        lines.append(f"OFF  {title} (turned off in playlists.txt)")
    return lines


def entry_group(entry: Entry) -> str:
    return entry.attr("group-title").strip() or NO_GROUP


def read_excluded_block() -> list[str]:
    """The user's lines under [EXCLUDED], exactly as written."""
    try:
        lines = LINEUP_FILE.read_bytes().decode("utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
    out, inside = [], False
    for line in lines:
        mark = line.strip().upper()
        if mark.startswith(EXCLUDED_MARK):
            inside = True
            continue
        if mark.startswith(INCLUDED_MARK):
            break
        if inside:
            out.append(line.rstrip())
    while out and not out[-1].strip():
        out.pop()
    while out and not out[0].strip():
        out.pop(0)
    return out


def read_exclusions() -> list[tuple[str, str, str | None]]:
    """Rules from [EXCLUDED]: (playlist, group, channel or None), lowercased."""
    rules = []
    for raw in read_excluded_block():
        line = STATUS_RE.sub("", COUNT_RE.sub("", raw.strip()))
        if not line or line.startswith("#") or "|" not in line:
            continue
        parts = [" ".join(p.split()).lower() for p in line.replace("\uff5c", "|").split("|")]
        if len(parts) == 2 and parts[0] and parts[1]:
            rules.append((parts[0], parts[1], None))
        elif len(parts) >= 3 and parts[0] and parts[1]:
            # A channel name could itself contain "|": rejoin the rest.
            rules.append((parts[0], parts[1], "|".join(parts[2:]).strip() or None))
    return rules


def _match(pattern: str, value: str) -> bool:
    return fnmatch.fnmatchcase(value, pattern) if any(c in pattern for c in "*?[") else value == pattern


def is_excluded(rules, playlist: str, group: str, name: str) -> bool:
    pl, gr, nm = (" ".join(v.split()).lower() for v in (playlist, group, name))
    # Combined groups like "General;Religious" also match each part.
    parts = [gr] + [g.strip() for g in gr.split(";") if g.strip()]
    if gr.startswith("local stations - "):parts.append("local stations")
    if gr.startswith("es - ") or gr=="en español":parts.append("spanish")
    if gr.startswith("religion ("):parts.append("religious")
    if re.match(r"^(?:por|de|fr|du|hin)\s*-",gr):parts.append("international")
    for rp, rg, rc in rules:
        if (_match(rp, pl) and any(_match(rg, g) for g in parts)
                and (rc is None or _match(rc, nm))):
            return True
    return False


def write_lineup(groups, summary: list[str] | None = None) -> None:
    """groups: [playlist, group, playing, [channel names or [name, status]]].
    Also accepts {"groups": ..., "summary": [...]}. Re-reads the current
    [EXCLUDED] block right before writing."""
    if isinstance(groups, dict):
        summary = groups.get("summary") or summary
        groups = groups.get("groups") or []
    excluded = read_excluded_block()
    out = [LINEUP_HEAD]
    if summary:
        out += [f"# {line}" if line else "#" for line in summary] + [""]
    out += [EXCLUDED_MARK, ""]
    out += excluded + ([""] if excluded else [])
    out += ["", INCLUDED_MARK, ""]
    for playlist, group, playing, names in groups:
        noun = "channel" if len(names) == 1 else "channels"
        out.append(f"{playlist} | {group}    ({len(names)} {noun}, {playing} playing)")
        for n in names:
            if isinstance(n, list):  # [name, "OK" or "BAD: reason"]
                out.append(f"    {playlist} | {group} | {n[0]}    [{n[1]}]")
            else:
                out.append(f"    {playlist} | {group} | {n}")
        out.append("")
    text = "\n".join(out).rstrip() + "\n"
    if not LINEUP_FILE.exists() or LINEUP_FILE.read_text(encoding="utf-8") != text:
        LINEUP_FILE.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- stages

def stage_fetch() -> dict | None:
    """Download and merge the sources. Returns the work-in-progress state."""
    sources = read_sources(quiet=False)
    if not sources:
        warn(f"no active playlist lines in {SOURCES_FILE.name}; the current playlist was kept")
        write_summary([], 0, f"No playlists listed in {SOURCES_FILE}.")
        return None
    merged: list[tuple[int, Entry]] = []
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    epg_urls: list[str] = []
    source_epg: dict[int, list[str]] = {}
    rules = read_exclusions()
    blocked_hosts = read_blocked_hosts()
    excluded_count = blocked_count = 0
    policy_excluded = {}
    policy_examples = []
    genres = load_genres()
    try:
        guide_meta = json.loads(Path(os.getenv('EPG_MAP_FILE', '.schedule/epg-map.json')).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        guide_meta = {}
    decisions = {}
    legacy_groups = {}
    try:
        legacy_history = json.loads(Path(".schedule/classification-legacy.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):
        legacy_history = {}
    orig_groups: list[str] = []
    blocked_by = [0] * len(sources)
    dupes_by = [0] * len(sources)
    status = ["FAILED, no cache"] * len(sources)
    found = [0] * len(sources)
    skipped_dupes = skipped_labels = skipped_vod = skipped_tier = 0

    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        loaded_all = list(pool.map(lambda src: load_source(*src), sources))
    prune_cache(sources)

    for order, (title, url) in enumerate(sources):
        loaded = loaded_all[order]
        if loaded is None:
            continue
        entries, text, status[order] = loaded
        found[order] = len(entries)
        header_line = next((ln for ln in text.splitlines() if ln.startswith("#EXTM3U")), "")
        for epg in EPG_RE.findall(header_line):
            for one in epg.split(","):
                one = one.strip()
                if one:
                    source_epg.setdefault(order, []).append(one)
                    if one not in epg_urls:
                        epg_urls.append(one)
        for entry in entries:
            if source_policy_reason(title,entry):
                skipped_labels += 1
                continue
            if vod_reason(entry):
                skipped_vod += 1
                continue
            # Nexonic's country list combines official and community sources.
            # Official records are unmarked; community entries carry x-tier.
            if title == "Nexonic Official US" and entry.attr("x-tier").casefold() not in ("", "official"):
                skipped_tier += 1
                continue
            if SKIP_LABELS and any(f"[{label}]" in entry.name.lower() for label in SKIP_LABELS):
                skipped_labels += 1
                continue
            url_key = entry.url.split("|", 1)[0]
            source_group = entry.attr("group-title").strip()
            legacy_group = categories.legacy_categorize(entry.name, source_group, genres.get(url_key), url_key)
            old_legacy_group = legacy_history.setdefault(stable_id(url_key),legacy_group)
            guide_info = guide_meta.get(url_key) or {}
            decision = categories.classify(lineup_policy.display_name(entry.name), source_group, (guide_info.get('genre_minutes') or guide_info.get('genres')) if guide_info.get('verified') else None, url_key, entry.attr('tvg-id'))
            decision = lineup_policy.classify(entry.name,source_group,decision,entry.attr("tvg-id"))
            category = decision['category']
            policy_reason=lineup_policy.exclusion_reason(entry.name,source_group,entry.attr("tvg-id"),decision)
            if policy_reason:
                excluded_count+=1
                policy_excluded[policy_reason]=policy_excluded.get(policy_reason,0)+1
                if len(policy_examples)<100:policy_examples.append({"id":stable_id(url_key),"name":entry.name,"reason":policy_reason})
                continue
            active_rules=lineup_policy.editorial_rules(rules,entry.name,source_group,decision)
            if active_rules and (is_excluded(active_rules, title, source_group or NO_GROUP, entry.name)
                          or is_excluded(active_rules, title, legacy_group, entry.name)
                          or is_excluded(active_rules, title, old_legacy_group, entry.name)
                          or is_excluded(active_rules, title, category, entry.name)
                          or is_excluded(active_rules, title, live_tv_group(category), entry.name)
                          or (decision.get("language")=="es" and is_excluded(active_rules,title,"Spanish",entry.name))):
                excluded_count += 1
                continue
            if blocked_hosts and is_blocked(url_key, blocked_hosts):
                blocked_count += 1
                blocked_by[order] += 1
                continue
            tvg_id = entry.attr("tvg-id") if DEDUPE_BY_ID else ""
            if url_key in seen_urls or (tvg_id and tvg_id in seen_ids):
                skipped_dupes += 1
                dupes_by[order] += 1
                continue
            # Retain only known player HTTP header directives from untrusted inputs.
            entry.options=[x for x in entry.options if x.startswith(("#EXTVLCOPT:http-user-agent=","#EXTVLCOPT:http-referrer=","#EXTVLCOPT:http-origin=")) and input_safety.safe_header(x)]
            set_attr(entry, "group-title", category)
            orig_groups.append(source_group)
            decisions[stable_id(url_key)] = dict(decision, source_group=source_group, legacy_group=legacy_group)
            legacy_groups[stable_id(url_key)] = legacy_group
            seen_urls.add(url_key)
            if tvg_id:
                seen_ids.add(tvg_id)
            tag_source(entry, title)
            merged.append((order, entry))

    log(f"{len(merged)} streams after removing {skipped_dupes} duplicates, {skipped_labels} by label, "
        f"{excluded_count} by lineup.txt ({len(rules)} rules), "
        f"{blocked_count} from {len(blocked_hosts)} blocked hosts")
    log(f"live-TV source policy: excluded {skipped_vod} VOD entries and {skipped_tier} non-official Nexonic entries")
    sources_ok = sum(1 for st in status if not st.startswith("FAILED, no"))
    if sources_ok == 0:
        warn("every playlist failed to download; the current playlist was kept")
        write_summary([(t, status[i], 0, 0, 0) for i, (t, _) in enumerate(sources)], 0,
                      "Every source failed. The existing playlist was left unchanged.")
        return None
    return {
        "sources": sources, "status": status, "found": found, "epg": epg_urls,
        "source_epg": source_epg,
        "excluded": excluded_count,
        "policy_excluded": policy_excluded, "policy_examples":policy_examples,
        "blocked": blocked_by, "dupes": dupes_by, "orig_groups": orig_groups,
        "off": disabled_playlists(),
        "decisions": decisions, "legacy_groups": legacy_groups, "legacy_history": legacy_history,
        "entries": [[o, e.extinf, e.url, e.options] for o, e in merged],
    }


def live_pass(prep: dict, merged: list, results: dict) -> dict[str, dict]:
    """Move channels with a live event into Live categories and add event feeds
    early. Changes `merged` in place. Returns {stream: info} for lineup.txt.
    Never raises: on any problem the playlist is published without live changes."""
    try:
        return _live_pass(prep, merged, results)
    except Exception as err:
        warn(f"live events skipped this run ({type(err).__name__}: {err})")
        return {}


def _live_pass(prep: dict, merged: list, results: dict) -> dict[str, dict]:
    now = events.utcnow()
    sched = events.Schedule(events.refresh_espn())
    listing_data = events.load_json(events.GUIDE_EVENTS_FILE)
    listings = events.guide_listings(listing_data,now)
    old_state = events.load_json(events.STATE_FILE)
    state: dict[str, dict] = {}
    keep_keys = {e.url.split("|", 1)[0] for _, e in merged}
    by_key = {e.url.split("|", 1)[0]: (o, e) for o, e in prep_entries(prep)}
    live: dict[str, dict] = {}
    grace = dt_minutes(events.START_GRACE_MIN)
    for key, (order, e) in by_key.items():
        verdict = (results.get(key) or [None])[0]
        if verdict == VOD or vod_reason(e) or key in prep.get("vod_quarantine", ()):
            continue
        passed = verdict == ALIVE if verdict is not None else key in keep_keys
        failed = verdict is not None and is_failure(verdict)
        good = key in keep_keys
        prev = old_state.get(key)
        if prev and not prev.get("verified") and not (prev.get("status") == "completed" and prev.get("feed") and prev.get("confidence",0)>=95):
            prev = None  # invalidate pre-v2, potentially cross-sport state
        # Reused event URLs cannot inherit the former game's status. Use the
        # provider's current title, not a previously retained display name.
        if prev and events.taxonomy.MATCHUP.search(e.name) and prev.get("base"):
            norm=events.taxonomy.norm
            if norm(events.taxonomy.plain_name(events.central_label(e.name,now))) != norm(events.taxonomy.plain_name(events.central_label(prev["base"],now))):
                prev=None
        decision = prep.get("decisions",{}).get(stable_id(key),{})
        if lineup_policy.loop(e.name,decision.get("source_group","")):
            continue  # continuous programme loops are never verified live fixtures
        ev = events.find_event(e.name, listings.get(key), sched, now, decision.get("source_group",""))
        include = ended = False
        if ev and ev.get("verified") and ev.get("confidence",0) >= 95:
            start = events.parse_iso(ev["start"]) or now
            if start > now:
                include = good or passed or events.is_event_feed(e.name)  # only dedicated feeds can be added early
            elif good or passed:
                include = True
        elif prev:
            # Event-only feeds stay until their stream fails or KEEP_DAYS after
            # the event, whichever comes first; always-on channels leave once
            # the guide shows no live event.
            start=events.parse_iso(prev.get("start",""))
            stop=events.parse_iso(prev.get("stop",""))
            prior_status=sched.prior_status(prev,now)
            if start:
                deadline=stop or start+dt_minutes(events.MAX_EVENT_HOURS*60)
                ended=prior_status=="completed" or bool(prior_status!="in_progress" and stop and stop<=now)
                # Missing fresh evidence never asserts LIVE NOW. Retain a playable
                # dedicated feed in Sports - Events, bounded by the existing retention.
                recent=now<deadline+dt_minutes(events.KEEP_DAYS*24*60)
                if (prev.get("feed") or events.is_event_feed(e.name)) and good and not failed and recent and prior_status!="canceled":
                    include,ev=True,dict(prev,status="completed" if ended else "unverified",
                                         label=events.taxonomy.event_group(e.name,decision,"completed" if ended else "unverified"))
        if not include:
            # A completed matchup may never have been in the previous state.
            # Move a positively matched, playable completed event out of Live.
            if good and not failed and events.is_event_feed(e.name):
                past = events.completed_match(e.name, sched, now, decision.get("source_group",""))
                if past:
                    set_attr(e, "group-title", "Sports - Completed Events")
                    # Apply to the actual publish entries, not the detached prep entry.
                    for _, kept in merged:
                        if kept.url.split("|",1)[0] == key:
                            set_attr(kept, "group-title", "Sports - Completed Events")
            # Not live: label a past game or event airing now as a replay.
            continue  # replays are labelled in the guide, not in channel names
        early = key not in keep_keys
        when = events.time_tag(ev["start"])
        title = ev.get("title") or ""
        started = ev.get("status") == "in_progress"
        head = "ENDED" if ended else "LIVE NOW" if started else "DELAYED" if ev.get("status") == "delayed" else "UNVERIFIED" if ev.get("status") == "unverified" else when
        tag = f"{head}: {title}" if title else head
        base = events.central_label(e.name, events.parse_iso(ev["start"]) or now, True)
        info = {"label": ev["label"], "start": ev["start"], "stop": ev.get("stop", ""), "title": title,
                "base": base, "name": f"{base} | {tag}" if tag else base, "when": when,
                "early": early, "feed": bool((prev or {}).get("feed") or early or events.is_event_feed(e.name)),
                "verified": ev.get("status") not in ("unverified","completed"), "confidence": ev.get("confidence",95), "method": ev.get("method","retained verified event"),
                "event_id": ev.get("event_id",""), "status": "completed" if ended else ev.get("status","unverified"),
                "broadcast_networks": ev.get("broadcast_networks",[]) if ev.get("status") not in ("unverified","completed") and not ended else []}
        info["programme_start"] = ev.get("programme_start","")
        info["programme_title"] = ev.get("programme_title","")
        info["broadcast_match"] = events.corroborating_network(e.name, e.attr("tvg-name"), info["broadcast_networks"])
        state[key] = {k: info[k] for k in ("label", "start", "stop", "title", "base", "feed", "verified", "confidence", "method", "event_id", "status", "broadcast_networks", "broadcast_match", "programme_start", "programme_title")}
        live[key] = info
    # Apply to the playlist list.
    # Channel names never change (TiviMate recordings and favorites follow
    # them); only the group moves. The event shows in the guide's titles.
    for _, e in merged:
        info = live.get(e.url.split("|", 1)[0])
        if info and info["label"]:
            set_attr(e, "group-title", info["label"])
    for key, info in live.items():
        if key not in keep_keys and info["label"]:
            order, e = by_key[key]
            set_attr(e, "group-title", info["label"])
            merged.append((order, e))
    events.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    events.STATE_FILE.write_text(json.dumps(state, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    # Count multiple feeds for the same verified event without removing working
    # alternatives or altering stable channel identities.
    event_counts = {}
    for info in live.values():
        if info["verified"] and info["event_id"]:
            identity = (info["label"], info["event_id"], info["start"])
            event_counts[identity] = event_counts.get(identity, 0) + 1
    log(f"live events: {sum(n > 1 for n in event_counts.values())} verified events have multiple feeds")
    n_live = sum(1 for i in live.values() if i["label"].startswith("Live:"))
    log(f"live events: {n_live} channels in Live categories "
        f"({sum(1 for i in live.values() if i['early'])} added before their feed is up), "
        f"{len(live) - n_live} retained outside Live")
    return live


def retained_display_name(entry,old_entry,source_label,duplicate,info=None,reference=None):
    """Preserve names and source suffixes unless a reused event slot is verified."""
    suffix=f" ({source_label})"
    info=info or {}
    reference=events.parse_iso(info.get("start","")) or reference or events.utcnow()
    if old_entry and old_entry.url.split("|",1)[0]==entry.url.split("|",1)[0]:
        old_name=old_entry.name
        old_has_suffix=old_name.endswith(suffix)
        previous_base=old_name[:-len(suffix)] if old_has_suffix else old_name
        a=events.taxonomy.norm(events.taxonomy.plain_name(events.central_label(entry.name,reference,True)))
        b=events.taxonomy.norm(events.taxonomy.plain_name(events.central_label(previous_base,reference,True)))
        reused=events.is_event_feed(entry.name) and events.taxonomy.MATCHUP.search(entry.name) and info.get("verified") and info.get("status") in ("upcoming","in_progress","delayed") and a!=b
        if not reused:
            return old_name
        return entry.name+suffix if (duplicate or old_has_suffix) and not entry.name.endswith(suffix) else entry.name
    return entry.name+suffix if duplicate and not entry.name.endswith(suffix) else entry.name

def normalized_channel_name(entry, info=None, decision=None, reference=None):
    """Only explicit sports/event clocks change; all other published names are stable."""
    info=info or {}
    decision=decision or {}
    cleaned=lineup_policy.display_name(entry.name)
    group=entry_group(entry)
    if not (group.startswith(("Live:","Sports")) or decision.get("sport") or
            str(decision.get("category","")).startswith("Sports") or events.is_event_feed(entry.name)
            or (events.taxonomy.MATCHUP.search(entry.name) and event_time.explicit_time(entry.name,reference or events.utcnow()))):
        return cleaned
    start=events.parse_iso(info.get("start",""))
    return events.central_label(cleaned,start or reference or events.utcnow(),bool(start))

def dt_minutes(m: float):
    import datetime as _dt
    return _dt.timedelta(minutes=m)


def prep_entries(prep: dict) -> list[tuple[int, Entry]]:
    return [(o, Entry(extinf=x, url=u, options=list(opts))) for o, x, u, opts in prep["entries"]]


def shard_of(url_key: str, shards: int) -> int:
    """Stable shard for a stream, spreading each server's streams across shards."""
    return int(hashlib.sha1(url_key.encode()).hexdigest()[:8], 16) % shards


def stage_check(prep: dict, shard: int = 0, shards: int = 1) -> dict[str, list[str]]:
    """Check the streams of one shard. Returns {url_key: [verdict, reason]}."""
    merged = prep_entries(prep)
    scheduled = set(prep.get("check_keys",[])) if "check_keys" in prep else None
    mine = [e for _, e in merged if (scheduled is None or e.url.split("|",1)[0] in scheduled)
            and sync_policy.shard(e.url.split("|", 1)[0], shards) == shard]
    if REQUIRE_FFMPEG and not FFMPEG:
        log(f"shard {shard + 1}/{shards}: FFmpeg is not available, so {len(mine)} streams were not "
            f"checked this run; they keep their last status")
        return {}
    random.shuffle(mine)  # spread hosts over time
    # Check the rolling Classic master, then established playback before new candidates.
    # Within each tier the randomized order still spreads host requests.
    previous_keys={e.url.split("|",1)[0] for e in parse(OUTPUT.read_text(encoding="utf-8"))} if OUTPUT.exists() else set()
    previous_keys.update(prep.get("published_keys",[]))
    mine=list(sync_policy.fair_order(mine,previous_keys))
    log(f"shard {shard + 1}/{shards}: checking {len(mine)} of {len(merged)} streams with "
        f"{'FFmpeg' if FFMPEG else 'HTTP only (FFmpeg not found)'}{', strict' if STRICT else ''}")
    t0 = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=LINK_WORKERS)
    futures = {pool.submit(check_stream, e): e for e in mine}
    done, pending = wait(futures, timeout=LINK_BUDGET)
    pool.shutdown(wait=False, cancel_futures=True)
    results: dict[str, list[str]] = {}
    throttled = 0
    for fut in done:
        try:
            verdict, reason = fut.result()
        except Exception as err:
            verdict, reason = UNKNOWN, str(err)
        if is_throttled(verdict, reason):
            throttled += 1  # record a cooldown, never a failed playback sample
        results[futures[fut].url.split("|", 1)[0]] = [verdict, input_safety.redacted(reason)]
    # Prior VOD records hide later failures from the candidate's normal logs.
    # Report this exact source even if it is still absent from the lineup.
    for entry in mine:
        key = entry.url.split("|", 1)[0]
        if sync_policy.classic(key, entry):
            verdict, detail = results.get(key, (UNKNOWN, "probe exceeded the shard time budget"))
            log(f"Boomerang Classic live probe: {verdict} ({detail})")
            break
    if throttled:
        log(f"shard {shard + 1}/{shards}: {throttled} streams answered 'too many requests'; "
            f"they keep their last status")
    log(f"shard {shard + 1}/{shards}: {len(done)} checked, {len(pending)} not finished, "
        f"{time.monotonic() - t0:.0f}s")
    return results


def publication_hold_reason(prep, results, previous, check_links):
    """Fail closed on upstream/check outages, not intentional exclusions."""
    if not previous:
        return ""
    failed_sources={s[0] for s,status in zip(prep.get("sources",[]),prep.get("status",[])) if status.startswith("FAILED, no")}
    if failed_sources and any(e.attr("source") in failed_sources for e in previous.values()):
        return "Previously published source has no usable download or cache."
    if not check_links or not prep.get("entries"):
        return ""
    current={u.split("|",1)[0] for _,_,u,_ in prep["entries"]}
    protected={e.url.split("|",1)[0] for e in previous.values() if e.attr("group-title")!="Not Working" and not events.is_event_feed(e.name)} & current
    checked={key for key in protected if key in results and results[key] and not is_throttled(*results[key])}
    if protected and len(checked)/len(protected)<MIN_CHECK_COVERAGE:
        return f"Only {len(checked)}/{len(protected)} previously working streams checked; hold previous publication."
    if checked and sum(is_failure(results[key][0]) for key in checked)/len(checked)>MAX_DEAD_RATIO:
        return "Widespread failures among previously working streams; hold previous publication."
    return ""

def refresh_publish_categories(prep):
    """Use the current guide, including a guide rebuilt by this run. Keep exclusions."""
    if not prep.get("decisions"):
        return prep
    guide=events.load_json(Path(os.getenv("EPG_MAP_FILE",".schedule/epg-map.json")))
    rules=read_exclusions()
    result=dict(prep,entries=[],decisions=dict(prep["decisions"]),policy_excluded=dict(prep.get("policy_excluded",{})),policy_examples=list(prep.get("policy_examples",[])))
    for order,entry in prep_entries(prep):
        key=entry.url.split("|",1)[0]
        cid=stable_id(key)
        prior=prep["decisions"].get(cid,{})
        source_group=prior.get("source_group","")
        info=guide.get(key,{}) or {}
        d=categories.classify(lineup_policy.display_name(entry.name),source_group,(info.get("genre_minutes") or info.get("genres")) if info.get("verified") else None,key,entry.attr("tvg-id"))
        d=lineup_policy.classify(entry.name,source_group,d,entry.attr("tvg-id"))
        d.update(source_group=source_group,legacy_group=prior.get("legacy_group",""))
        source=prep["sources"][order][0]
        reason=lineup_policy.exclusion_reason(entry.name,source_group,entry.attr("tvg-id"),d)
        if reason:
            result["excluded"]=result.get("excluded",0)+1
            counts=result["policy_excluded"];counts[reason]=counts.get(reason,0)+1
            if len(result["policy_examples"])<100:result["policy_examples"].append({"id":cid,"name":entry.name,"reason":reason})
            continue
        active_rules=lineup_policy.editorial_rules(rules,entry.name,source_group,d)
        if active_rules and any(is_excluded(active_rules,source,group,entry.name) for group in
            (source_group or NO_GROUP,prior.get("legacy_group",""),prep.get("legacy_history",{}).get(cid,""),prior.get("category",""),d["category"],live_tv_group(d["category"]),"Spanish" if d.get("language")=="es" else "")):
            result["excluded"]=result.get("excluded",0)+1
            continue
        set_attr(entry,"group-title",d["category"])
        result["decisions"][cid]=d
        result["entries"].append([order,entry.extinf,entry.url,entry.options])
    return result

def stage_publish(prep: dict, results: dict[str, list[str]]) -> int:
    prep=refresh_publish_categories(prep)
    throttles={k:v for k,v in results.items() if len(v)==2 and is_throttled(*v)}
    results={k:v for k,v in results.items() if k not in throttles}
    sources = [tuple(s) for s in prep["sources"]]
    prune_cache(sources)
    status, found, epg_urls = prep["status"], prep["found"], prep["epg"]
    merged = prep_entries(prep)
    # A definitive VOD result cannot ride the normal one-failure allowance,
    # the recordings grace period, or the early-event insertion path.
    prior_health = load_health()
    quarantine = {k for k,r in prior_health.items() if r.get("vod") and (results.get(k) or [None])[0] != ALIVE}
    quarantine.update(k for k,v in results.items() if v and v[0] == VOD)
    prep["vod_quarantine"] = sorted(quarantine)
    merged = [(o,e) for o,e in merged if not vod_reason(e) and e.url.split("|",1)[0] not in quarantine]
    previous = {e.attr("tvg-id"): e for e in parse(OUTPUT.read_text(encoding="utf-8"))} if OUTPUT.exists() else {}
    hold=publication_hold_reason(prep,results,previous,CHECK_LINKS)
    if hold:
        warn(hold)
        write_summary([],len(previous),hold)
        return 2
    sources_ok = sum(1 for st in status if not st.startswith("FAILED, no"))
    dead_counts = [0] * len(sources)
    not_working: list = []  # recently played but failing: listed under "Not Working"
    note = ""
    reasons: dict[str, int] = {}

    if CHECK_LINKS:
        unchecked = sum(1 for _, e in merged if e.url.split("|", 1)[0] not in results)
        verdicts = [v for v, _ in results.values()]
        for v in verdicts:
            reasons[v] = reasons.get(v, 0) + 1
        if unchecked:
            reasons["not checked"] = unchecked
            note = f"{unchecked} streams were not checked this run."
        log("check results: " + ", ".join(f"{n} {v}" for v, n in reasons.items()))
        health = load_health()
        if not previous and merged and verdicts.count(DEAD) > len(merged) * MAX_DEAD_RATIO:
            msg = (f"{verdicts.count(DEAD)} of {len(merged)} streams looked dead, which points to a "
                   f"network problem on the runner. Kept the previous playlist.")
            log(msg)
            if OUTPUT.exists():
                write_summary([], 0, msg, reasons)
                return 2
            warn("No previous playlist and widespread failures; refusing unchecked publication.")
            return 2
        else:
            new_health: dict[str, dict] = {}
            keep = []
            not_working: list = []
            now_ts = int(time.time())
            previous_keys={e.url.split("|",1)[0] for e in previous.values()}
            for item in merged:
                key = item[1].url.split("|", 1)[0]
                rec = dict(health.get(key) or {})
                hist = rec.get("h", "")
                was_good = is_good(hist)
                verdict, reason = results.get(key, (None, ""))
                # A finite previous broadcast says nothing about its newly
                # verified live replacement. Only a real pass clears quarantine.
                if rec.get("vod") and verdict == ALIVE and sync_policy.classic(key, item[1]):
                    hist = ""
                    rec.pop("why", None)
                if key in throttles:
                    rec.update(sync_policy.throttle(rec,now_ts,key in previous_keys))
                if verdict is not None:
                    rec["checked"]=now_ts
                    rec.pop("retry_at",None);rec.pop("throttle_count",None)
                    failed = is_failure(verdict)
                    hist = (hist + ("F" if failed else "P"))[-WINDOW:]
                    if failed:
                        rec["why"] = f"{verdict}: {reason}"[:200]
                        log(f"  {verdict} ({hist.count('F')}/{len(hist)} recent fails): "
                            f"[{sources[item[0]][0]}] {item[1].name}: {reason}")
                    elif "F" not in hist:
                        rec.pop("why", None)
                    if not failed:
                        rec["ok"] = now_ts  # last time this stream played
                rec["h"] = hist
                good = is_good(hist)
                if good and not was_good and len(hist) > 1:
                    log(f"  back in: [{sources[item[0]][0]}] {item[1].name}")
                if good:
                    keep.append(item)
                else:
                    dead_counts[item[0]] += 1
                    # Keep a channel that played recently listed (in "Not Working"),
                    # so a scheduled TiviMate recording still finds its channel.
                    if now_ts - int(rec.get("ok", 0)) < KEEP_LISTED_H * 3600:
                        not_working.append(item)
                if hist or key in throttles or rec.get("retry_at"):
                    metrics = health_metrics(hist, reason if verdict == ALIVE else "")
                    if verdict is None and isinstance(rec.get("metrics"),dict):
                        metrics = rec["metrics"]
                    rec["metrics"] = metrics
                    new_health[key] = {k: rec[k] for k in ("h", "why", "ok", "metrics","checked","retry_at","throttle_count") if k in rec}
            current_keys={u.split("|",1)[0] for _,_,u,_ in prep["entries"]}
            for key in quarantine & current_keys:
                rec=dict(health.get(key,{}) or {})
                if key in results:rec["checked"]=now_ts
                if key in throttles:rec.update(sync_policy.throttle(rec,now_ts,key in previous_keys))
                new_health[key] = {**{k:rec[k] for k in ("checked","retry_at","throttle_count") if k in rec},"h":"F","why":"vod: positive on-demand evidence","vod":True}
            save_health(new_health)
        merged = keep
        log(f"left out {sum(dead_counts)} streams")

    # Live events: channels with a game now or within the next hours move to
    # "Live: <Sport> - <League>" (see scripts/events.py).
    live = live_pass(prep, merged, results if CHECK_LINKS else {})
    listed_keys = {e.url.split("|", 1)[0] for _, e in merged}
    nw_keys: set[str] = set()
    for order, e in not_working:
        k = e.url.split("|", 1)[0]
        if k not in listed_keys:
            set_attr(e, "group-title", categories.NOT_WORKING)
            merged.append((order, e))
            nw_keys.add(k)

    # Dedicated event feeds are organized by sport/competition even when their
    # current live status is unverified. Never label them LIVE NOW without evidence.
    for _,e in merged:
        if entry_group(e)=="Sports - Events":
            d=prep.get("decisions",{}).get(stable_id(e.url.split("|",1)[0]),{})
            set_attr(e,"group-title",events.taxonomy.event_group(e.name,d))

    # Keep event verification independent of the shared category.
    # Derive publication metadata from current source names, never inherited
    # x-event-* attributes or previously retained display names.
    event_reference = events.utcnow()
    for _, entry in merged:
        end=name_start(entry.extinf)
        if end>=0:
            entry.extinf=re.sub(r'\s+x-(?:event-[\w-]+|playback-status)="[^"]*"', "", entry.extinf[:end],flags=re.I)+entry.extinf[end:]
        k = entry.url.split("|", 1)[0]
        info = live.get(k)
        if entry_group(entry).startswith("Live: "):
            set_attr(entry, "x-event-status", (info or {}).get("status", "unverified"))
            evidence = info or {}
            start = events.parse_iso(evidence.get("start",""))
            source = ("schedule" if evidence.get("event_id") else "guide") if evidence.get("verified") else "retained"
            if not start:
                # An explicitly dated, zoned provider clock is useful, but
                # must not be represented as an independently verified start.
                start=event_time.explicit_time(entry.name,event_reference,dated_only=True)
                if start and not (event_reference-dt_minutes(events.MAX_EVENT_HOURS*60)<=start<=event_reference+dt_minutes(events.LEAD_HOURS*60)):
                    start=None
                source="provider" if start else "unknown"
            set_attr(entry,"x-event-start",start.isoformat() if start else "")
            set_attr(entry,"x-event-time-source",source)
            set_attr(entry,"x-event-reference",event_reference.isoformat())
            set_attr(entry,"x-event-feed","yes" if evidence.get("feed") or events.is_event_feed(entry.name) or not info else "no")
            set_attr(entry,"x-event-title",evidence.get("title") or entry.name)
            set_attr(entry,"x-event-stop",evidence.get("stop",""))
            if evidence.get("programme_start") and evidence.get("verified"):
                set_attr(entry,"x-event-programme-start",evidence["programme_start"])
                set_attr(entry,"x-event-programme-title",evidence.get("programme_title",""))
            verdict=(results.get(k) or [None])[0]
            playback=("pending" if (info or {}).get("early") else "passed" if verdict==ALIVE
                      else "recent-failure" if verdict and is_failure(verdict) else "not-checked")
            set_attr(entry, "x-playback-status", playback)
        if entry_group(entry) == "Sports - Completed Events" or entry_group(entry).endswith(" (Ended)"):
            set_attr(entry, "x-event-status", "completed")
        normalize_live_tv(entry)

    # Point each channel at its permanent id in the combined guide, and fill
    # missing logos from the guide.
    guide_url = os.getenv("GUIDE_URL", "")
    epg_map: dict = {}
    try:
        epg_map = json.loads(Path(os.getenv("EPG_MAP_FILE", ".schedule/epg-map.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        epg_map = {}
    for _, entry in merged:
        key = entry.url.split("|", 1)[0]
        # The permanent id is set every run, guide or not: TiviMate ties the
        # guide (and so scheduled recordings) to it.
        set_attr(entry, "tvg-id", stable_id(key))
        if True:
            info = epg_map.get(key)
            logo = info.get("logo", "") if isinstance(info, dict) else ""
            if logo and not entry.attr("tvg-logo"):
                set_attr(entry, "tvg-logo", logo)

    # Cap equivalent channels only after health and event eligibility are known.
    # Unselected URLs remain in prep/health for later failover and rechecks.
    raw_by_key={e.url.split("|",1)[0]:e for _,e in prep_entries(prep)}
    previous_keys={e.url.split("|",1)[0] for e in previous.values()}
    before_cap=len(merged)
    schedules=lineup_policy.guide_evidence(merged)
    log(f"lineup policy: {len(schedules)} verified multi-programme schedule fingerprints")
    merged,duplicate_dropped,duplicate_families=lineup_policy.select(merged,raw_by_key,
        prep.get("decisions",{}),epg_map,load_health() if CHECK_LINKS else {},previous_keys,schedules=schedules)
    published_keys={e.url.split("|",1)[0] for _,e in merged}
    nw_keys.intersection_update(published_keys)
    live={k:v for k,v in live.items() if k in published_keys}
    policy_report={"before_cap":before_cap,"after_cap":len(merged),"duplicates_removed":len(duplicate_dropped),
        "families":duplicate_families,"international_excluded":prep.get("policy_excluded",{}),
        "international_examples":prep.get("policy_examples",[]),
        "previous_ids_not_retained":sorted(set(previous)-{e.attr("tvg-id") for _,e in merged})}
    policy_path=Path(".schedule/lineup-policy.json")
    policy_path.parent.mkdir(parents=True,exist_ok=True)
    policy_path.write_text(json.dumps(policy_report,ensure_ascii=False,sort_keys=True,separators=(",",":"))+"\n",encoding="utf-8")
    log(f"lineup policy: {before_cap} eligible -> {len(merged)} published; {len(duplicate_dropped)} redundant streams removed; international exclusions {prep.get('policy_excluded',{})}")

    # Categories A to Z (Other last); channels A to Z inside each category;
    # same name in the same category: the playlists.txt order decides, and
    # each copy gets its playlist name added so the copies can be told apart.
    merged.sort(key=lambda item: (categories.sort_key(entry_group(item[1])),
                                  categories.name_key(item[1].name), item[0]))
    # Decided from every listed stream (working or not) and its regular
    # category, so a channel's name never changes because another copy
    # stopped working or went live.
    seen_names: dict[tuple[str, str], int] = {}
    base_group: dict[str, str] = {}
    for _, e in prep_entries(prep):
        k = (prep.get('legacy_groups', {}).get(stable_id(e.url.split('|', 1)[0]), entry_group(e)), e.name.casefold())
        seen_names[k] = seen_names.get(k, 0) + 1
        base_group[e.url.split("|", 1)[0]] = k[0]
    for order, e in merged:
        key = e.url.split("|", 1)[0]
        old_entry = previous.get(stable_id(key))
        duplicate=seen_names.get((base_group.get(key,""),e.name.casefold()),0)>1
        e.rename(retained_display_name(e,old_entry,sources[order][0],duplicate,live.get(key)))
        d=prep.get("decisions",{}).get(stable_id(key),{})
        e.rename(normalized_channel_name(e,live.get(key),d))
        e.rename(events.taxonomy.local_display_name(e.name,d))
        raw=raw_by_key.get(key,e)
        set_attr(e,"group-title",lineup_policy.published_group(raw.name,entry_group(e),d))
        e.rename(lineup_policy.published_name(e.name,e.attr("source"),lineup_policy.loop(raw.name,d.get("source_group",""))))
    merged.sort(key=lambda item: (categories.sort_key(entry_group(item[1])),
                                  categories.name_key(item[1].name), item[0]))
    kept = [0] * len(sources)
    for order, _ in merged:
        kept[order] += 1
    first = '#EXTM3U x-ledger-event-start="1"'
    if guide_url:  # always the same guide address, so TiviMate's EPG source never changes
        first += f' url-tvg="{guide_url}" x-tvg-url="{guide_url}"'
    elif epg_urls:
        first += f' x-tvg-url="{",".join(epg_urls)}"'
    header = [first]
    for i, (title, url) in enumerate(sources):
        header.append(f"# source: {title} | {kept[i]} channels | {url}")
    content = "\n".join(header) + "\n" + "\n".join(entry.render() for _, entry in merged) + "\n"
    rows = [(t, status[i], found[i], kept[i], dead_counts[i]) for i, (t, _) in enumerate(sources)]

    # Lineup listing: every non-excluded channel, grouped, with how many are playing.
    published_by_key = {e.url.split("|", 1)[0]:e for _,e in merged}
    playing_keys = set(published_by_key)
    grouped: dict[tuple[int, str], list[Entry]] = {}
    for order, e in prep_entries(prep):
        k = e.url.split("|", 1)[0]
        info = live.get(k)
        if k in published_by_key:
            e.rename(published_by_key[k].name)
        else:
            e.rename(normalized_channel_name(e,info,prep.get("decisions",{}).get(stable_id(k),{})))
        if info and info["label"]:
            set_attr(e, "group-title", info["label"])
        elif k in nw_keys:
            set_attr(e, "group-title", categories.NOT_WORKING)
        if entry_group(e)=="Sports - Events":
            set_attr(e,"group-title",events.taxonomy.event_group(e.name,prep.get("decisions",{}).get(stable_id(k),{})))
        e.rename(events.taxonomy.local_display_name(e.name,prep.get("decisions",{}).get(stable_id(k),{})))
        # Match the exact published group (including Movie Channels).
        if k in published_by_key:
            set_attr(e, "group-title", entry_group(published_by_key[k]))
        else:
            set_attr(e, "group-title", live_tv_group(entry_group(e)))
        grouped.setdefault((order, entry_group(e)), []).append(e)
    health_now = load_health() if CHECK_LINKS else {}

    def status(e: Entry) -> str:
        key = e.url.split("|", 1)[0]
        rec = health_now.get(key) or {}
        info = live.get(key)
        if key in duplicate_dropped:
            return "BAD: alternate not published (two-stream limit)"
        if info and info.get("early"):
            return f"OK: upcoming event; playback pending, starts {info['when']}"
        if key in nw_keys:
            word = STATUS_WORDS.get(rec.get("why", "").split(":", 1)[0].strip(), "failing")
            until = int(rec.get("ok", 0)) + int(KEEP_LISTED_H * 3600)
            return f"LISTED: not working ({word}), kept for recordings until {lineup_time(until)}"
        if key in playing_keys:
            # Kept under the one-blip allowance, but its latest check failed.
            if rec.get("h", "").endswith("F"):
                word = STATUS_WORDS.get(rec.get("why", "").split(":", 1)[0].strip(), "failed")
                return f"OK: last check {word}"
            if entry_group(e).startswith("Live: ") and (not info or info.get("status")=="unverified"):
                return "OK: event status unverified"
            return "OK"
        if rec.get("h", "").endswith("P"):
            return "BAD: recovering"  # latest check passed; back in once its record is clean
        why = rec.get("why", "")
        word = STATUS_WORDS.get(why.split(":", 1)[0].strip(), "")
        return f"BAD: {word}" if word else "BAD: not checked yet"

    lineup = []
    ok_lines = 0
    for (order, group) in sorted(grouped, key=lambda k: (k[0], categories.sort_key(k[1]))):
        es = sorted(grouped[(order, group)], key=lambda e: categories.name_key(e.name))
        names = [[e.name, status(e)] for e in es]  # every copy, each with its own status
        ok_lines += sum(1 for _, st in names if st.startswith(("OK", "LISTED")))
        playing = sum(1 for e in es if e.url.split("|", 1)[0] in playing_keys
                      and e.url.split("|", 1)[0] not in nw_keys
                      and not (live.get(e.url.split("|", 1)[0]) or {}).get("early"))
        lineup.append([sources[order][0], group, playing, names])
    # The lineup and the playlist come from the same data; say so if they ever differ.
    if ok_lines != len(merged):
        warn(f"lineup.txt lists {ok_lines} OK/LISTED channels but the playlist has {len(merged)}")
    summary = lineup_summary(prep, sources, status_list=[st for st in prep["status"]],
                             listed=[sum(1 for o, _ in prep_entries(prep) if o == i) for i in range(len(sources))],
                             kept=[sum(1 for o, e in merged if o == i and e.url.split("|", 1)[0] not in nw_keys
                                       and not (live.get(e.url.split("|", 1)[0]) or {}).get("early"))
                                   for i in range(len(sources))],
                             not_working=len(nw_keys))
    payload = {"groups": lineup, "summary": summary}
    nothing_listed = not prep["entries"]  # everything excluded on purpose
    if not merged and not nothing_listed and OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8").count("#EXTINF"):
        msg = "No streams passed this run. Kept the previous playlist instead of publishing an empty one."
        warn(msg)
        write_summary(rows, 0, msg, reasons)
        return 2
    size = len(content.encode("utf-8"))
    if size > MAX_OUTPUT_BYTES:
        msg = f"Output would be {size // (1024 * 1024)} MB, over GitHub's 100 MB file limit. Kept the old file."
        warn(msg)
        write_summary([], len(merged), msg)
        return 2
    old = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    recording_safety_check(old, merged, sources)
    import audit
    audit.write_publish_audit(previous, merged, prep.get('decisions', {}), epg_map, live)
    category_evidence={}
    for _,e in merged:
        cid=e.attr("tvg-id")
        d=prep.get("decisions",{}).get(cid,{})
        category_evidence[cid]={k:d.get(k) for k in ("category","confidence","reason","review","canonical_name","source_group")}
    evidence_path=Path(".schedule/category-evidence.json")
    evidence_path.parent.mkdir(parents=True,exist_ok=True)
    evidence_path.write_text(json.dumps(category_evidence,ensure_ascii=False,sort_keys=True,separators=(",",":"))+"\n",encoding="utf-8")
    if "legacy_history" in prep:
        Path(".schedule").mkdir(exist_ok=True)
        Path(".schedule/classification-legacy.json").write_text(json.dumps(prep["legacy_history"],sort_keys=True)+"\n",encoding="utf-8")
    Path(os.getenv("LINEUP_WORK", "work/lineup.json")).parent.mkdir(parents=True, exist_ok=True)
    Path(os.getenv("LINEUP_WORK", "work/lineup.json")).write_text(json.dumps(payload), encoding="utf-8")
    write_lineup(payload)
    if old == content:
        log(f"no changes ({len(merged)} channels)")
        note = (note + " No changes since the last run.").strip()
    else:
        OUTPUT.write_text(content, encoding="utf-8")
        log(f"wrote {OUTPUT} with {len(merged)} channels from {sources_ok}/{len(sources)} sources")
    write_summary(rows, len(merged), note, reasons)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Merge and check playlists.")
    ap.add_argument("--stage", choices=["all", "fetch", "check", "publish", "lineup"], default="all")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--work", default="work")
    args = ap.parse_args()
    work = Path(args.work)

    if args.stage == "all":
        prep = stage_fetch()
        if prep is None:
            return 1
        results = stage_check(prep) if CHECK_LINKS else {}
        return stage_publish(prep, results)
    if args.stage == "lineup":
        # Rewrite INCLUDED from this run's data, keeping the latest EXCLUDED.
        write_lineup(json.loads((work / "lineup.json").read_text(encoding="utf-8")))
        return 0
    if args.stage == "fetch":
        prep = stage_fetch()
        if prep is None:
            print("none")  # nothing to check; the workflow skips the rest
            return 0
        work.mkdir(parents=True, exist_ok=True)
        mode=os.getenv("SYNC_MODE","full")
        health=load_health()
        previous={e.url.split("|",1)[0] for e in parse(OUTPUT.read_text(encoding="utf-8"))} if OUTPUT.exists() else set()
        now=int(time.time())
        prep["mode"]=mode
        prep["started"]=now
        prep["published_keys"]=sorted(previous)
        prep["check_keys"]=[e.url.split("|",1)[0] for _,e in prep_entries(prep)
            if sync_policy.due(e.url.split("|",1)[0],e,health.get(e.url.split("|",1)[0],{}),
                e.url.split("|",1)[0] in previous,mode,events.is_event_feed(e.name),now)]
        (work / "prep.json").write_text(json.dumps(prep), encoding="utf-8")
        log(f"sync mode {mode}: {len(prep['check_keys'])}/{len(prep['entries'])} stream checks due")
        print(len(prep["check_keys"]))
        return 0
    prep = json.loads((work / "prep.json").read_text(encoding="utf-8"))
    if args.stage == "check":
        results = stage_check(prep, args.shard, max(1, args.shards))
        (work / f"results-{args.shard}.json").write_text(json.dumps(results), encoding="utf-8")
        # Exit now: do not wait for any check that is still stuck on a dead server.
        sys.stderr.flush()
        sys.stdout.flush()
        os._exit(0)
    results: dict[str, list[str]] = {}
    for path in sorted(work.glob("results-*.json")):
        try:
            results.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as err:
            log(f"could not read {path}: {err}")
    code=stage_publish(prep, results)
    if code==0 and prep.get("mode") in ("full","light"):
        state=events.load_json(Path(".schedule/sync-state.json"))
        state.update(last_mode=prep["mode"],last_started=prep["started"])
        if prep["mode"]=="full":state["last_full_started"]=prep["started"]
        Path(".schedule").mkdir(exist_ok=True)
        Path(".schedule/sync-state.json").write_text(json.dumps(state,sort_keys=True)+"\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
