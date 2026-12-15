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
import shutil
from functools import lru_cache
import hashlib
import json
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402  (shares playlist parsing and settings)
import events  # noqa: E402
import taxonomy  # noqa: E402
import input_safety  # noqa: E402
import guide_cache  # noqa: E402

GUIDE_OUTPUT = Path(os.getenv("GUIDE_OUTPUT", "ledger.xml.gz"))
GUIDE_REFRESH_H = float(os.getenv("GUIDE_REFRESH_H", "6"))
GUIDE_MIN_RETAIN_RATIO = float(os.getenv("GUIDE_MIN_RETAIN_RATIO", "0.6"))
GUIDE_DAYS = float(os.getenv("GUIDE_DAYS", "3"))
GENERIC_BLOCK_MIN = max(5, int(os.getenv("GENERIC_BLOCK_MIN", "60")))
MATCHING = os.getenv("MATCHING", "balanced").lower()
MAP_FILE = Path(os.getenv("EPG_MAP_FILE", ".schedule/epg-map.json"))
META_FILE = Path(os.getenv("GUIDE_META_FILE", ".schedule/guide-meta.json"))
DOWNLOAD_TIMEOUT = 120
# Bump when the guide format changes, so the next run rebuilds it.
GUIDE_FORMAT = 11  # bump to force one rebuild after a format change (5: LIVE/REPLAY title tags)
FUZZY_CUTOFF = {"strict": 1.01, "balanced": 0.97, "aggressive": 0.97}.get(MATCHING, 0.97)
USE_CALLSIGN = MATCHING != "strict"

log = run.log

# ------------------------------------------------------------ name cleanup

NOISE_WORDS = {
    "hd", "fhd", "uhd", "sd", "4k", "8k", "hevc", "h265", "feed", "the", "official",
    "geo", "blocked",
}
SUFFIX_RE = re.compile(r"\.(us\d*|us_[a-z]+\d*|[a-z]{2}\d*)$", re.I)       # .us2, .us_locals1
TAGS_RE = re.compile(r"\[[^\]]*\]|\([^)]*\d{3,4}p[^)]*\)|\(\s*\d{3,4}p\s*\)", re.I)
CALLSIGN_RE = re.compile(r"\b([KW][A-Z]{2,3})(?:-?(?:DT|TV|CD|LD|LP|CA|D))?\d?\b")
SUBCHANNEL_RE = re.compile(r"\b\d{1,2}\.[2-9]\b|\bDT[2-9]\b|-TV[2-9]\b|\b[KW][A-Z]{2,3}\d\b")
WEST_RE = re.compile(r"\b(pacific|west)\b", re.I)


