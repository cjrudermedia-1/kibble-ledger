"""Persistent US/English lineup policy and health-ranked publication cap.

Source catalogs and alternate candidates remain intact. Only published entries
are compacted; IDs of retained URLs never change. Geography uses explicit
provider metadata and conservative exact title rules, not IP location.
"""
from __future__ import annotations
import json
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit
import taxonomy

CONFIG=json.loads((Path(__file__).resolve().parent.parent/"config/lineup-policy.json").read_text())
CAP=int(CONFIG["max_streams"])
DEFAULT_CAP=int(CONFIG.get("default_streams",1))
EN_PREFIX=re.compile(r"^\s*(?:\[EN\]|\(EN\)|EN(?=\s|[:|_-]))[\s:|_-]*",re.I)
LOOP_PREFIX=re.compile(r"^\s*(?:24\s*[/x×]\s*7|24-7)\s*[:|_-]?\s*",re.I)
LOOP_SUFFIX=re.compile(r"\s*\(\s*24\s*[/x×]\s*7\s*\)\s*$",re.I)
QUALITY=re.compile(r"(?<!\w)(?:\d{3,4}p|[248]k|uhd\d*|fhd\d*|shd\d*|lhd\d*|hd\d*|sd\d*|hevc|h\.?26[45])(?=\b|[^A-Za-z0-9])",re.I)
FLAGS=re.compile(r"\[\s*(?:geo.blocked|not\s+24/7|offline|online)\s*\]|\(\s*(?:alt(?:ernate)?|backup|bkup|stream\s+\d+|source\s+\d+|epg)\s*\)",re.I)
COUNTRIES=set("uk gb ca au nz ie mx ar br cl co pe ve uy py bo ec cr do cu gt hn ni pa sv es fr de it pt nl be ch at pl ru ua ro hu cz sk si hr rs ba bg gr tr se no dk fi is in pk bd lk np af ir iq sa ae qa om kw bh jo lb sy ps il eg ma dz tn ly sd et ng gh ke za zw cn hk tw jp kr kp vn th my sg id ph kh la mm mn kz uz ge am az by lt lv ee cy mt lu mc ad md al mk za latam eu".split())
LANG_GROUP=re.compile(r"^\s*(?:es|spa|esp|fr|fre|fra|de|ger|du|nl|por|pt|hin|hi|ar|ara|it|ru|tr|pl|zh|cn|ko|ja|jp|ur|pa|bn|ta|te|vi|th)\s*[-:|]",re.I)
LANG_WORDS=re.compile(r"\b(?:en espa[nñ]ol|espa[nñ]ol|spanish|hindi|arabic|portuguese|french|german|italian|russian|korean|japanese|mandarin|cantonese|urdu|punjabi|bengali|tamil|telugu|vietnamese|turkish|polish)\b",re.I)
REGION=re.compile(r"\b(?:latin america|latam|united kingdom|great britain|uk|canada|australia|new zealand|ireland|argentina|brazil|mexico|chile|colombia|peru|venezuela|spain|españa|france|germany|italy|india|pakistan|china|japan|south korea|middle east|africa|europe)\b",re.I)
FOREIGN_PREFIX=re.compile(r"^\s*(?:UK|GB|AU|NZ|MX|BR|FR|ES|IT|PT|NL|RU|UA|PK|CN|JP|KR)\s*[:|_-]",re.I)
FOREIGN_BRANDS=re.compile(r"^(?:al jazeera|arirang|cgtn|cctv|nhk world|france 24|euronews|dw(?: news)?|deutsche welle|wion|sky news|sky showcase|sky atlantic|sky cinema|sky history|itv\d*|channel 4 uk|4seven|5star|quest red uk|rte|tv5monde|telesur|rt news|univision|telemundo|unimas|estrella\s*tv|azteca|tve|galavision|canal\+|sony kal hindi|zee tv|colors tv)\b",re.I)
BBC_NONEN=re.compile(r"\b(?:alba|arabic|persian|urdu|hindi|bengali|gaelic|welsh|somali|pashto|russian|turkish|swahili)\b",re.I)
SPORT_GROUP=re.compile(r"\b(?:sports?|deportes|desporto|sportifs?|fu[sß]ball|football|soccer|cricket|rugby|basketball|baseball|hockey|wrestling|motorsports?)\b",re.I)
SPORT_BRAND=re.compile(r"^(?:espn\d*|fs[12]|fox sports|sky sports|tnt sports|bt sport|tsn\d*|sportsnet|bein sports|dazn|tudn|tyc sports|nfl network|nba tv|nhl network|mlb network|golf channel|tennis channel|premier sports|eurosport|supersport|wwe network)\b",re.I)
NETWORKS={
 "syfy":"syfy","sci fi channel":"syfy","scifi":"syfy",
 "comedy central":"comedy central","comedycentral":"comedy central",
 "cartoon network":"cartoon network","adult swim":"adult swim",
 "nickelodeon":"nickelodeon","nick":"nickelodeon","nick jr":"nick jr",
 "disney channel":"disney channel","disney xd":"disney xd","disney junior":"disney junior",
 "tbs":"tbs","tnt":"tnt","trutv":"trutv","usa network":"usa network","usa":"usa network",
 "fx":"fx","fxx":"fxx","fxm":"fxm","fx movie channel":"fxm","amc":"amc",
 "hbo":"hbo","hbo 2":"hbo 2","hbo2":"hbo 2","hbo family":"hbo family",
 "hbo signature":"hbo signature","hbo comedy":"hbo comedy","hbo zone":"hbo zone",
 "showtime":"showtime","starz":"starz","cinemax":"cinemax",
 "hallmark channel":"hallmark channel","hallmark":"hallmark channel",
 "history":"history","history channel":"history","a e":"a e","a and e":"a e","ae":"a e",
 "food network":"food network","hgtv":"hgtv","tlc":"tlc","bravo":"bravo",
 "lifetime":"lifetime","e":"e","e entertainment":"e",
 "discovery channel":"discovery channel","discovery":"discovery channel",
 "national geographic":"national geographic","nat geo":"national geographic","natgeo":"national geographic",
 "nat geo wild":"nat geo wild","natgeo wild":"nat geo wild",
 "investigation discovery":"investigation discovery","id":"investigation discovery",
 "travel channel":"travel channel","the travel channel":"travel channel",
 "fox sports 1":"fs1","fs1":"fs1","fox sports 2":"fs2","fs2":"fs2",
 "espn":"espn","espn 2":"espn2","espn2":"espn2",
 "cnn":"cnn","msnbc":"ms now","ms now":"ms now","msnow":"ms now","cnbc":"cnbc",
 "fox news":"fox news","fox news channel":"fox news",
 "tcm":"tcm","turner classic movies":"tcm",
 "hallmark mystery":"hallmark mystery","hallmark movies and mysteries":"hallmark mystery","hallmark movies mysteries":"hallmark mystery",
 "hallmark family":"hallmark family","lifetime movie network":"lifetime movies","lmn":"lifetime movies","lifetime movies":"lifetime movies",
 "nfl red zone":"nfl redzone","nfl redzone":"nfl redzone",
 "nfl network":"nfl network","nba tv":"nba tv","mlb network":"mlb network","nhl network":"nhl network",
 "espn u":"espnu","espnu":"espnu","espn news":"espnews","espnews":"espnews",
 "metv":"metv","me tv":"metv","grit":"grit","insp":"insp","ion television":"ion","ion":"ion","bounce tv":"bounce","bounce":"bounce",
 "tv land":"tv land","tvland":"tv land","freeform":"freeform",
 "a and e network":"a e","national geographic channel":"national geographic",
 "paramount network":"paramount network","mtv":"mtv","vh1":"vh1","bet":"bet",
 "cw":"cw","the cw":"cw","fox":"fox","abc":"abc","cbs":"cbs","nbc":"nbc","pbs":"pbs"
}
# The usual unsuffixed national feed maps to East for explicitly time-shifted
# US cable networks, never for an ambiguous local affiliate or a separate FAST brand.
EAST_DEFAULT={"syfy","comedy central","cartoon network","adult swim","nickelodeon","nick jr","disney channel","disney xd","disney junior","tbs","tnt","trutv","usa network","fx","fxx","fxm","amc","hbo","hbo 2","hbo family","hbo signature","hbo comedy","hbo zone","showtime","starz","cinemax","hallmark channel","history","a e","food network","hgtv","tlc","bravo","lifetime","e","discovery channel","national geographic","nat geo wild","investigation discovery","travel channel","paramount network","mtv","vh1","bet"}
# Known East/West feeds share an unsuffixed East identity.
EAST_DEFAULT.update({"tcm","hallmark mystery","hallmark family","lifetime movies","metv","tv land","freeform"})
# Every configured movie multiplex is a separate brand, with distinct East/West feeds.
for n in CONFIG["us_movie_networks"]:
    NETWORKS.setdefault(n,n)
