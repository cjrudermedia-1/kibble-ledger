#!/usr/bin/env python3
"""Merge the playlists listed in playlists.txt into one M3U file.

- Each line of playlists.txt is "Group Title | Playlist URL".
- Every channel from a playlist is put in that line's group.
- Fetches each source with retries. If a source fails, the last good copy
  in cache/ is used so one bad fetch does not empty the playlist.
- Removes duplicate stream URLs (first occurrence wins).
- Optional dead-link check (CHECK_LINKS=1).
- Writes the output only when the channel list changed.

Environment variables (all optional):
  SOURCES_FILE  default "playlists.txt"
  OUTPUT        default "merged.m3u"
  CACHE_DIR     default "cache"
  CHECK_LINKS   "1" to drop streams that do not respond, default "0"
  LINK_TIMEOUT  seconds per link check, default "8"
"""

from __future__ import annotations

import os
import re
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
LINK_TIMEOUT = float(os.getenv("LINK_TIMEOUT", "8"))
FETCH_TIMEOUT = 30
FETCH_RETRIES = 3
USER_AGENT = "Mozilla/5.0 (playlist-merger; +https://github.com/iptv-org/iptv)"

GROUP_RE = re.compile(r'group-title="([^"]*)"')


@dataclass
class Entry:
    extinf: str
    url: str
    options: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.extinf.rsplit(",", 1)[-1].strip()

    @property
    def group(self) -> str:
        m = GROUP_RE.search(self.extinf)
        return m.group(1) if m else ""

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


def load_source(title: str, url: str) -> str | None:
    cache_file = CACHE_DIR / f"{slug(title)}.m3u"
    try:
        text = fetch(url)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(text, encoding="utf-8")
        log(f"fetched {title}")
        return text
    except RuntimeError as err:
        log(str(err))
        if cache_file.exists():
            log(f"using cached copy for {title}")
            return cache_file.read_text(encoding="utf-8")
        log(f"no cache for {title}; skipping")
        return None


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


def set_group(entry: Entry, title: str) -> None:
    new_group = f'group-title="{title}"'
    if GROUP_RE.search(entry.extinf):
        entry.extinf = GROUP_RE.sub(new_group, entry.extinf, count=1)
    else:
        head, sep, tail = entry.extinf.rpartition(",")
        entry.extinf = f"{head} {new_group}{sep}{tail}"


def is_alive(url: str) -> bool:
    # Strip Kodi-style "|header=value" suffixes before checking.
    clean = url.split("|", 1)[0]
    try:
        req = urllib.request.Request(clean, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-1023"})
        with urllib.request.urlopen(req, timeout=LINK_TIMEOUT) as resp:
            return resp.status < 400
    except Exception:
        return False


def main() -> int:
    merged: list[tuple[int, Entry]] = []
    seen: set[str] = set()
    sources_ok = 0

    sources = read_sources()
    if not sources:
        log(f"no playlists listed in {SOURCES_FILE}")
        return 1

    for order, (title, url) in enumerate(sources):
        text = load_source(title, url)
        if text is None:
            continue
        sources_ok += 1
        for entry in parse(text):
            key = entry.url.split("|", 1)[0]
            if key in seen:
                continue
            seen.add(key)
            set_group(entry, title)
            merged.append((order, entry))

    if sources_ok == 0:
        log("no sources available; leaving existing output untouched")
        return 1

    if CHECK_LINKS:
        with ThreadPoolExecutor(max_workers=16) as pool:
            alive = list(pool.map(lambda item: is_alive(item[1].url), merged))
        dropped = len(merged) - sum(alive)
        merged = [item for item, ok in zip(merged, alive) if ok]
        log(f"link check dropped {dropped} dead streams")

    # Groups keep the order of playlists.txt; channels are A to Z inside each group.
    merged.sort(key=lambda item: (item[0], item[1].name.lower()))
    body = "\n".join(entry.render() for _, entry in merged)
    content = f"#EXTM3U\n{body}\n"

    if OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8") == content:
        log(f"no changes ({len(merged)} channels)")
    else:
        OUTPUT.write_text(content, encoding="utf-8")
        log(f"wrote {OUTPUT} with {len(merged)} channels from {sources_ok}/{len(sources)} sources")
    return 0


if __name__ == "__main__":
    sys.exit(main())
