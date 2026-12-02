#!/usr/bin/env python3
"""Merge the playlists listed in playlists.txt into one M3U file.

- Each line of playlists.txt is "Source Label | Playlist URL".
- Each channel keeps the group-title from its own playlist.
- Each channel gets a source="<Source Label>" attribute, and the file header
  lists every merged playlist, so you can tell where a channel came from.
- Fetches each source with retries. If a fetch fails or returns no channels,
  the last good copy in cache/ is used.
- Removes duplicates by stream URL and by tvg-id (first occurrence wins).
- Optional label filter (SKIP_LABELS) and dead-link check (CHECK_LINKS).
- If the link check would drop more than half the channels, its result is
  ignored (that points to a network problem on the runner, not dead streams).
- Writes the output only when its content changed.

Environment variables (all optional):
  SOURCES_FILE   default "playlists.txt"
  OUTPUT         default "merged.m3u"
  CACHE_DIR      default "cache"
  CHECK_LINKS    "1" to drop streams that are clearly dead, default "0"
  LINK_TIMEOUT   seconds per link check, default "10"
  SKIP_LABELS    comma list of name labels to drop, e.g. "Not 24/7,Geo-blocked"
  MAX_DEAD_RATIO ignore the link check if it marks more than this share of
                 channels dead, default "0.5"
"""

from __future__ import annotations

import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

SOURCES_FILE = Path(os.getenv("SOURCES_FILE", "playlists.txt"))
OUTPUT = Path(os.getenv("OUTPUT", "merged.m3u"))
CACHE_DIR = Path(os.getenv("CACHE_DIR", "cache"))
CHECK_LINKS = os.getenv("CHECK_LINKS", "0") == "1"
LINK_TIMEOUT = float(os.getenv("LINK_TIMEOUT", "10"))
SKIP_LABELS = [s.strip().lower() for s in os.getenv("SKIP_LABELS", "").split(",") if s.strip()]
MAX_DEAD_RATIO = float(os.getenv("MAX_DEAD_RATIO", "0.5"))
FETCH_TIMEOUT = 30
FETCH_RETRIES = 3
LINK_WORKERS = 24
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# HTTP codes that mean the stream is gone. Other errors (401, 403, 429, 5xx)
# are often geo, referrer or load related, so those streams are kept.
DEAD_STATUS = {404, 410}

ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')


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
        return self.extinf.rsplit(",", 1)[-1].strip()

    def headers(self) -> dict[str, str]:
        """Request headers the player would send, taken from the entry."""
        headers = {"User-Agent": self.attr("http-user-agent") or USER_AGENT}
        referrer = self.attr("http-referrer")
        for opt in self.options:
            if opt.startswith("#EXTVLCOPT:http-referrer="):
                referrer = opt.split("=", 1)[1]
            elif opt.startswith("#EXTVLCOPT:http-user-agent="):
                headers["User-Agent"] = opt.split("=", 1)[1]
        if referrer:
            headers["Referer"] = referrer
        return headers

    def render(self) -> str:
        return "\n".join([self.extinf, *self.options, self.url])


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def fetch(url: str) -> str:
    last_err: Exception | None = None
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            if "#EXTM3U" not in text[:200]:
                raise ValueError("response is not an M3U playlist")
            return text
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as err:
            last_err = err
            log(f"  attempt {attempt}/{FETCH_RETRIES} failed for {url}: {err}")
            if attempt < FETCH_RETRIES:
                time.sleep(2 * attempt)
    raise RuntimeError(f"giving up on {url}: {last_err}")