NETWORKS.update({"paramount plus with showtime":"showtime","paramount with showtime":"showtime",
    "showtime2":"showtime 2","sho2":"showtime 2","showtime family":"showtime family zone",
    "showtime familyzone":"showtime family zone","showtime family zone":"showtime family zone",
    "showtime shoxbet":"showtime shoxbet","shoxbet":"showtime shoxbet",
    "showtime extreme":"showtime extreme","showtime next":"showtime next",
    "showtime showcase":"showtime showcase","showtime women":"showtime women"})
EAST_DEFAULT.update(NETWORKS.get(n,n) for n in CONFIG["us_movie_networks"])
EAST_DEFAULT.add("showtime shoxbet")
def keytext(name):
    # Preserve digits, years, regional editions, +1, seasons and subchannels.
    name=unicodedata.normalize("NFKD",name.casefold()).replace("&"," and ").replace("+"," plus ")
    name="".join(c for c in name if not unicodedata.combining(c))
    name=re.sub(r"['’‘]","",name)
    return " ".join(re.sub(r"[^\w]+"," ",name).split())

def display_name(name):
    n=EN_PREFIX.sub("",name)
    if LOOP_SUFFIX.search(n):
        n="24/7: "+LOOP_SUFFIX.sub("",n).strip()
    if LOOP_PREFIX.match(n):
        return "24/7: "+LOOP_PREFIX.sub("",n).strip()
    return n.strip() or name