def clean_name(text: str) -> str:
    t = SUFFIX_RE.sub("", text.strip())
    t = TAGS_RE.sub(" ", t)
    t = taxonomy.plain_name(t)
    t = re.sub(r"\b(?:pacific|western)\b", "west", t, flags=re.I)
    t = re.sub(r"\beastern\b", "east", t, flags=re.I)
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
    out = set()
    for text in texts:
        if not text:
            continue
        text=text.replace("ⓧ","").strip()
        prefix=re.match(r"^[A-Z]{2}\s*\|\s*[^|]+\|\s*(.+)$",text)
        if prefix:text=prefix[1].strip()
        compact=re.fullmatch(r"(?:ABC|CBS|NBC|FOX|PBS|CW|MY|MNT|IND|ION|TELEMUNDO|UNIVISION|UNIMAS)([KW][A-Z]{3})(?:-?(?:TV|DT|LD|CD)\d*)?\.us(?:_locals\d+)?",text,re.I)
        if compact and compact[1].upper() != "WEST":
            out.add(compact[1].upper())
        station=re.match(r"^(?:ABC|CBS|NBC|FOX|PBS|CW|MY|MNT|IND|ION|TELEMUNDO|UNIVISION|UNIMAS)\s+([KW][A-Z]{3})(?:-?(?:TV|DT|LD|CD)\d*)?(?:\s+HD[12])?$",text,re.I)
        # A time-zone feed is not an affiliate (including mixed-case labels).
        if station and station[1].upper() != "WEST":
            out.add(station[1].upper())
        for m in re.finditer(r"@([KW][A-Z]{3})(?:TV|DT|LD|CD)\b",text,re.I):
            out.add(m.group(1).upper())
        # IPTV-org network feeds often use ABC.us@KAAL (without TV/DT).
        for m in re.finditer(r"^(?:ABC|CBS|NBC|FOX|PBS|MNT|THECW|CW|UNIVISION|UNIMAS|TELEMUNDO|MEGATV)\.[a-z]{2}@([KW][A-Z]{2,3})(?:TV|DT|LD|CD)?\b",text,re.I):
            if m.group(1).upper()!="WEST":
                out.add(m.group(1).upper())
        m=re.search(r"^(?:ABC|CBS|NBC|FOX|PBS|MNT|THE CW|CW|UNIVISION|UNIMAS|TELEMUNDO|MEGA TV)\s+(?:\(United States\)\s+)?([KW][A-Z]{2,3})(?:-?(?:TV|DT|CD|LD|LP|CA)\d*)?(?:\s+\([^)]*\))*\s*$",text,re.I)
        if m and m.group(1).isupper() and m.group(1) not in run.categories.NOT_CALL_SIGNS:
            out.add(m.group(1))
        # Only explicit station syntax; never uppercase arbitrary words (e.g. WHO).
        for m in re.finditer(r"(?<![A-Za-z0-9])([KW][A-Z]{2,3})(?:-?(?:TV|DT|CD|LD|LP|CA)\d*\b|(?=\s+\d{1,2}(?:\.\d)?\b)|(?=\.(?:us|ca)))",text):
            if m.group(1) not in run.categories.NOT_CALL_SIGNS or re.search(r"-(?:TV|DT|CD|LD|LP|CA)\d*\b",m.group(0)):
                out.add(m.group(1))
        for m in re.finditer(r"\(([KW][A-Z]{3})\)",text):
            if m.group(1) != "WEST":
                out.add(m.group(1))
    return out

def station_service(*texts):
    services=set()
    for text in texts:
        for m in re.finditer(r"\b[KW][A-Z]{2,3}-?(TV|DT|LD|CD|LP|CA)(?:[2-9])?(?=\W|$)",text):
            services.add("main" if m[1] in ("TV","DT") else m[1])
    return services

def network_signature(*texts):
    out=set()
    for text in texts:
        text=re.sub(r"^[A-Z]{2}\s*\|\s*[^|]+\|\s*","",text).replace("ⓧ","").strip()
        m=re.search(r"^(ABC|CBS|NBC|FOX|PBS|MNT|MY|THE\s?CW|CW|UNIVISION|UNIMAS|TELEMUNDO|MEGA\s?TV)(?=\.|\s|$|[KW][A-Z]{3}\.us)",text,re.I)
        if m:
            n=m[1].upper().replace(" ","")
            out.add("CW" if n=="THECW" else "MNT" if n=="MY" else n)
    return out

def feed_signature(*texts):
    low = " ".join(texts).casefold()
    feeds = set()
    if re.search(r"\b(?:west|pacific|western)\b",low): feeds.add("west")
    if re.search(r"\b(?:east|eastern)\b",low): feeds.add("east")
    if re.search(r"\b(?:central time|mountain time|ct feed|mt feed)\b",low): feeds.add("central/mountain")
    return feeds

def subchannel_signature(*texts):
    out=set()
    for t in texts:
        for m in re.finditer(r"\b\d{1,2}\.([2-9])\b|(?:-?(?:DT|TV))([2-9])\b",t,re.I):
            out.add(m.group(1) or m.group(2))
    return out

def country_signature(*texts):
    out=set()
    for t in texts:
        for m in re.finditer(r"\.([a-z]{2})(?:\d*|_locals\d*)($|@)",t,re.I):
            out.add(m.group(1).lower())
    return out

def language_signature(*texts):
    t=" ".join(texts).casefold()
    return {"es"} if re.search(r"\b(?:spanish|espa[nñ]ol|en espa[nñ]ol)\b",t) else ({"en"} if re.search(r"\benglish\b",t) else set())

