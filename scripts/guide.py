#!/usr/bin/env python3
"""Build one XMLTV guide for every channel in the merged playlist.

For each channel, guide sources are tried in this order:
  1. The guide its own playlist points to (x-tvg-url / url-tvg in the
     playlist header, or tvg-url on the channel).
  2. The EPG lines in playlists.txt, top to bottom.
  3. A generic guide: evenly spaced blocks titled with the channel name.
A source only counts for a channel if it has listings for that channel in
the coming hours; otherwise the next source is tried.

Matching, per source (balanced):
  1. Exact tvg-id.
  2. Call sign for local stations (KTRK, WFAA-DT ...), unless the channel is
     a numbered sub-channel like 5.2.
  3. Cleaned-up name (quality, region and feed tags removed).
  4. Close fuzzy name match (very similar names only).

EPG lines in playlists.txt:  EPG <any name> | <URL to .xml or .xml.gz>

Writes:
  ledger.xml.gz               the guide (name set by GUIDE_OUTPUT)
  .schedule/epg-map.json      {stream URL: guide channel id}
  .schedule/guide-meta.json   when it was built and for which channels

Environment variables (all optional):
  GUIDE_OUTPUT       default "ledger.xml.gz"
  GUIDE_REFRESH_H    rebuild at most this often unless channels change, default "6"
  GUIDE_DAYS         days of listings to keep, default "3"
  GENERIC_BLOCK_MIN  length of generic guide blocks in minutes, default "60"
  MATCHING           "strict", "balanced" or "aggressive", default "balanced"
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402  (shares playlist parsing and settings)
import events  # noqa: E402

GUIDE_OUTPUT = Path(os.getenv("GUIDE_OUTPUT", "ledger.xml.gz"))
GUIDE_REFRESH_H = float(os.getenv("GUIDE_REFRESH_H", "6"))
GUIDE_DAYS = float(os.getenv("GUIDE_DAYS", "3"))
GENERIC_BLOCK_MIN = max(5, int(os.getenv("GENERIC_BLOCK_MIN", "60")))
MATCHING = os.getenv("MATCHING", "balanced").lower()
MAP_FILE = Path(os.getenv("EPG_MAP_FILE", ".schedule/epg-map.json"))
META_FILE = Path(os.getenv("GUIDE_META_FILE", ".schedule/guide-meta.json"))
DOWNLOAD_TIMEOUT = 120
# Bump when the guide format changes, so the next run rebuilds it.
GUIDE_FORMAT = 5  # bump to force one rebuild after a format change (5: LIVE/REPLAY title tags)
FUZZY_CUTOFF = {"strict": 1.01, "balanced": 0.92, "aggressive": 0.82}.get(MATCHING, 0.92)
USE_CALLSIGN = MATCHING != "strict"

log = run.log

# ------------------------------------------------------------ name cleanup

NOISE_WORDS = {
    "hd", "fhd", "uhd", "sd", "4k", "8k", "hevc", "h265", "east", "eastern", "feed", "tv",
    "channel", "network", "the", "us", "usa", "united", "states", "live", "official",
    "geo", "blocked", "not", "24", "7",
}
SUFFIX_RE = re.compile(r"\.(us\d*|us_[a-z]+\d*|[a-z]{2}\d*)$", re.I)       # .us2, .us_locals1
TAGS_RE = re.compile(r"\[[^\]]*\]|\([^)]*\d{3,4}p[^)]*\)|\(\s*\d{3,4}p\s*\)", re.I)
CALLSIGN_RE = re.compile(r"\b([KW][A-Z]{2,3})(?:-?(?:DT|TV|CD|LD|LP|CA|D))?\d?\b")
SUBCHANNEL_RE = re.compile(r"\b\d{1,2}\.[2-9]\b|\bDT[2-9]\b|-TV[2-9]\b|\b[KW][A-Z]{2,3}\d\b")
WEST_RE = re.compile(r"\b(pacific|west)\b", re.I)


def clean_name(text: str) -> str:
    t = SUFFIX_RE.sub("", text.strip())
    t = TAGS_RE.sub(" ", t)
    t = t.replace("&", " and ").replace("+", " plus ")
    t = re.sub(r"[._\-/:,'!()]", " ", t).lower()
    words = [w for w in re.split(r"\s+", t) if w and w not in NOISE_WORDS]
    return " ".join(words)


def name_keys(text: str) -> set[str]:
    """The cleaned name, plus the parts around a leading abbreviation that
    spells out the following words ("fs1 fox sports 1" -> "fox sports 1", "fs1")."""
    key = clean_name(text)
    keys = {key} if key else set()
    words = key.split()
    if len(words) >= 3 and 2 <= len(words[0]) <= 6:
        abbr = words[0]
        for k in range(2, min(len(words), 6)):
            initials = "".join(w[0] for w in words[1:k + 1])
            if abbr == initials or (abbr[-1].isdigit() and abbr[:-1] == initials[:-1] and abbr[-1] == words[k]):
                keys.add(" ".join(words[1:]))
                keys.add(abbr)
                break
    return keys


def callsigns(*texts: str) -> set[str]:
    out: set[str] = set()
    for text in texts:
        if not text:
            continue
        # iptv-org ids look like ABC.us@KTRKTV
        if "@" in text:
            feed = text.split("@", 1)[1]
            m = re.match(r"([KW][A-Z]{3})", feed)
            if m:
                out.add(m.group(1))
        for m in CALLSIGN_RE.finditer(text.upper()):
            out.add(m.group(1))
    return out


# ------------------------------------------------------------ guide sources

class GuideChannel:
    __slots__ = ("id", "names", "icon", "west")

    def __init__(self, cid: str, names: list[str], icon: str):
        self.id = cid
        self.names = names
        self.icon = icon
        self.west = any(WEST_RE.search(n) for n in names + [cid])


def download(url: str, dest: Path) -> None:
    if "://" not in url:
        src = (run.REPO_ROOT / url).resolve()
        dest.write_bytes(src.read_bytes())
        return
    last: Exception | None = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": run.USER_AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
            return
        except Exception as err:  # network blips: wait and try again
            last = err
            log(f"guide: download attempt {attempt}/3 failed for {url}: {err}")
            time.sleep(5 * attempt)
    raise RuntimeError(f"could not download {url}: {last}")


def open_xml(path: Path):
    with open(path, "rb") as fh:
        magic = fh.read(2)
    return gzip.open(path, "rb") if magic == b"\x1f\x8b" else open(path, "rb")


def read_channels(path: Path) -> dict[str, GuideChannel]:
    """Read every <channel> element. Most guides list channels first, but some
    mix them in with the listings, so the whole file is scanned."""
    chans: dict[str, GuideChannel] = {}
    root = None
    with open_xml(path) as fh:
        for event, el in ET.iterparse(fh, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = el
                continue
            if el.tag == "channel":
                cid = el.get("id", "")
                names = [d.text.strip() for d in el.findall("display-name") if d.text and d.text.strip()]
                icon_el = el.find("icon")
                chans[cid] = GuideChannel(cid, names, icon_el.get("src", "") if icon_el is not None else "")
                root.clear()
            elif el.tag == "programme":
                root.clear()  # skip listings in this pass, keep memory flat
    return chans


def parse_time(value: str) -> dt.datetime | None:
    try:
        stamp, _, offset = value.strip().partition(" ")
        base = dt.datetime.strptime(stamp[:14], "%Y%m%d%H%M%S")
        if offset and re.fullmatch(r"[+-]\d{4}", offset):
            sign = 1 if offset[0] == "+" else -1
            delta = dt.timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5]))
            base = base - sign * delta
        return base.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def read_programmes(path: Path, wanted: set[str], start: dt.datetime, end: dt.datetime,
                    span: list | None = None) -> dict[str, list[bytes]]:
    """Collect <programme> elements for the wanted channel ids within the window.
    If span is given, it is filled with [earliest start, latest stop] in the file."""
    out: dict[str, list[bytes]] = {}
    root = None
    with open_xml(path) as fh:
        for event, el in ET.iterparse(fh, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = el
                continue
            if el.tag not in ("programme", "channel"):
                continue
            if el.tag == "channel":
                root.clear()  # drop finished elements so memory stays flat
                continue
            cid = el.get("channel", "")
            if span is not None:
                # Timestamps compare as text (YYYYmmddHHMMSS); close enough for a date range.
                st = el.get("start", "")[:14]
                sp = (el.get("stop", "") or st)[:14]
                if not span:
                    span.append([st, sp])
                else:
                    span[0][0] = min(span[0][0], st)
                    span[0][1] = max(span[0][1], sp)
            if cid in wanted:
                p_start = parse_time(el.get("start", ""))
                p_stop = parse_time(el.get("stop", "")) or p_start
                if p_start and p_stop and p_stop > start and p_start < end:
                    out.setdefault(cid, []).append(ET.tostring(el, encoding="utf-8"))
            root.clear()
    return out


# Channel ids that FAST services put in their stream links, e.g. Pluto
# .../channel/<24 hex>/... or jmp2.uk/plu-<id>, Samsung jmp2.uk/sam-<id>,
# Plex jmp2.uk/plex-<id>, Roku jmp2.uk/rok-<id>. The i.mjh.nz guides use the
# same ids, so these match exactly even when the channel names differ.
STREAM_ID_RES = (
    re.compile(r"/channel/([0-9a-f]{24})(?:[/?]|$)", re.I),
    re.compile(r"/(?:plu|sam|plex|rok|stv)-([A-Za-z0-9]{8,40})(?:\.m3u8|[/?]|$)"),
)


def stream_ids(url: str) -> list[str]:
    out: list[str] = []
    for rx in STREAM_ID_RES:
        for m in rx.finditer(url):
            if m.group(1).lower() not in out:
                out.append(m.group(1).lower())
    return out


class Index:
    def __init__(self, chans: dict[str, GuideChannel]):
        self.by_id = chans
        self.by_lower_id = {cid.lower(): cid for cid in chans}
        # Plex ids are "<provider>-<channel>": also index the channel part.
        self.by_tail = {cid.rsplit("-", 1)[-1].lower(): cid for cid in chans if "-" in cid}
        self.by_call: dict[str, list[str]] = {}
        self.by_name: dict[str, list[str]] = {}
        for cid, ch in chans.items():
            for cs in callsigns(cid, *ch.names):
                self.by_call.setdefault(cs, []).append(cid)
            for n in [cid] + ch.names:
                for key in name_keys(n):
                    self.by_name.setdefault(key, []).append(cid)
        self.names = list(self.by_name)

    def pick(self, cids: list[str]) -> str:
        # Prefer the East/main feed over Pacific/West copies.
        cids = sorted(set(cids), key=lambda c: (self.by_id[c].west, len(c), c))
        return cids[0]

    def match(self, tvg_id: str, name: str, url: str = "") -> tuple[str, str] | None:
        if tvg_id and tvg_id in self.by_id:
            return tvg_id, "id"
        if tvg_id and tvg_id.lower() in self.by_lower_id:
            return self.by_lower_id[tvg_id.lower()], "id"
        for sid in stream_ids(url):
            cid = self.by_lower_id.get(sid) or self.by_tail.get(sid)
            if cid:
                return cid, "stream id"
        if USE_CALLSIGN and not SUBCHANNEL_RE.search(name):
            calls = callsigns(tvg_id, name)
            hits = [cid for cs in calls for cid in self.by_call.get(cs, [])]
            if hits:
                return self.pick(hits), "call sign"
        for k in sorted(name_keys(name), key=len, reverse=True):
            if k in self.by_name:
                return self.pick(self.by_name[k]), "name"
        key = clean_name(name)
        if key and FUZZY_CUTOFF <= 1 and len(key) >= 4:
            close = difflib.get_close_matches(key, self.names, n=3, cutoff=FUZZY_CUTOFF)
            # Same first word, so "fox news" never matches "fox sports".
            close = [c for c in close if c.split()[0] == key.split()[0]]
            if close:
                return self.pick(self.by_name[close[0]]), "fuzzy"
        return None


# ------------------------------------------------------------ generic guide

CATEGORY_RE = re.compile(rb"<category[^>]*>([^<]{1,60})</category>")
TITLE_RE = re.compile(rb"<title[^>]*>([^<]{1,200})</title>")
EVENTS_FILE = Path(os.getenv("GUIDE_EVENTS_FILE", ".schedule/events.json"))
SPORTY_RE = re.compile(r"sport|football|basketball|baseball|hockey|soccer|golf|tennis|racing|mma|boxing|"
                       r"wrestl|rugby|cricket|ufc|nfl|nba|mlb|nhl|\bvs\.?\b|\bv\.\s|\s@\s|\sat\s", re.I)


def tag_title(raw: bytes, channel: str, sched) -> bytes:
    """Prefix sports listings with 'LIVE: ' or 'REPLAY: ' (see events.classify_listing).
    TiviMate shows the programme title on the info bar and names recordings after it."""
    if sched is None:
        return raw
    try:
        mt = TITLE_RE.search(raw)
        ms = re.search(rb'start="([^"]+)"', raw)
        if not mt or not ms:
            return raw
        title = escape_back(mt.group(1).decode("utf-8", "replace"))
        if title.upper().startswith(("LIVE:", "REPLAY:")):
            return raw
        start = parse_time(ms.group(1).decode())
        if not start:
            return raw
        cats = [escape_back(c.decode("utf-8", "replace")) for c in CATEGORY_RE.findall(raw)][:4]
        kind = events.classify_listing(title, cats, b"<live" in raw, start, channel, sched,
                                       dt.datetime.now(dt.timezone.utc))
        if not kind:
            return raw
        prefix = b"LIVE: " if kind == "live" else b"REPLAY: "
        return raw[:mt.start(1)] + prefix + raw[mt.start(1):]
    except Exception:
        return raw


def live_listings(rows: list[bytes], hours: int = 30) -> list:
    """Upcoming listings that could be live games/events, for scripts/events.py:
    [[start_iso, stop_iso, title, [categories], live_flag], ...]."""
    now = dt.datetime.now(dt.timezone.utc)
    end = now + dt.timedelta(hours=hours)
    out = []
    for raw in rows:
        ms = re.search(rb'start="([^"]+)"', raw)
        mp = re.search(rb'stop="([^"]+)"', raw)
        start = parse_time(ms.group(1).decode()) if ms else None
        stop = parse_time(mp.group(1).decode()) if mp else None
        if not start or start > end or (stop and stop < now):
            continue
        mt = TITLE_RE.search(raw)
        title = escape_back(mt.group(1).decode("utf-8", "replace")) if mt else ""
        cats = [escape_back(c.decode("utf-8", "replace")) for c in CATEGORY_RE.findall(raw)][:4]
        live = b"<live" in raw
        if live or SPORTY_RE.search(title + " " + " ".join(cats)):
            out.append([start.isoformat(), stop.isoformat() if stop else "", title, cats, live])
        if len(out) >= 40:
            break
    return out


def escape_back(text: str) -> str:
    return (text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
            .replace("&apos;", "'").replace("&amp;", "&"))


def generic_programmes(out_id: str, title: str, start: dt.datetime, end: dt.datetime,
                       align: bool = True) -> list[str]:
    block = dt.timedelta(minutes=GENERIC_BLOCK_MIN)
    epoch = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    # Align blocks to the clock (on the hour for 60-minute blocks). When
    # filling a gap, start exactly where the real listings stop, then align.
    t = epoch + ((start - epoch) // block) * block if align else start
    rows = []
    while t < end:
        stop = epoch + ((t - epoch) // block + 1) * block
        rows.append(
            f'<programme start="{t:%Y%m%d%H%M%S} +0000" stop="{stop:%Y%m%d%H%M%S} +0000" '
            f'channel={quoteattr(out_id)}><title lang="en">{escape(title)}</title>'
            f'<desc lang="en">{escape(title)}. No listings available for this channel.</desc></programme>'
        )
        t = stop
    return rows


# ------------------------------------------------------------ main build

def read_epg_lines() -> list[tuple[str, str]]:
    out = []
    for _, label, url in run.source_lines():
        if run.is_epg_label(label):
            url = run.normalize_url(url)
            if (label, url) not in out:
                out.append((label, url))
    return out


def plan_hash(prep: dict, epg_lines: list[tuple[str, str]]) -> str:
    h = hashlib.sha1()
    for _, xinf, url, _ in prep["entries"]:
        e = run.Entry(extinf=xinf, url=url)
        h.update(url.split("|", 1)[0].encode())
        h.update(f"{e.attr('tvg-id')}|{e.attr('tvg-url')}|{e.name}".encode())
    for order in sorted(prep.get("source_epg", {})):
        h.update(f"{order}:{prep['source_epg'][order]}".encode())
    for label, url in epg_lines:
        h.update(f"{label}|{url}".encode())
    h.update(f"{GENERIC_BLOCK_MIN}|{MATCHING}|{GUIDE_DAYS}|{GUIDE_FORMAT}".encode())
    return h.hexdigest()[:16]


def is_due(prep: dict, epg_lines: list[tuple[str, str]], force: bool) -> bool:
    if force:
        return True
    try:
        meta = json.loads(META_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if meta.get("plan") != plan_hash(prep, epg_lines):
        log("guide: channels or EPG list changed, rebuilding")
        return True
    age_h = (time.time() - meta.get("built", 0)) / 3600
    if age_h >= GUIDE_REFRESH_H:
        return True
    log(f"guide: built {age_h:.1f}h ago, next rebuild after {GUIDE_REFRESH_H:g}h")
    return False


def build(prep: dict, epg_lines: list[tuple[str, str]]) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    win_start = now - dt.timedelta(hours=2)
    win_end = now + dt.timedelta(days=GUIDE_DAYS)
    soon = now + dt.timedelta(hours=3)

    entries = run.prep_entries(prep)
    sources = prep["sources"]
    own_epg: dict[int, list[str]] = {int(k): v for k, v in prep.get("source_epg", {}).items()}

    # Each channel: its candidate guide URLs in priority order.
    chans = []
    for order, e in entries:
        own = [e.attr("tvg-url")] if e.attr("tvg-url") else []
        own += own_epg.get(order, [])
        chans.append({"order": order, "entry": e, "key": e.url.split("|", 1)[0],
                      "tvg": e.attr("tvg-id"), "name": e.name,
                      "candidates": own + [u for _, u in epg_lines]})
    all_urls: list[str] = []
    for c in chans:
        for u in c["candidates"]:
            if u not in all_urls:
                all_urls.append(u)
    log(f"guide: {len(chans)} channels, {len(all_urls)} guide sources")

    # Load every guide once, recording which channels each one can serve.
    found: dict[tuple[str, str], tuple[str, str]] = {}   # (key, url) -> (guide channel id, method)
    programmes: dict[tuple[str, str], list[bytes]] = {}
    channel_meta: dict[tuple[str, str], GuideChannel] = {}
    source_stats = []

    with tempfile.TemporaryDirectory() as tmp:
        paths = {url: Path(tmp) / f"g{n}.xml" for n, url in enumerate(all_urls)}
        errors: dict[str, str] = {}

        def fetch_one(url: str) -> None:
            try:
                download(url, paths[url])
            except Exception as err:
                errors[url] = str(err)

        t_dl = time.monotonic()
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(fetch_one, all_urls))
        log(f"guide: downloaded {len(all_urls) - len(errors)}/{len(all_urls)} guides in {time.monotonic() - t_dl:.0f}s")

        for n, url in enumerate(all_urls):
            todo = [c for c in chans if url in c["candidates"]]
            if not todo:
                continue
            path = paths[url]
            t0 = time.monotonic()
            if url in errors:
                note = run.warn if url in {u for _, u in epg_lines} else log
                note(f"guide: could not load {url} (its channels used the next guide): {errors[url][:200]}")
                source_stats.append((url, "failed", 0, 0, ""))
                continue
            try:
                index = Index(read_channels(path))
            except Exception as err:
                note = run.warn if url in {u for _, u in epg_lines} else log
                note(f"guide: could not read {url} (not a valid XMLTV file?): {str(err)[:200]}")
                source_stats.append((url, "unreadable", 0, 0, ""))
                continue
            tentative: dict[str, tuple[str, str]] = {}
            for c in todo:
                m = index.match(c["tvg"], c["name"], c["key"])
                if m:
                    tentative[c["key"]] = m
            wanted = {cid for cid, _ in tentative.values()}
            span: list = []
            try:
                progs = read_programmes(path, wanted, win_start, win_end, span)
            except Exception as err:
                log(f"guide: could not read listings in {url}: {err}")
                progs = {}
            first_t = parse_time(span[0][0]) if span else None
            last_t = parse_time(span[0][1]) if span else None
            listings = (f"{first_t:%b %d} to {last_t:%b %d}" if first_t and last_t else "none")
            used = 0
            for key, (cid, method) in tentative.items():
                rows = progs.get(cid, [])
                # Only count a guide that has listings over the next few hours.
                if not any(_starts_before(r, soon) for r in rows):
                    continue
                found[(key, url)] = (cid, method)
                programmes[(url, cid)] = rows
                channel_meta[(url, cid)] = index.by_id[cid]
                used += 1
            size_mb = path.stat().st_size / 1e6
            path.unlink(missing_ok=True)
            log(f"guide: {url}: {len(index.by_id)} channels, listings {listings}, {len(tentative)} matched, "
                f"{used} with current listings ({size_mb:.0f} MB, {time.monotonic() - t0:.0f}s)")
            stale = last_t is not None and last_t < now
            source_stats.append((url, "stale" if stale else "ok", len(tentative), used,
                                 f"{len(index.by_id)} channels, {listings}"))

    # Each channel takes the first source in ITS OWN priority order that works:
    # its playlist's own guide first, then the EPG lines top to bottom.
    result: dict[str, tuple[str, str, str]] = {}
    # An exact match on the channel id inside the stream link wins over
    # name-based matches from guides listed higher.
    for c in chans:
        hits = [(url, found[(c["key"], url)]) for url in c["candidates"] if (c["key"], url) in found]
        exact = [h for h in hits if h[1][1] in ("id", "stream id")]
        pick = (exact or hits)[:1]
        if pick:
            url, (cid, method) = pick[0]
            result[c["key"]] = (url, cid, method)

    # Write the combined guide. Every channel gets its permanent id; channels
    # that share a guide entry each get their own copy of the listings.
    epg_map: dict[str, dict] = {}
    events_out: dict[str, list] = {}
    try:  # live/replay tags in programme titles; never blocks the guide
        sched = events.Schedule(events.refresh_espn())
    except Exception as err:
        log(f"guide: live/replay tagging off this build ({err})")
        sched = None
    methods: dict[str, int] = {}
    tmp_out = GUIDE_OUTPUT.with_suffix(".tmp")
    generic_names = []
    epg_urls = [u for _, u in epg_lines]
    with gzip.open(tmp_out, "wt", encoding="utf-8", compresslevel=9) as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="ledger">\n')
        bodies: list[str] = []
        for c in chans:
            oid = run.stable_id(c["key"])
            hit = result.get(c["key"])
            if hit:
                url, cid, method = hit
                meta = channel_meta[(url, cid)]
                names = [c["name"]] + [n for n in meta.names if n != c["name"]][:2]
                out.write(f"<channel id={quoteattr(oid)}>")
                for dn in names:
                    out.write(f"<display-name>{escape(dn)}</display-name>")
                if meta.icon:
                    out.write(f"<icon src={quoteattr(meta.icon)}/>")
                out.write("</channel>\n")
                rows = programmes[(url, cid)]
                last_stop = win_start
                for raw in rows:
                    bodies.append(_retarget(tag_title(raw, c["name"], sched), oid))
                    m = re.search(rb'stop="([^"]+)"', raw)
                    stop = parse_time(m.group(1).decode()) if m else None
                    if stop and stop > last_stop:
                        last_stop = stop
                # Fill any gap after the listings end with generic blocks.
                if last_stop < win_end:
                    bodies.extend(generic_programmes(oid, c["name"], last_stop, win_end, align=False))
                genre_count: dict[str, int] = {}
                for raw in rows:
                    for g in CATEGORY_RE.findall(raw):
                        g = g.decode("utf-8", "replace").strip()
                        if g:
                            genre_count[g] = genre_count.get(g, 0) + 1
                top = sorted(genre_count, key=lambda g: -genre_count[g])[:3]
                ev = live_listings(rows)
                if ev:
                    events_out[c["key"]] = ev
                origin = "own playlist guide" if url not in epg_urls else \
                    next(lbl for lbl, u in epg_lines if u == url)
                label = f"{origin} ({method})"
                epg_map[c["key"]] = {"logo": meta.icon} if meta.icon else {}
                if top:
                    epg_map[c["key"]]["genres"] = top
            else:
                out.write(f"<channel id={quoteattr(oid)}><display-name>{escape(c['name'])}</display-name></channel>\n")
                bodies.extend(generic_programmes(oid, c["name"], win_start, win_end))
                epg_map[c["key"]] = {}
                label = "generic guide"
                generic_names.append(f"[{sources[c['order']][0]}] {c['name']}")
            methods[label] = methods.get(label, 0) + 1
        for b in bodies:
            out.write(b)
            out.write("\n")
        out.write("</tv>\n")
    tmp_out.replace(GUIDE_OUTPUT)

    MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    MAP_FILE.write_text(json.dumps(epg_map, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    EVENTS_FILE.write_text(json.dumps(events_out, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    log(f"guide: {sum(len(v) for v in events_out.values())} upcoming sports/live listings "
        f"on {len(events_out)} channels saved for live events")
    META_FILE.write_text(json.dumps({"built": int(time.time()), "plan": plan_hash(prep, epg_lines),
                                     "methods": methods}, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    log(f"guide: wrote {GUIDE_OUTPUT} ({GUIDE_OUTPUT.stat().st_size / 1e6:.1f} MB): "
        + ", ".join(f"{n} {m}" for m, n in sorted(methods.items(), key=lambda kv: -kv[1])))
    _summary(methods, source_stats, generic_names)
    return methods


def _starts_before(raw: bytes, when: dt.datetime) -> bool:
    m = re.search(rb'start="([^"]+)"', raw)
    t = parse_time(m.group(1).decode()) if m else None
    return bool(t and t < when)


def _retarget(raw: bytes, oid: str) -> str:
    text = raw.decode("utf-8")
    return re.sub(r'channel="[^"]*"', f"channel={quoteattr(oid)}", text, count=1)


def _summary(methods: dict[str, int], stats: list, generic: list[str]) -> None:
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["### Guide", "", "| Guide source used | Channels |", "|---|---|"]
    for m, n in sorted(methods.items(), key=lambda kv: -kv[1]):
        lines.append(f"| {m} | {n} |")
    lines += ["", "| Guide file | Status | Contents | Matched | Used |", "|---|---|---|---|---|"]
    for url, st, matched, used, contents in stats:
        lines.append(f"| {url.rsplit('/', 1)[-1]} | {st} | {contents} | {matched} | {used} |")
    if generic:
        lines += ["", f"<details><summary>{len(generic)} channels on the generic guide</summary>", ""]
        lines += [f"- {g}" for g in generic[:500]]
        lines += ["", "</details>"]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the combined guide.")
    ap.add_argument("--work", default="work")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    prep = json.loads((Path(args.work) / "prep.json").read_text(encoding="utf-8"))
    epg_lines = read_epg_lines()
    if not is_due(prep, epg_lines, args.force):
        return 0
    try:
        build(prep, epg_lines)
    except Exception as err:  # never fail the run; the previous guide stays published
        run.warn(f"guide rebuild failed ({type(err).__name__}: {err}); the previous guide was kept")
        GUIDE_OUTPUT.with_suffix(".tmp").unlink(missing_ok=True)
        return 0
    (Path(args.work) / "guide-built").write_text("1", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