def loop(name,group=""):
    n=EN_PREFIX.sub("",name)
    return bool(LOOP_PREFIX.match(n) or LOOP_SUFFIX.search(n) or re.search(r"^(?:(?:en\s*-\s*)?24/7|english\s+24x7)(?:\s|$)",group,re.I))

def published_name(name,source="",force_loop=False):
    n=display_name(name)
    if not force_loop and not LOOP_PREFIX.match(n):return n
    n=LOOP_PREFIX.sub("",n).strip()
    # Provider/source suffixes may be retained; the 24/7 marker is always last.
    n=LOOP_SUFFIX.sub("",n).strip()
    return n+" (24/7)"

def published_group(name,group,decision):
    source_group=decision.get("source_group","")
    genre=decision.get("category",group)
    if loop(name,source_group) or loop(name,group):
        # Keep music/ambient loops separate; all TV/film loops have dedicated groups.
        if genre in ("Music","Ambient & Relaxation"):return genre if group!="Not Working" else group
        if group=="Not Working":return group
        return "24/7 - Movies" if genre in ("Movie Channels","Movies","24/7 - Movies") or re.search(r"\bmovies?\b",loop_key(name)+" "+source_group,re.I) else "24/7 - Series"
    if re.match(r"^\s*EN\s*-",group,re.I):
        return genre if genre and not re.match(r"^\s*EN\s*-",genre,re.I) else "Other"
    return group

def clean(name,source=""):
    n=display_name(name).replace("ⓧ","").replace("Ⓧ","")
    suffixes=set(taxonomy.CONFIG.get("provider_suffixes",[]))|{"LiveDemon",source}
    for s in sorted(suffixes,key=len,reverse=True):
        if s:n=re.sub(r"\(\s*"+re.escape(s)+r"\s*\)\s*$","",n,flags=re.I)
    n=FLAGS.sub(" ",n)
    n=QUALITY.sub(" ",n)
    n=re.sub(r"\(\s*\)"," ",n)
    n=re.sub(r"^\s*(?:US|USA|United States)\s*[:|_-]\s*","",n,flags=re.I)
    n=re.sub(r"\s*\(\s*(?:US|USA|United States)\s*\)\s*$"," ",n,flags=re.I)
    n=re.sub(r"\s+(?:USA|United States)\s*$"," ",n,flags=re.I)
    if not LOOP_PREFIX.match(n):
        n=re.sub(r"\s+(?:US|EPG)\s*$"," ",n,flags=re.I)
        n=re.sub(r"^(NFL\s+Red\s*Zone)\s*\(PXM\)\s*$",r"\1",n,flags=re.I)
    return " ".join(n.split())