def provider_namespace(text):
    t=text.casefold()
    if "epgshare01" in t:return "epgshare"
    if "epg.pw" in t:return "epgpw"
    if "acidjesuz/epgtalk" in t:return "epgtalk"
    for names,provider in [(("pluto","plu-"),"pluto"),(("samsung","sam-","stv-"),"samsung"),(("plex",),"plex"),(("roku","rok-"),"roku")]:
        if any(n in t for n in names):
            return provider
    return ""

class GuideChannel:
    __slots__ = ("id", "names", "icon", "west")

    def __init__(self, cid: str, names: list[str], icon: str):
        self.id = cid
        self.names = names
        self.icon = icon
        self.west = any(WEST_RE.search(n) for n in names + [cid])


def download(url: str, dest: Path, conditional=None) -> dict:
    if "://" not in url:
        src = input_safety.local_path(run.REPO_ROOT,url)
        with src.open("rb") as stream:
            dest.write_bytes(input_safety.read_limited(stream,input_safety.EPG_LIMIT))
        return {}
    last: Exception | None = None
    for attempt in range(1, 4):
        try:
            headers={"User-Agent":run.USER_AGENT,"Accept":"*/*"}
            for key,value in (conditional or {}).items():
                if key in ("If-None-Match","If-Modified-Since") and input_safety.safe_header(value):headers[key]=value
            req = urllib.request.Request(url, headers=headers)
            with input_safety.open_url(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(dest, "wb") as fh:
                deadline=time.monotonic()+DOWNLOAD_TIMEOUT*2
                count=0
                while True:
                    chunk=resp.read1(1<<20)
                    if not chunk:break
                    count+=len(chunk)
                    if count>input_safety.EPG_LIMIT or time.monotonic()>deadline:
                        raise ValueError("EPG download exceeded size/time budget")
                    fh.write(chunk)
                validators={k:resp.headers.get(k,"") for k in ("ETag","Last-Modified")}
            return {k:v for k,v in validators.items() if v and input_safety.safe_header(v)}
        except urllib.error.HTTPError as err:
            if err.code==304 and conditional:return {"not_modified":True}
            last=err
            log(f"guide: download attempt {attempt}/3 failed for {url}: HTTP {err.code}")
            time.sleep(5*attempt)
        except Exception as err:  # network blips: wait and try again
            last = err
            log(f"guide: download attempt {attempt}/3 failed for {url}: {err}")
            time.sleep(5 * attempt)
    raise RuntimeError(f"could not download {url}: {last}")


def open_xml(path: Path):
    with open(path, "rb") as fh:
        magic = fh.read(2)
    return input_safety.BoundedXML(gzip.open(path,"rb") if magic==b"\x1f\x8b" else open(path,"rb"))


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


@lru_cache(maxsize=65536)
def parse_time(value: str) -> dt.datetime | None:
    try:
        stamp, _, offset = value.strip().partition(" ")
        base = dt.datetime.strptime(stamp[:14], "%Y%m%d%H%M%S")
        if offset:
            if not re.fullmatch(r"[+-]\d{4}",offset) or int(offset[1:3])>14 or int(offset[3:5])>59:
                return None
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
    def __init__(self,chans: dict[str,GuideChannel],namespace=""):
        self.by_id=chans
        self.namespace=namespace
        self.by_lower_id={}
        self.by_tail={}
        self.by_call={}
        self.by_name={}
        for cid,ch in chans.items():
            self.by_lower_id.setdefault(cid.lower(),[]).append(cid)
            if "-" in cid:
                self.by_tail.setdefault(cid.rsplit("-",1)[-1].lower(),[]).append(cid)
            for cs in callsigns(cid,*ch.names):
                self.by_call.setdefault(cs,[]).append(cid)
            for n in [cid]+ch.names:
                for key in name_keys(n):
                    self.by_name.setdefault(key,[]).append(cid)
        self.names=list(self.by_name)

    def compatible(self,cid,tvg_id,name,exact=False):
        ch=self.by_id[cid]
        identity=taxonomy.ALIASES.get(taxonomy.norm(taxonomy.plain_name(name)))
        a=[tvg_id,name]
        b=[cid]+ch.names
        source_calls,target_calls=callsigns(*a),callsigns(*b)
        source_sub,target_sub=subchannel_signature(*a),subchannel_signature(*b)
        # KSAS MyNetworkTV is 24.2, not its FOX main service. An upstream
        # main-station ID on that listing is not evidence of the subchannel.
        if source_calls=={"KSAS"} and "MNT" in network_signature(name) and not source_sub:
            return False
        if source_calls=={"KSCW"} and network_signature(name)=={"CW"}:
            # Some provider compact IDs incorrectly prefix KSCW with FOX.
            a=[re.sub(r"^FOX(?=KSCW\.us$)","CW",tvg_id,flags=re.I),name]
        # A national/FAST brand cannot inherit a local affiliate's guide. An
        # explicit matching digital subchannel is allowed, not the main station.
        if identity and identity[0] not in ("Local Stations","Local News") and target_calls:
            if not (source_calls==target_calls and ((source_sub and source_sub==target_sub) or (exact and identity[0]=="General TV Networks" and taxonomy.norm(identity[1]) in {"abc","cbs","fox","nbc","cw","pbs"} and not source_sub and not target_sub))):
                return False
        if source_calls and source_calls==target_calls:
            sa,sb=station_service(*a),station_service(*b)
            if sa and sb and sa!=sb and not exact:
                return False
            na,nb=network_signature(*a),network_signature(*b)
            if na and nb and na!=nb:
                return False
            # MNT and CW are frequently carried on another station's subchannel.
            # A bare main call sign is insufficient when that affiliation is unknown.
            if na & {"MNT","CW"} and not nb and not source_sub and not exact:
                return False
        for sig in (callsigns,subchannel_signature,country_signature,language_signature,feed_signature):
            if sig==feed_signature and source_calls and source_calls==target_calls:
                continue  # "West Texas" is a market, not a time-shifted network feed.
            x,y=sig(*a),sig(*b)
            if x and y and x!=y:
                return False
            if sig in (callsigns,subchannel_signature) and x!=y and (x or y):
                return False
            if sig==feed_signature and x!=y and (x or y) and not exact:
                return False
        return True

    def pick(self,cids,tvg_id,name,exact=False):
        compatible=sorted({cid for cid in cids if self.compatible(cid,tvg_id,name,exact)})
        return compatible[0] if len(compatible)==1 else None

    def match(self,tvg_id,name,url="",allow_fuzzy=True):
        override=taxonomy.CONFIG.get("epg_overrides",{}).get(run.stable_id(url)) if url else None
        if override and override.get("namespace")==self.namespace and override.get("guide_id") in self.by_id:
            cid=override["guide_id"]
            if self.compatible(cid,tvg_id,name,True):
                return cid,"override"
        if tvg_id:
            mapped=taxonomy.CONFIG.get("epg_source_ids",{}).get(tvg_id.casefold(),{}).get(self.namespace,[])
            for target in mapped:
                cid=self.pick(self.by_lower_id.get(target.casefold(),[]),tvg_id,name,True)
                if cid:return cid,"override"
            cid=self.pick(self.by_lower_id.get(tvg_id.lower(),[]),tvg_id,name,True)
            if cid:
                return cid,"id"
        namespace=provider_namespace(url)
        if namespace and self.namespace==namespace:
            for sid in stream_ids(url):
                cid=self.pick(self.by_lower_id.get(sid,[])+self.by_tail.get(sid,[]),tvg_id,name,True)
                if cid:
                    return cid,"stream id"
        if USE_CALLSIGN:
            hits=[cid for cs in callsigns(tvg_id,name) for cid in self.by_call.get(cs,[])]
            cid=self.pick(hits,tvg_id,name)
            if cid:
                return cid,"call sign"
        keys=name_keys(name)
        for primary, variants in taxonomy.CONFIG.get("epg_name_aliases",{}).items():
            family={clean_name(n) for n in [primary]+variants}
            if keys & family:
                keys.update(family)
        exact_hits=[cid for k in keys for cid in self.by_name.get(k,[])]
        cid=self.pick(exact_hits,tvg_id,name)
        if cid:
            return cid,"name"
        if exact_hits:
            return None  # ambiguous exact identity must not fall through to fuzzy
        key=clean_name(name)
        if allow_fuzzy and FUZZY_CUTOFF<=1 and len(key)>=10 and len(key.split())>=2:
            close=difflib.get_close_matches(key,self.names,n=3,cutoff=max(.97,FUZZY_CUTOFF))
            close=[k for k in close if k.split()[0]==key.split()[0] and re.findall(r"\d+",k)==re.findall(r"\d+",key)]
            if len(close)==1:
                cid=self.pick(self.by_name[close[0]],tvg_id,name)
                if cid:
                    return cid,"fuzzy"
        return None

MATCH_CONFIDENCE = {"override":100,"stream id":99,"id":98,"call sign":96,"name":90,"fuzzy":80}

CATEGORY_RE = re.compile(rb"<category[^>]*>([^<]{1,60})</category>")
TITLE_RE = re.compile(rb"<title(?:\s[^>]*)?>([^<]*)</title>",re.S)
EVENTS_FILE = Path(os.getenv("GUIDE_EVENTS_FILE", ".schedule/events.json"))
SPORTY_RE = re.compile(r"sport|football|basketball|baseball|hockey|soccer|golf|tennis|racing|mma|boxing|"
                       r"wrestl|rugby|cricket|ufc|nfl|nba|mlb|nhl|\bvs\.?\b|\bv\.\s|\s@\s|\sat\s", re.I)


def tag_title(raw: bytes, channel: str, sched) -> bytes:
    """Normalize sports title clocks; keep XMLTV timestamps unchanged."""
    try:
        mt=TITLE_RE.search(raw)
        ms=re.search(rb'start="([^"]+)"',raw)
        if not mt or not ms: return raw
        original=escape_back(mt.group(1).decode("utf-8","replace"))
        start=parse_time(ms.group(1).decode())
        if not start: return raw
        cats=[escape_back(c.decode("utf-8","replace")) for c in CATEGORY_RE.findall(raw)][:4]
        sporty=bool(events.sport_from_text(" ".join([original,channel]+cats)) or any(events.SPORTY_CAT_RE.search(c) for c in cats) or events.is_event_feed(channel))
        title=events.central_label(original,start,True) if sporty else original
        if sched is not None and not title.upper().startswith(("LIVE:","REPLAY:")):
            kind=events.classify_listing(original,cats,b"<live" in raw,start,channel,sched,events.utcnow())
            if kind: title=("LIVE: " if kind=="live" else "REPLAY: ")+title
        if title==original: return raw
        return raw[:mt.start(1)]+escape(title).encode("utf-8")+raw[mt.end(1):]
    except (ValueError,TypeError,AttributeError,UnicodeError):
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


def programme_interval(raw):
    a=re.search(rb'start="([^"]+)"',raw)
    b=re.search(rb'stop="([^"]+)"',raw)
    return (parse_time(a.group(1).decode()) if a else None,parse_time(b.group(1).decode()) if b else None)

def ordered_programmes(rows):
    """Sort valid intervals; reject duplicates and overlaps, never shift real times."""
    valid=[]
    for raw in rows:
        start,stop=programme_interval(raw)
        if start and stop and stop>start:
            title=TITLE_RE.search(raw)
            if not title or not escape_back(title.group(1).decode("utf-8","replace")).strip():
                continue  # generic interval filler handles missing programme titles
            valid.append((start,stop,raw))
    valid.sort(key=lambda x:(x[0],x[1],x[2]))
    out=[]; last=None
    for start,stop,raw in valid:
        if last is not None and start<last:
            continue
        out.append(raw); last=stop
    return out

def generic_programmes(out_id: str, title: str, start: dt.datetime, end: dt.datetime,
                       align: bool = True) -> list[str]:
    if end<=start: return []
    block = dt.timedelta(minutes=GENERIC_BLOCK_MIN)
    epoch = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    # Align blocks to the clock (on the hour for 60-minute blocks). When
    # filling a gap, start exactly where the real listings stop, then align.
    t = epoch + ((start - epoch) // block) * block if align else start
    rows = []
    while t < end:
        stop = min(end,epoch + ((t - epoch) // block + 1) * block)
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
    for _, xinf, url, _ in sorted(prep["entries"],key=lambda r:(r[2].split("|",1)[0],r[0])):
        e = run.Entry(extinf=xinf, url=url)
        h.update(url.split("|", 1)[0].encode())
        h.update(f"{e.attr('tvg-id')}|{e.attr('tvg-url')}|{e.name}".encode())
    for order in sorted(prep.get("source_epg", {})):
        h.update(f"{order}:{prep['source_epg'][order]}".encode())
    for label, url in epg_lines:
        h.update(f"{label}|{url}".encode())
    h.update(f"{GENERIC_BLOCK_MIN}|{MATCHING}|{GUIDE_DAYS}|{GUIDE_FORMAT}".encode())
    h.update(json.dumps(taxonomy.CONFIG,sort_keys=True).encode())
    h.update(json.dumps(taxonomy.DB_CATEGORIES,sort_keys=True).encode())
    return h.hexdigest()[:16]


BOOMERANG_ID = "boomerang-classic-jpuffle5"
BOOMERANG_STREAM = "https://raw.githubusercontent.com/cjrudermedia-1/boomerang-classic-epg/main/live.m3u8"
BOOMERANG_GUIDE = "https://raw.githubusercontent.com/cjrudermedia-1/boomerang-classic-epg/main/epg.xml"

def boomerang_classic(key, tvg_id):
    return key == BOOMERANG_STREAM and tvg_id == BOOMERANG_ID

def priority_network(name,tvg_id=""):
    """Provider explicitly selected these station IDs; never guess an affiliate."""
    rule=taxonomy.CONFIG.get("priority_network_epg",{}).get(taxonomy.norm(taxonomy.plain_name(name)))
    return rule if rule and tvg_id.casefold()==rule["source_id"].casefold() else None


def current_real_until(rows, now):
    """Continuous current real coverage; future-only listings do not count."""
    end=now
    for raw in rows:
        st,en=programme_interval(raw)
        if not st or not en or en<=end:continue
        if st>end:break
        end=max(end,en)
    return end if end>now else None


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
    if age_h < 0 or age_h >= GUIDE_REFRESH_H or not MAP_FILE.exists() or not EVENTS_FILE.exists():
        return True
    saved=events.load_json(MAP_FILE)
    now=events.utcnow()
    for _,e in run.prep_entries(prep):
        if priority_network(e.name,e.attr("tvg-id")):
            coverage=events.parse_iso((saved.get(e.url.split("|",1)[0]) or {}).get("current_real_until",""))
            if not coverage or coverage<=now:
                log("guide: priority network real coverage expired or missing; retrying guide sources")
                return True
    log(f"guide: built {age_h:.1f}h ago, next rebuild after {GUIDE_REFRESH_H:g}h")
    return False


def build(prep: dict, epg_lines: list[tuple[str, str]], emit_keys=None, allow_empty_matches=False) -> dict:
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
        key = e.url.split("|", 1)[0]
        candidates = own + [u for _, u in epg_lines]
        if boomerang_classic(key, e.attr("tvg-id")):
            # Do not match the modern Boomerang schedule or reuse a pinned stale hash.
            # The canonical URL is revalidated by the dedicated cache policy.
            candidates = [BOOMERANG_GUIDE]
        chans.append({"order": order, "entry": e, "key": key,
                      "tvg": e.attr("tvg-id"), "name": e.name,
                      "candidates": candidates})
    all_urls: list[str] = []
    for c in chans:
        for u in c["candidates"]:
            if u not in all_urls:
                all_urls.append(u)
    log(f"guide: {len(chans)} channels, {len(all_urls)} guide sources")

    # Load every guide once, recording which channels each one can serve.
    found: dict[tuple[str, str], tuple[str, str]] = {}   # (key, url) -> (guide channel id, method)
    current_coverage: dict[tuple[str,str], dt.datetime | None] = {}
    programmes: dict[tuple[str, str], list[bytes]] = {}
    channel_meta: dict[tuple[str, str], GuideChannel] = {}
    source_stats = []

    with tempfile.TemporaryDirectory() as tmp:
        paths = {url: Path(tmp) / f"g{n}.xml" for n, url in enumerate(all_urls)}
        errors: dict[str, str] = {}
        cached = {}

        def fetch_one(url: str) -> None:
            try:
                cached[url] = guide_cache.obtain(url, paths[url], download)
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
                index = Index(read_channels(path), provider_namespace(url + " " + next((lbl for lbl,u in epg_lines if u==url),"")))
            except Exception as err:
                note = run.warn if url in {u for _, u in epg_lines} else log
                note(f"guide: could not read {url} (not a valid XMLTV file?): {str(err)[:200]}")
                guide_cache.reject(url,cached.get(url))
                source_stats.append((url, "unreadable", 0, 0, ""))
                continue
            tentative: dict[str, tuple[str, str]] = {}
            for c in todo:
                # Fuzzy confidence (80) is below the production acceptance floor (85).
                m = index.match(c["tvg"], c["name"], c["key"], allow_fuzzy=False)
                if m and (not boomerang_classic(c["key"], c["tvg"]) or m[0] == BOOMERANG_ID):
                    tentative[c["key"]] = m
            wanted = {cid for cid, _ in tentative.values()}
            span: list = []
            try:
                progs = read_programmes(path, wanted, win_start, win_end, span)
            except Exception as err:
                log(f"guide: could not read listings in {url}: {err}")
                guide_cache.reject(url,cached.get(url))
                source_stats.append((url,"unreadable listings",0,0,""))
                continue
            guide_cache.remember(url,path,cached.get(url))
            first_t = parse_time(span[0][0]) if span else None
            last_t = parse_time(span[0][1]) if span else None
            listings = (f"{first_t:%b %d} to {last_t:%b %d}" if first_t and last_t else "none")
            used = 0
            normalized = {}
            for key, (cid, method) in tentative.items():
                if cid not in normalized:
                    rows = ordered_programmes([r for r in progs.get(cid, []) if b"No listings available for this channel" not in r])
                    limit = win_end if url == BOOMERANG_GUIDE and cid == BOOMERANG_ID else soon
                    usable = any(stop>now and start<limit for start,stop in map(programme_interval,rows))
                    normalized[cid] = (rows, current_real_until(rows,now)) if usable else ([],None)
                rows, coverage = normalized[cid]
                if not rows:
                    continue
                found[(key, url)] = (cid, method)
                current_coverage[(key,url)]=coverage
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
        priority=priority_network(c["name"],c["tvg"])
        if priority:
            # Same-station evidence is mandatory, including mapped numeric IDs.
            hits=[h for h in hits if callsigns(h[1][0],*channel_meta[(h[0],h[1][0])].names)=={priority["call_sign"]}]
        def rank(hit):
            url,(_,method)=hit
            return (bool(current_coverage.get((c["key"],url))) if priority else False,MATCH_CONFIDENCE[method])
        hits.sort(key=rank,reverse=True)
        if hits:
            url, (cid, method) = hits[0]
            # Equal-strength candidates with contradictory identities abstain.
            meta = channel_meta[(url,cid)]
            sig = (callsigns(cid,*meta.names),subchannel_signature(cid,*meta.names),feed_signature(cid,*meta.names),country_signature(cid,*meta.names))
            conflict = False
            for other_url,(other_id,other_method) in hits[1:]:
                if rank((other_url,(other_id,other_method))) != rank((url,(cid,method))):
                    break
                other = channel_meta[(other_url,other_id)]
                alt = (callsigns(other_id,*other.names),subchannel_signature(other_id,*other.names),feed_signature(other_id,*other.names),country_signature(other_id,*other.names))
                if any(x and y and x!=y for x,y in zip(sig,alt)):
                    conflict = True
                    break
            if not conflict and MATCH_CONFIDENCE[method]>=85:
                result[c["key"]] = (url,cid,method)

    # Do not replace a functioning guide with all placeholders during an outage.
    if all_urls and chans and not result and not allow_empty_matches:
        raise RuntimeError("No usable upstream EPG matches; keeping last published guide")
    previous_map=events.load_json(MAP_FILE)
    known={c["key"] for c in chans if (previous_map.get(c["key"]) or {}).get("verified")}
    if len(known)>=50 and len(known & result.keys())/len(known)<GUIDE_MIN_RETAIN_RATIO:
        raise RuntimeError("Severe loss of previously verified EPG coverage; keeping last published guide")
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
    derived = {}
    emitted = 0
    with tempfile.TemporaryFile(mode="w+t",encoding="utf-8") as body, gzip.open(tmp_out, "wt", encoding="utf-8", compresslevel=6) as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="ledger">\n')
        def write_rows(rows):
            for row in rows:
                body.write(row+"\n")
        for c in chans:
            oid = run.stable_id(c["key"])
            decision=prep.get("decisions",{}).get(oid,{})
            display = run.normalized_channel_name(c["entry"],decision=decision,reference=now)
            display=taxonomy.local_display_name(display,decision)
            emit = emit_keys is None or c["key"] in emit_keys
            emitted += int(emit)
            hit = result.get(c["key"])
            if hit:
                url, cid, method = hit
                meta = channel_meta[(url, cid)]
                names = [display] + [n for n in meta.names if n != c["name"] and n!=display][:2]
                if display!=c["name"]:
                    names=[display]+[events.central_label(n,now) for n in names[1:]]
                rows = programmes[(url, cid)]
                if emit:
                    out.write(f"<channel id={quoteattr(oid)}>")
                    for dn in names:
                        out.write(f"<display-name>{escape(dn)}</display-name>")
                    if meta.icon:
                        out.write(f"<icon src={quoteattr(meta.icon)}/>")
                    out.write("</channel>\n")
                    last_stop = win_start
                    for raw in rows:
                        start,stop=programme_interval(raw)
                        if start>last_stop:
                            write_rows(generic_programmes(oid,display,last_stop,min(start,win_end),align=False))
                        write_rows((_retarget(tag_title(raw, c["name"], sched), oid),))
                        last_stop=max(last_stop,stop)
                    if last_stop < win_end:
                        write_rows(generic_programmes(oid, display, last_stop, win_end, align=False))
                if (url,cid) not in derived:
                    genre_count: dict[str, int] = {}
                    for raw in rows:
                        if b"No listings available for this channel" in raw:
                            continue
                        a = re.search(rb'start="([^"]+)"', raw)
                        b = re.search(rb'stop="([^"]+)"', raw)
                        st = parse_time(a.group(1).decode()) if a else None
                        en = parse_time(b.group(1).decode()) if b else None
                        minutes = max(1,min(720,int((en-st).total_seconds()/60))) if st and en else 1
                        for genre in set(CATEGORY_RE.findall(raw)):
                            genre = escape_back(genre.decode("utf-8","replace")).strip()
                            if genre:
                                genre_count[genre] = genre_count.get(genre,0)+minutes
                    top = sorted(genre_count,key=lambda g:-genre_count[g])[:3]
                    ev = live_listings(rows)
                    derived[(url,cid)] = (genre_count,top,ev)
                genre_count,top,ev = derived[(url,cid)]
                if MATCH_CONFIDENCE[method]<90:
                    ev=[]
                if ev:
                    events_out[c["key"]] = ev
                origin = "own playlist guide" if url not in epg_urls else \
                    next(lbl for lbl, u in epg_lines if u == url)
                label = f"{origin} ({method})"
                epg_map[c["key"]] = {"logo":meta.icon,"guide_id":cid,"method":method,"source":origin,
                                     "confidence":MATCH_CONFIDENCE[method],"verified":MATCH_CONFIDENCE[method]>=90,
                                     "genre_minutes":genre_count,"genres":top,
                                     "source_tvg_id":c["tvg"],"guide_names":meta.names[:5],
                                     "guide_call_signs":sorted(callsigns(cid,*meta.names)),
                                     "current_real_until":(current_coverage[(c["key"],url)].isoformat() if current_coverage.get((c["key"],url)) else "")}
            else:
                if emit:
                    out.write(f"<channel id={quoteattr(oid)}><display-name>{escape(display)}</display-name></channel>\n")
                    write_rows(generic_programmes(oid, display, win_start, win_end))
                epg_map[c["key"]] = {"method":"generic","confidence":0,"verified":False,"source_tvg_id":c["tvg"],"current_real_until":""}
                label = "generic guide"
                generic_names.append(f"[{sources[c['order']][0]}] {c['name']}")
            methods[label] = methods.get(label, 0) + 1
        body.seek(0)
        shutil.copyfileobj(body,out)
        out.write("</tv>\n")
    tmp_out.replace(GUIDE_OUTPUT)
    log(f"guide: emitted {emitted}/{len(chans)} candidate channel identities")

    MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    MAP_FILE.write_text(json.dumps(epg_map, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    EVENTS_FILE.write_text(json.dumps({"format":2,"built":now.isoformat(),"channels":events_out}, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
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