def read_sources() -> list[tuple[str, str]]:
    """Return (group title, url) pairs from the sources file."""
    sources: list[tuple[str, str]] = []
    for n, raw in enumerate(SOURCES_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" not in line:
            log(f"{SOURCES_FILE}:{n}: expected 'Group Title | URL', skipping: {line}")
            continue
        title, url = (part.strip() for part in line.split("|", 1))
        if not title or not url:
            log(f"{SOURCES_FILE}:{n}: missing title or URL, skipping")
            continue
        sources.append((title.replace('"', "'"), url))
    return sources


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "source"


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


def load_source(title: str, url: str) -> list[Entry] | None:
    cache_file = CACHE_DIR / f"{slug(title)}.m3u"
    try:
        text = fetch(url)
        entries = parse(text)
        if not entries:
            raise RuntimeError(f"{url} returned no channels")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(text, encoding="utf-8")
        log(f"fetched {title}: {len(entries)} channels")
        return entries
    except RuntimeError as err:
        log(str(err))
        if cache_file.exists():
            entries = parse(cache_file.read_text(encoding="utf-8"))
            log(f"using cached copy for {title}: {len(entries)} channels")
            return entries
        log(f"no cache for {title}; skipping")
        return None


SOURCE_RE = re.compile(r'\s*source="[^"]*"')


def tag_source(entry: Entry, label: str) -> None:
    """Add source="<label>" to the #EXTINF attributes. Players ignore it."""
    extinf = SOURCE_RE.sub("", entry.extinf)
    # The display name starts at the first comma after the last attribute.
    last_attr = None
    for last_attr in ATTR_RE.finditer(extinf):
        pass
    search_from = last_attr.end() if last_attr else len("#EXTINF:")
    comma = extinf.find(",", search_from)
    if comma == -1:
        entry.extinf = f'{extinf} source="{label}",'
    else:
        entry.extinf = f'{extinf[:comma].rstrip()} source="{label}"{extinf[comma:]}'



def is_dead(entry: Entry) -> bool:
    """True only when the stream is clearly gone."""
    url = entry.url.split("|", 1)[0]
    headers = entry.headers()
    headers["Range"] = "bytes=0-2047"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=LINK_TIMEOUT) as resp:
            resp.read(2048)
        return False
    except urllib.error.HTTPError as err:
        return err.code in DEAD_STATUS
    except urllib.error.URLError as err:
        # DNS failure or refused connection: the host is gone.
        reason = err.reason
        return isinstance(reason, (socket.gaierror, ConnectionRefusedError))
    except Exception:
        # Timeouts, TLS quirks and resets are not proof the stream is dead.
        return False


def main() -> int:
    sources = read_sources()
    if not sources:
        log(f"no playlists listed in {SOURCES_FILE}")
        return 1

    merged: list[tuple[int, Entry]] = []
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    sources_ok = 0
    skipped_dupes = skipped_labels = 0

    for order, (title, url) in enumerate(sources):
        entries = load_source(title, url)
        if entries is None:
            continue
        sources_ok += 1
        for entry in entries:
            if SKIP_LABELS and any(f"[{label}]" in entry.name.lower() for label in SKIP_LABELS):
                skipped_labels += 1
                continue
            url_key = entry.url.split("|", 1)[0]
            tvg_id = entry.attr("tvg-id")
            if url_key in seen_urls or (tvg_id and tvg_id in seen_ids):
                skipped_dupes += 1
                continue
            seen_urls.add(url_key)
            if tvg_id:
                seen_ids.add(tvg_id)
            tag_source(entry, title)
            merged.append((order, entry))

    log(f"removed {skipped_dupes} duplicates, {skipped_labels} by label")

    if sources_ok == 0:
        log("no sources available; leaving existing output untouched")
        return 1

    if CHECK_LINKS:
        with ThreadPoolExecutor(max_workers=LINK_WORKERS) as pool:
            dead = list(pool.map(lambda item: is_dead(item[1]), merged))
        dropped = [item[1].name for item, d in zip(merged, dead) if d]
        if merged and len(dropped) > len(merged) * MAX_DEAD_RATIO:
            log(f"link check marked {len(dropped)}/{len(merged)} dead; ignoring it this run")
        else:
            merged = [item for item, d in zip(merged, dead) if not d]
            log(f"link check dropped {len(dropped)} dead streams")
            for name in dropped:
                log(f"  dead: {name}")

    # Sources keep the order of playlists.txt; channels are A to Z inside each source.
    merged.sort(key=lambda item: (item[0], item[1].name.lower()))
    counts = {i: 0 for i in range(len(sources))}
    for order, _ in merged:
        counts[order] += 1
    header = ["#EXTM3U", "#PLAYLIST:Merged playlist"]
    for i, (title, url) in enumerate(sources):
        header.append(f"# source: {title} | {counts[i]} channels | {url}")
    content = "\n".join(header) + "\n" + "\n".join(entry.render() for _, entry in merged) + "\n"

    old = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    if old == content:
        log(f"no changes ({len(merged)} channels)")
    else:
        OUTPUT.write_text(content, encoding="utf-8")
        log(f"wrote {OUTPUT} with {len(merged)} channels from {sources_ok}/{len(sources)} sources")
    return 0


if __name__ == "__main__":
    sys.exit(main())