def loop_key(name,source=""):
    n=keytext(LOOP_PREFIX.sub("",clean(name,source)))
    aliases={"brady bunch":"the brady bunch","the office 1 us":"the office us",
        "911":"9 1 1","911 lone star":"9 1 1 lone star",
        "chicago p d":"chicago pd","hogans heroes":"hogans heroes",
        "the regular show":"regular show","spongebob square pants":"spongebob squarepants",
        "the a team":"the a team","the fresh prince of belair":"fresh prince of bel air",
        "dr who":"doctor who","ink masters":"ink master","star trek 1966":"star trek the original series",
        "v 2009":"v 2009","the ren and stimpy show":"the ren and stimpy show"}
    n=aliases.get(n,n)
    films={"a nightmare on elm street","austin powers","back to the future","beverly hills cop",
           "despicable me","die hard","ghostbusters","harry potter","home alone","ice age",
           "indiana jones","john wick","jurassic park","mad max","night at the museum",
           "planet of the apes","rocky","shrek","toy story","the matrix","the lord of the rings"}
    if n.endswith(" movies") and n[:-7] in films:n=n[:-7]
    if n=="avenger movies":n="avengers movies"
    return n
LOOP_GENRES={}
for category,titles in CONFIG["loop_genres"].items():
    for title in titles:
        LOOP_GENRES[loop_key(title)]=category
EXCLUDED_LOOPS={loop_key(x) for x in CONFIG["excluded_loops"]}
EXCEPTIONS={loop_key(x) for x in CONFIG["english_exceptions"]}

def country(tvg):
    # IPTV XMLTV IDs commonly end in ISO region (.uk, .us2, .us_locals1).
    suffix=re.search(r"\.([a-z]{2,5})(?:\d+|_[a-z0-9]+)?(?:@.*)?$",tvg.casefold())
    return suffix[1] if suffix and (suffix[1] in COUNTRIES or suffix[1]=="us") else ""

def sports(name,group,decision):
    if loop(name,group):
        # A sitcom whose name contains Football is not a sports exception.
        return LOOP_GENRES.get(loop_key(name),"").startswith("Sports - ")
    return bool(str(decision.get("category","")).startswith(("Sports","Live:")) or
        SPORT_GROUP.search(group) or SPORT_BRAND.search(clean(name)) or taxonomy.is_event_name(name))

def english_exception(name,source_group):
    n=clean(name)
    if BBC_NONEN.search(n):return False
    if re.search(r"^(?:UK\s*[:|]\s*)?(?:BBC(?:\b|[1-4])|CBBC\b|CBeebies\b)",n,re.I):
        return True
    k=loop_key(n)
    return k in EXCEPTIONS or any(k==x+" uk" for x in EXCEPTIONS)

def classify(name,group,decision,tvg=""):
    d=dict(decision)
    if loop(name,group):
        k=loop_key(name)
        cat=LOOP_GENRES.get(k)
        if not cat:
            cat="24/7 - Movies" if re.search(r"\bmovies?\b",group+" "+k,re.I) else "24/7 - Series"
        d.update(category=cat,canonical_name=display_name(name),confidence=98 if k in LOOP_GENRES else 80,
                 review=k not in LOOP_GENRES,reason="curated 24/7 title" if k in LOOP_GENRES else "explicit continuous programme feed; genre unverified")
        # Avoid using incidental words in show titles as live-event evidence.
        if not cat.startswith("Sports"):d.update(sport="",competition="")
    elif sports(name,group,d) and d.get("category") in ("Spanish","International","Other"):
        sport=taxonomy.sport_identity(name)
        d.update(category=taxonomy.sport_category(sport) if sport else "Sports - General Networks",
                 reason="explicit sports provider evidence",confidence=90,review=False)
    if re.match(r"^\s*EN(?:\s*[-:|]|\s|$)",str(d.get("category","")),re.I):
        d.update(category="Other",review=True,reason="unmapped provider category")
    return d

def exclusion_reason(name,group,tvg,decision):
    if sports(name,group,decision):return ""
    n=clean(name); k=loop_key(n)
    if english_exception(name,group) and not (LANG_GROUP.search(group) or LANG_WORDS.search(n) or BBC_NONEN.search(n)):
        return ""
    lang=decision.get("language","")
    if (lang and lang!="en") or decision.get("category")=="Spanish" or LANG_GROUP.search(group) or LANG_WORDS.search(group) or LANG_WORDS.search(n):
        return "non-English evidence"
    if loop(name,group) and k in EXCLUDED_LOOPS:return "curated international series"
    if country(tvg) in COUNTRIES:return "non-US guide identity"
    if REGION.search(group) or FOREIGN_PREFIX.search(n):
        return "international provider category"
    # A foreign market on a linear channel is different from a city in a show's title.
    if (not loop(name,group) and (REGION.search(n) or FOREIGN_BRANDS.search(n))) or (
            loop(name,group) and re.search(r"(?:\(\s*(?:UK|Canada|Australia)\s*\)|\s+(?:UK|Canada|Australia))\s*$",n,re.I)):
        return "international channel identity"
    if decision.get("category")=="International":return "international classification"
    return ""

def editorial_rules(rules,name,group,decision):
    if not sports(name,group,decision):return rules
    # The new sports exception supersedes only blanket international/language
    # exclusions. Explicit source/channel exclusions remain authoritative.
    return [r for r in rules if r not in (("*","international",None),("*","spanish",None))]

def identity(entry,raw=None,decision=None,guide_info=None):
    raw=raw or entry; decision=decision or {}; guide_info=guide_info or {}
    source=entry.attr("source") or raw.attr("source")
    name=clean(raw.name,source)
    group=decision.get("source_group",raw.attr("group-title"))
    if loop(raw.name,group):return "loop:"+loop_key(raw.name,source)
    # Keep explicit regional/time-shifted content and country editions distinct.
    reg=country(raw.attr("tvg-id"))
    if reg=="us":reg=""
    if not reg:
        m=re.search(r"\b(uk|canada|australia|latin america|latam)\b",name,re.I)
        if m:reg=keytext(m[1])
    west=bool(re.search(r"\b(?:west|pacific)\b",name,re.I) or re.search(r"(?:Pacific|West)\.",raw.attr("tvg-id"),re.I))
    east=bool(re.search(r"\b(?:east|eastern)\b",name,re.I))
    base=keytext(re.sub(r"\b(?:west|pacific|east|eastern)\b"," ",name,flags=re.I))
    # Only remove a time-zone word when a recognized national brand remains.
    network=NETWORKS.get(base) or NETWORKS.get(keytext(name))
    if network:
        feed="west" if west else "east" if east or network in EAST_DEFAULT else ""
        # ABC/CBS/etc. station names use station identifiers, not national label.
        if network in {"abc","cbs","nbc","fox","cw","pbs"}:
            station=decision.get("geography",{}).get("call_sign","")
            if not station and guide_info.get("verified") and len(guide_info.get("guide_call_signs",[]))==1:
                station=guide_info["guide_call_signs"][0]
            if station:network+=":"+station.casefold()
        return "network:"+network+":"+feed+":"+reg
    k=keytext(name)
    # Explicit affiliate call sign, network and subchannel (where given) are
    # stronger than a provider's market-prefix spelling. Never merge services
    # on different digital subchannels or different network affiliations.
    if str(decision.get("category","")).startswith("Local Stations") or re.search(r"\blocal\b",group,re.I):
        station=re.search(r"\b(ABC|CBS|NBC|FOX|PBS|CW|MNT|MY|IND|ION)\s+([KW][A-Z]{3})(?:[- ](?:DT|TV|LD|CD))?(?=\b)",name,re.I)
        if station and station[2].upper()!="WEST":
            sub=re.search(r"(?:\b\d{1,2}\.(\d{1,2})\b|(?:-DT|-LD|-CD)(\d+)\b)",name+" "+raw.attr("tvg-id"),re.I)
            number=(sub[1] or sub[2]) if sub else "1"
            return "station:"+station[1].casefold()+":"+station[2].casefold()+":"+number
    # Generic placeholders/numbered channels may have unrelated programming.
    if not k or re.fullmatch(r"(?:channel|tv|stream|feed|live|event|sports?)\s*\d*",k):
        return "unique:"+entry.url.split("|",1)[0]
    # Local stations with identical shorthand names in different markets must
    # not be conflated. Preserve explicit market and subchannel evidence.
    local=decision.get("geography",{})
    if local.get("call_sign") and str(decision.get("category","")).startswith("Local"):
        k+=":"+local["call_sign"].casefold()
    return "name:"+k+":"+reg

PRIORITY={keytext(n) for n in CONFIG["priority_networks"]}
MOVIES={NETWORKS.get(keytext(n),keytext(n)) for n in CONFIG["us_movie_networks"]}|{"showtime shoxbet"}
US_SPORTS={keytext(n) for n in CONFIG["us_sport_networks"]}

def family_limit(identity_key,rows,raw_by_key,decisions,guide_map):
    """One stable stream by default; backup slots require positive evidence."""
    if identity_key.startswith("loop:"):
        return DEFAULT_CAP,"continuous programme"
    for _,e in rows:
        k=e.url.split("|",1)[0]
        raw=raw_by_key.get(k,e)
        d=decisions.get(e.attr("tvg-id"),{})
        g=d.get("source_group",raw.attr("group-title"))
        category=str(d.get("category") or e.attr("group-title"))
        published_group=e.attr("group-title")
        info=guide_map.get(k,{}) or {}
        if loop(raw.name,g):continue
        if category in ("Local Stations - Kansas City","Local Stations - Wichita") or published_group in ("Local Stations - Kansas City","Local Stations - Wichita") or d.get("geography",{}).get("dma") in ("Kansas City","Wichita"):
            return CAP,"priority local market"
        # An always-on channel temporarily airing a live match does not gain
        # a backup slot unless its underlying channel qualifies separately.
        if (taxonomy.is_event_name(raw.name) or (e.attr("x-event-feed")=="yes" and e.attr("x-event-status") in ("upcoming","in_progress","delayed"))) and published_group.startswith("Live:"):
            return CAP,"live event"
        name=clean(raw.name,e.attr("source"))
        n=keytext(re.sub(r"\b(?:west|east|eastern|pacific)\b"," ",name,flags=re.I))
        network=NETWORKS.get(n,n)
        reg=country(raw.attr("tvg-id"))
        guide_reg=country(info.get("guide_id","")) if info.get("verified") else ""
        foreign=reg in COUNTRIES or guide_reg in COUNTRIES or bool(REGION.search(name) or REGION.search(g) or FOREIGN_PREFIX.search(name))
        if foreign:continue
        if identity_key.startswith("station:") or category.startswith("Local Stations"):
            continue  # non-priority-market affiliates are singletons
        if identity_key.startswith("network:"):
            network=identity_key.split(":")[1]
        if network in PRIORITY:return CAP,"popular US network"
        if network in MOVIES or n in MOVIES:return CAP,"US movie network"
        if category.startswith("Sports") or published_group.startswith(("Sports","Live:")):
            known=network in US_SPORTS or n in US_SPORTS or any(n.startswith(s+" ") for s in US_SPORTS if s not in {"fox sports","nbc sports","espn"})
            us=(reg=="us" or guide_reg=="us" or bool(re.search(r"\b(?:US|USA|United States)\b",raw.name+" "+g,re.I)) or d.get("geography",{}).get("country")=="US")
            if known or us:return CAP,"US sports network"
    return DEFAULT_CAP,"standard channel"

def schedule_fingerprints(path,ids,now=None):
    """Use actual XMLTV programme boundaries/titles, never one shared programme."""
    import datetime as dt
    import gzip
    import xml.etree.ElementTree as ET
    import hashlib
    import input_safety
    from guide import parse_time
    from event_epg import GENERIC
    now=dt.datetime.fromtimestamp(time.time() if now is None else now,dt.timezone.utc)
    start=now.replace(minute=0,second=0,microsecond=0)
    end=start+dt.timedelta(hours=12)
    records=defaultdict(list)
    # Published XML is UTC-normalized, but parse offsets for correctness.
    with input_safety.BoundedXML(gzip.open(path,"rb")) as f:
        root=None; depth=0
        for event,el in ET.iterparse(f,events=("start","end")):
            if event=="start":
                depth+=1
                if depth==1:
                    root=el
                    if root.tag!="tv":raise ValueError("Invalid guide root")
                continue
            if depth==2:
                cid=el.get("channel","")
                if el.tag=="programme" and cid in ids:
                    st=parse_time(el.get("start","")); en=parse_time(el.get("stop",""))
                    title=keytext(el.findtext("title") or "")
                    if st and en and st<end and en>start and title and not any(GENERIC in "".join(d.itertext()) for d in el.findall("desc")):
                        records[cid].append((st.isoformat(),en.isoformat(),title))
                root.remove(el);el.clear()
            depth-=1
    return {cid:hashlib.sha256(json.dumps(sorted(rows),separators=(",",":")).encode()).hexdigest()
            for cid,rows in records.items() if len(rows)>=3 and len({row[2] for row in rows})>=3}

def guide_evidence(items,path=None,now=None):
    """Use generated guide, or the digest-verified previous publication on reuse."""
    import hashlib
    if path is None:
        path=Path("ledger.xml.gz")
        if not path.is_file():
            path=Path("work/previous-guide.xml.gz")
            if not path.is_file():return {}
            try:
                manifest=json.loads(Path(".schedule/publication.json").read_text())
                if hashlib.file_digest(path.open("rb"),"sha256").hexdigest()!=manifest.get("guide_sha256"):return {}
            except (OSError,ValueError):return {}
    if not Path(path).is_file():return {}
    return schedule_fingerprints(path,{e.attr("tvg-id") for _,e in items},now)

def schedule_family(e,raw,d,info,signature):
    """Only corroborated schedule matches with compatible branding; never local or event slots."""
    if not signature or not info.get("verified"):return None
    group=d.get("source_group",raw.attr("group-title"))
    category=str(d.get("category",e.attr("group-title")))
    if loop(raw.name,group) or category.startswith("Local") or taxonomy.is_event_name(raw.name):return None
    if info.get("guide_call_signs"):return None
    n=clean(raw.name,e.attr("source"))
    reg=country(raw.attr("tvg-id")) or country(info.get("guide_id",""))
    feed="west" if re.search(r"\b(?:west|pacific)\b",n,re.I) or re.search(r"(?:pacific|west)\.",raw.attr("tvg-id"),re.I) else "east" if re.search(r"\b(?:east|eastern)\b",n,re.I) else ""
    base=keytext(re.sub(r"\b(?:west|pacific|east|eastern)\b"," ",n,flags=re.I))
    network=NETWORKS.get(base)
    if network:
        # Never collapse distinct known multiplexes or distinct feeds.
        brand=network
        if not feed and network in EAST_DEFAULT:feed="east"
    else:
        tokens=base.split()
        if not tokens or len(tokens[0])<4 or tokens[0] in {"channel","live","sports","news","movie","movies","music","local","united"}:return None
        # Require matching verified guide identity in addition to the schedule
        # for unrecognized brands; a shared movie is not sufficient.
        gid=info.get("guide_id","").casefold()
        if not gid:return None
        brand=tokens[0]+":"+gid
    return (brand,feed,reg or "us",signature)

def select(items,raw_by_key,decisions,guide_map,health,previous,now=None,schedules=None):
    now=time.time() if now is None else now
    by=defaultdict(list)
    def key(e):return e.url.split("|",1)[0]
    def quality(e):
        rec=health.get(key(e),{}); hist=rec.get("h",""); metrics=rec.get("metrics",{}) or {}
        good=e.attr("group-title")!="Not Working" and bool(hist) and hist.endswith("P")
        ratio=hist.count("P")/len(hist) if hist else 0.0
        recent=bool(rec.get("ok") and now-float(rec["ok"])<=7200)
        info=guide_map.get(key(e),{}) or {}
        # Prioritize the real guide for designated general network stations.
        priority=keytext(clean(e.name,e.attr("source"))) in {"fox","cw","the cw"}
        real=bool(info.get("verified") and info.get("current_real_until")) if priority else False
        return (int(good),int(e.attr("group-title")!="Not Working"),int(real),round(ratio,3),
                int(recent),min(len(hist),6),int(key(e) in previous),
                -float(metrics.get("startup_s",999)),float(metrics.get("speed_ratio",0)),float(metrics.get("download_mbps",0)))
    def host(e):return (urlsplit(key(e)).hostname or "").lower()
    # Name-based families are the primary identity. Actual EPG evidence can
    # join otherwise separate spelling variants, without changing any channel ID.
    schedules=schedules or {}
    aliases={}
    def find(k):
        while k in aliases:k=aliases[k]
        return k
    evidence={}
    for order,e in items:
        raw=raw_by_key.get(key(e),e)
        d=decisions.get(e.attr("tvg-id"),{})
        info=guide_map.get(key(e),{}) or {}
        ident=identity(e,raw,d,info)
        by[ident].append((order,e))
        sig=schedule_family(e,raw,d,info,schedules.get(e.attr("tvg-id")))
        if sig is not None:
            if sig in evidence:
                a,b=find(evidence[sig]),find(ident)
                if a!=b:aliases[b]=a
            else:evidence[sig]=ident
    if aliases:
        combined=defaultdict(list)
        for ident,rows in by.items():combined[find(ident)].extend(rows)
        by=combined
    kept=[]; dropped={}; families=[]
    def reliable(e):
        rec=health.get(key(e),{});h=rec.get("h","")
        return e.attr("group-title")!="Not Working" and h.endswith("PPP") and now-float(rec.get("ok",0))<=7200
    def sustained_failure(e):
        rec=health.get(key(e),{});h=rec.get("h","")
        return h.endswith("FF") or (e.attr("group-title")=="Not Working" and now-float(rec.get("ok",0))>=24*3600)
    def priority_real(e):
        info=guide_map.get(key(e),{}) or {}
        return bool(info.get("verified") and info.get("current_real_until"))
    for identity_key,rows in by.items():
        rows.sort(key=lambda item:(quality(item[1]),-item[0],key(item[1])),reverse=True)
        cap,cap_reason=family_limit(identity_key,rows,raw_by_key,decisions,guide_map)
        incumbents=[x for x in rows if key(x[1]) in previous]
        # Initial compaction ranks all existing copies. Subsequent cycles keep
        # the selected incumbent(s), even when a different stream scores higher.
        winners=incumbents[:cap]
        for i,incumbent in enumerate(winners):
            e=incumbent[1]
            if not sustained_failure(e):continue
            alternatives=[x for x in rows if x not in winners and reliable(x[1])]
            if alternatives:
                # Preserve the existing priority-network real-guide preference.
                if keytext(clean(e.name,e.attr("source"))) in {"fox","cw","the cw"} and priority_real(e):
                    alternatives=[x for x in alternatives if priority_real(x[1])]
                if alternatives:winners[i]=alternatives[0]
        if not winners:winners=rows[:1]
        while len(winners)<cap:
            remaining=[x for x in rows if x not in winners]
            if not remaining:break
            first=winners[0][1]; best=remaining[0][1]; q=quality(best)
            independent=[x for x in remaining if host(x[1])!=host(first) and quality(x[1])[:3]==q[:3]
                         and quality(x[1])[3]>=q[3]-.15]
            candidate=independent[0] if independent else remaining[0]
            # Do not add a known failing or unchecked backup merely to fill a slot.
            if candidate[1].attr("group-title")=="Not Working" or not health.get(key(candidate[1]),{}).get("h","").endswith("P"):
                break
            winners.append(candidate)
        retained={key(e) for _,e in winners}
        kept.extend(winners)
        if len(rows)>len(winners):
            sample={"identity":identity_key,"cap":cap,"cap_reason":cap_reason,"before":len(rows),"kept":[{"id":e.attr("tvg-id"),"name":e.name,"source":e.attr("source")} for _,e in winners],"removed":[]}
            for _,e in rows:
                if key(e) not in retained:
                    dropped[key(e)]=identity_key
                    sample["removed"].append({"id":e.attr("tvg-id"),"name":e.name,"source":e.attr("source")})
            families.append(sample)
    return kept,dropped,families
