"""Conservative channel classification with reusable evidence and audit metadata.
No network I/O. Scores are policy thresholds, not statistical probabilities.
"""
from __future__ import annotations
import json
import hashlib
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit
from collections import defaultdict

CONFIG = json.loads((Path(__file__).resolve().parent.parent / "config" / "classification.json").read_text(encoding="utf-8"))
SCORES = CONFIG["confidence"]
DB_CATEGORIES=json.loads((Path(__file__).resolve().parent.parent/"config"/"us-channel-categories.json").read_text(encoding="utf-8"))
MERGED_GROUPS={"Local News":"Local Stations","Radio & Audio":"Music","TV Series":"Entertainment"}
SPORT_GROUP = {"Racing": "Racing & Motorsports", "Boxing": "Boxing & Combat",
               "MMA": "MMA", "Wrestling": "Wrestling", "Rodeo": "Equestrian & Rodeo",
               "Poker": "Poker & Billiards", "Billiards": "Poker & Billiards"}
def norm(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", value).split())

def plain_name(name):
    name = re.sub(r"\[\s*(?:geo.blocked|not 24/7|hd|fhd|uhd|\d{3,4}p)\s*\]", " ", name, flags=re.I)
    name = re.sub(r"\(\s*(?:\d{3,4}p|4k|hd|fhd|uhd|stream \d+|source \d+)\s*\)", " ", name, flags=re.I)
    for suffix in CONFIG["provider_suffixes"]:
        name = re.sub(r"\(\s*" + re.escape(suffix) + r"\s*\)", " ", name, flags=re.I)
    return " ".join(name.split())

ALIASES = {norm(a): (group, a) for group, values in CONFIG["aliases"].items() for a in values}
LEAGUE_ALIASES = sorted([(norm(a), sport, league, country) for sport, league, aliases, country in CONFIG["leagues"] for a in aliases],
                        key=lambda x: (-len(x[0]), x[0]))
def competition(text):
    """Longest explicit alias wins; ambiguous, non-overlapping aliases abstain."""
    # Explicit provider league tags are stronger than incidental network names.
    for bracket in re.findall(r'\[([^\]]+)\]', text):
        tag = norm(bracket)
        exact = [(s,l,c) for a,s,l,c in LEAGUE_ALIASES if a == tag]
        if len(set(exact)) == 1:
            return exact[0]
    n = " " + norm(text) + " "
    hits = []
    spans = []
    for a, sport, league, country in LEAGUE_ALIASES:
        for m in re.finditer(r"(?<!\w)" + re.escape(a) + r"(?!\w)", n):
            if any(m.start() < end and m.end() > start for start, end in spans):
                continue
            spans.append((m.start(), m.end()))
            hits.append((sport, league, country))
    distinct = set(hits)
    if {x[:2] for x in distinct} == {('Basketball','NBA'),('Basketball','NBA Cup')}:
        return next(x for x in distinct if x[1]=='NBA Cup')
    return hits[0] if len(distinct) == 1 else None

SPORT_PATTERNS = [
    ("Basketball", r"\bbasketball\b|\bhoops?\b"),
    ("Football", r"\bamerican football\b|\bgridiron\b|\bfootball\b"),
    ("Baseball", r"\bbaseball\b"),
    ("Hockey", r"\bhockey\b"),
    ("Soccer", r"\bsoccer\b|\bf[uú]tbol\b|\bfootball club\b"),
    ("Racing", r"\bmotorsports?\b|\bgrand prix\b|\bracing\b"),
    ("MMA", r"\bmma\b|\bmixed martial arts\b"),
    ("Boxing", r"\bboxing\b|\bkickboxing\b"),
    ("Wrestling", r"\bwrestling\b"),
    ("Golf", r"\bgolf\b"),
    ("Tennis", r"\btennis\b"),
    ("Cricket", r"\bcricket\b"),
    ("Rugby", r"\brugby\b"),
    ("Lacrosse", r"\blacrosse\b"),
    ("Pickleball", r"\bpickleball\b"),
    ("Volleyball", r"\bvolleyball\b"),
    ("Softball", r"\bsoftball\b"),
    ("Gymnastics", r"\bgymnastics\b"),
    ("Bowling", r"\bbowling\b"),
    ("Poker", r"\bpoker\b"),
    ("Billiards", r"\bbilliards?\b"),
    ("Rodeo", r"\brodeo\b"),
    ("Cycling", r"\bcycling\b"),
    ("Swimming", r"\bswimming\b"),
    ("Darts", r"\bdarts\b"),
    ("Esports", r"\besports?\b"),
]
MATCHUP = re.compile(r"\b(?:vs\.?|versus|v\.?)\s|\s@\s", re.I)
EVENT_MARKER = re.compile(r"\b(?:in progress|main feed|stream \d+|source \d+|dec \d+|jan \d+|feb \d+|mar \d+|apr \d+|may \d+|jun \d+|jul \d+|aug \d+|sep \d+|oct \d+|nov \d+|tbd)\b|\d{1,2}:\d{2}\s*(?:am|pm)", re.I)
def sport_identity(text):
    comp = competition(text)
    if comp:
        return comp[0]
    hits = {s for s, p in SPORT_PATTERNS if re.search(p, text, re.I)}
    return next(iter(hits)) if len(hits) == 1 else ""

def is_event_name(name):
    return bool(MATCHUP.search(name) and (competition(name) or EVENT_MARKER.search(name))) or bool(competition(name) and EVENT_MARKER.search(name))
def sport_category(sport):
    return "Sports - " + SPORT_GROUP.get(sport, sport) if sport else "Sports - Events"

LOCAL_MARKET_GROUPS = CONFIG.get("local_market_groups", {})
LOCAL_GROUPS = {"Local Stations", *("Local Stations - "+m for m in LOCAL_MARKET_GROUPS)}

def local_market(name, tvg_id="", category=""):
    """DMA assignment based on station identity, never a team/city substring."""
    clean=plain_name(name).replace("ⓧ","").strip()
    if MATCHUP.search(clean) or re.search(r"\b(?:chiefs|royals|sporting kansas city|wichita state|fanduel|sports network)\b",clean,re.I):
        return "", ""
    prefix=re.match(r"^(KS|MO)\s*\|\s*(Kansas City|Wichita|Hutchinson)\s*\|\s*(.+)$",clean,re.I)
    network=r"(?:ABC|CBS|NBC|FOX|PBS|CW|THE CW|MY|MNT|IND|ION|TELEMUNDO|UNIVISION|UNIMAS)"
    explicit=re.search(r"^"+network+r"\s+(?:\(United States\)\s+)?([KW][A-Z]{3})(?=\b|[-])",prefix[3] if prefix else clean,re.I)
    compact=re.fullmatch(network+r"([KW][A-Z]{3})(?:-?(?:TV|DT|LD|CD)\d*)?\.us(?:_locals\d+)?",tvg_id,re.I)
    explicit_id=re.match(r"^([KW][A-Z]{3})(?:-?(?:TV|DT|LD|CD)\d*)?\.us(?:_locals\d+)?$",tvg_id,re.I)
    signs={m[1].upper() for m in (explicit,compact,explicit_id) if m}
    if category=="Local Stations":
        signs.update(re.findall(r"(?<![A-Za-z0-9])([KW][A-Z]{3})(?=\b|[-])",clean))
        signs.update(re.findall(r"@([KW][A-Z]{3})(?:TV|DT|LD|CD)?\b",tvg_id,re.I))
    matches=[(market,cs) for market,stations in LOCAL_MARKET_GROUPS.items() for cs in signs if cs in stations]
    if len(set(matches))!=1:return "", ""
    market,cs=matches[0]
    if prefix and (prefix[2].casefold()=="kansas city")!=(market=="Kansas City"):return "", ""
    if not prefix and category!="Local Stations" and not explicit:return "", ""
    return market,cs

def classify(name, source_group="", genres=None, url="", legacy=None, tvg_id=""):
    clean = plain_name(name)
    key = norm(clean)
    candidates = defaultdict(list)
    def add(cat, score, why):
        if cat:
            candidates[cat if cat=="TV Series" else MERGED_GROUPS.get(cat,cat)].append((score, why))
    comp = competition(clean)
    sport = sport_identity(clean)
    source_comp=competition(source_group)
    if not comp and source_comp and is_event_name(name):
        comp=source_comp
        sport=comp[0]
    explicit_event = is_event_name(name)
    if explicit_event:
        add("Sports - Events", 96 if comp else 85, "structured event feed")
    # Exact identity overrides both weaker source labels and generic name rules.
    alias = ALIASES.get(key)
    if alias:
        add(alias[0], SCORES["alias"], "canonical alias: " + alias[1])
    low = clean.casefold()
    db_cat=DB_CATEGORIES.get(tvg_id.split("@",1)[0].casefold()) if tvg_id else None
    # Broad directory categories are fallback evidence, not a competing genre.
    # In particular, "general" in the directory does not mean a national network.
    if re.search(r"\b(?:radio|fm radio|audio only)\b",low):add("Music",90,"radio/audio identity")
    # Require real station-like context, not any capitalized K/W word.
    call = re.search(r"(?<![A-Z0-9])([KW][A-Z]{2,3})(?:-?(?:TV|DT|LD|CD|LP|CA)\d*|(?=\s+\d{1,2}\b))", clean)
    if not call:
        call = re.search(r"\(([KW][A-Z]{3})\)", clean)
    if not call and tvg_id:
        call = re.search(r"@([KW][A-Z]{3})(?:TV|DT|LD|CD)\b", tvg_id, re.I)
    if not call:
        call = re.search(r"^(?:ABC|CBS|NBC|FOX|Fox|PBS|MNT|CW|The CW|Telemundo|UniMas|Univision)\s+(?:\(United States\)\s+)?([KW][A-Z]{3})(?:-?(?:TV|DT|LD|CD|LP|CA)\d*)?\s*$", clean)
    if call and legacy and (call.group(1).upper() not in legacy.NOT_CALL_SIGNS or re.search(r"\b"+re.escape(call.group(1))+r"-(?:TV|DT|LD|CD|LP|CA)\d*\b",clean)) and not explicit_event:
        add("Local Stations", 96, "station-form call sign or network affiliation")
    elif re.match(r"^(?:abc|cbs|nbc|fox|cw|pbs)\s+(?:\d{1,2}\b|local\b)\s+[a-z]", low) and not explicit_event:
        add("Local Stations", 88, "affiliate and market pattern")
    if re.search(r"\b(?:webcams?|cams?|live view|earthcam)\b",low):
        add("Live Cams",96,"explicit live camera identity")
    # Explicit government/public access language, not a generic Channel or city.
    if re.search(r"\b(?:public access|cable access|community media|community television|government access|city of|citytv|county television|county tv|city council|township|legislative|citicable)\b", low) or re.match(r"^(?:can tv|akaku|accessvision|bhtv|cmap channel|cvtv channel|nctv|pct channel|tap tv channel)\s*\d+", low):
        add("Government & Public Access", 90, "public-access identifier")
    host = (urlsplit(url).hostname or "").lower()
    if host == "livestream.telvue.com" or host.endswith(".granicus.com") or host == "granicus.com" or host.endswith(".swagit.com"):
        add("Government & Public Access", 82, "public-access hosting")
    # Strong Spanish language evidence. Do not infer a country from language.
    spanish_identity = bool(re.search(r"\b(?:en espa[nñ]ol|espa[nñ]ol|spanish|telemundo|univisi[oó]n|unim[aá]s|noticias|tudn|galavisi[oó]n|latinos?|latinas?|deportes|novelas?|estrella\s*(?:tv|news|games)|hispanic)\b|^cine\s+", low))
    if spanish_identity:
        add("Spanish", 94, "explicit Spanish language or brand")
    for provider, groups in CONFIG.get("provider_genres",{}).items():
        if key.startswith(provider+" "):
            mapped=groups.get(key[len(provider)+1:])
            if mapped:
                add(mapped,92,"provider + exact genre label")
    if re.match(r"^(?:vevo|xite|stingray)\b",low):
        add("Music",94,"music service brand")
    if not explicit_event and re.match(r'^\s*(NFL|NBA|NHL|MLB|MLS|WNBA)\s*:\s*\S', name, re.I):
        add('Sports - Team Channels', 93, 'dedicated team feed label')
    elif not explicit_event and sport and not alias:
        add(sport_category(sport), 87 if comp else 79, "sport/competition name")
    if legacy:
        full_group=source_group.casefold().strip()
        parts=[full_group] if full_group in CONFIG["source_group_overrides"] else re.split(r"[;,/]", full_group)
        for part in parts:
            part = " ".join(part.split())
            mapped = CONFIG["source_group_overrides"].get(part, legacy.GROUP_MAP.get(part))
            if not mapped:
                mapped = next((c for c, _ in legacy.RULES if c.casefold() == part), None)
            if mapped == "Sports":
                mapped = sport_category(sport) if sport else "Sports - General Networks"
            if not mapped and part.startswith("sports |"):
                mapped = sport_category(sport) if sport else "Sports - General Networks"
            if mapped == "Sports - Events" and not (MATCHUP.search(name) or EVENT_MARKER.search(name) or comp):
                mapped = ""
            if mapped:
                source_score = 75 if mapped in ("TV Series","Entertainment","Sports - General Networks") else 84
                if mapped=="Local Stations" and not (call or re.match(r"^(?:abc|cbs|nbc|fox|cw|pbs)\s+",low)):
                    source_score=75
                add(mapped, source_score, "source group: " + part)
        # Count only one hit per category, and never let generic terms alone decide.
        for cat, rx in legacy._COMPILED:
            if cat in ("Government & Public Access", "Spanish", "Sports"):
                continue
            match = rx.search(low)
            if not match:
                continue
            token = norm(match.group())
            if token in CONFIG["weak_words"] and key != token and cat not in ("News","Weather","Music","Movies","Kids","Comedy","Drama","Religious","Science & Tech","Food & Cooking"):
                continue
            score = SCORES["weak_name"] if token in CONFIG["weak_words"] else min(91,SCORES["specific_name"]+max(0,len(token.split())-1)*2)
            if cat == "International" and (token == "turk" or key == "the young turks"):
                continue
            add(cat, score, "name phrase: " + token)
        weights = defaultdict(int)
        # Accept duration weights from verified guides; old list fixtures remain supported.
        genre_evidence = list(genres.items()) if isinstance(genres,dict) else [(g,max(1,3-i)) for i,g in enumerate(genres or [])]
        for genre, duration in genre_evidence:
            for cat, rx in legacy._GENRE:
                if rx.search(genre.casefold()):
                    if cat == "Sports":
                        cat = sport_category(sport) if sport else "Sports - General Networks"
                    weights[cat] += max(1,int(duration))
                    break
        if weights:
            ordered = sorted(weights.items(), key=lambda x: (-x[1], x[0]))
            top, weight = ordered[0]
            if len(ordered) == 1 or weight > ordered[1][1]:
                share=weight/sum(weights.values())
                if share>=0.6:
                    add(top,SCORES["genre"],"dominant guide genres: "+str(round(share*100))+"% of mapped duration")
                else:
                    add(top,77,"provisional guide genre plurality")
    ranked = []
    for cat, evidence in candidates.items():
        best = max(s for s, _ in evidence)
        score = min(99, best + (4 if len({r.split(":")[0] for _, r in evidence}) > 1 else 0))
        ranked.append((score, cat, "; ".join(r for _, r in evidence)))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    if ranked and ranked[0][1]=="TV Series":
        more_specific=[x for x in ranked[1:] if x[1] not in ("Entertainment","General TV Networks","TV Series") and x[0]>=SCORES["provisional"] and ranked[0][0]-x[0]<=10]
        if more_specific:
            winner=more_specific[0]
            ranked=[winner]+[x for x in ranked if x!=winner and x[1]!="TV Series"]
    score, cat, reason = ranked[0] if ranked else (0, "Other", "no reliable evidence")
    if ranked and len(ranked)>1 and score < 92 and score-ranked[1][0]<5:
        source_supported = [item for item in ranked if any(r.startswith("source group:") for _,r in candidates[item[1]]) and item[0]>=82 and score-item[0]<5]
        if len(source_supported)==1 and score<=89:
            score,cat,reason=source_supported[0]
            score=min(score,84)
            reason += "; provisional source-group tie break"
        else:
            reason += "; competing category: " + ranked[1][1]
            score, cat = min(score, 69), "Other"
    if alias and not explicit_event:
        cat, score, reason = alias[0], SCORES["alias"], "canonical alias: " + alias[1]
    if score < SCORES["provisional"]:
        cat = "Other"
    if cat=="Other" and db_cat and db_cat not in ("Adult","General TV Networks","Entertainment") and "competing category" not in reason:
        cat,score,reason=db_cat,82,"exact IPTV-org US channel identity (fallback)"
    # A clear source sport label should never become an unrelated entertainment group.
    if explicit_event:
        score, cat, reason = (96 if comp else 85), "Sports - Events", "structured event feed; live status not asserted"
    geography = dict(CONFIG["local_markets"].get(key, {}))
    if call:
        geography.update(CONFIG["local_markets"].get(call.group(1).casefold(), {}))
        if cat == "Local Stations":
            geography["call_sign"] = call.group(1).upper()
            geography.setdefault("country", "US")
    if cat=="Local Stations" and not geography.get("state"):
        market=re.search(r"\(([A-Za-z .'-]+?)[, ]+([A-Z]{2})\)",clean)
        if market and market.group(2) in {"AL","AK","AZ","AR","CA","CO","CT","DE","FL","GA","HI","ID","IL","IN","IA","KS","KY","LA","ME","MD","MA","MI","MN","MS","MO","MT","NE","NV","NH","NJ","NM","NY","NC","ND","OH","OK","OR","PA","RI","SC","SD","TN","TX","UT","VT","VA","WA","WV","WI","WY","DC"}:
            geography.update(country="US",state=market.group(2),market=market.group(1))
    if comp and comp[2]:
        geography["competition_country"] = comp[2]
    stream_id = 'ch.' + hashlib.sha1(url.split('|',1)[0].encode()).hexdigest()[:12] if url else ''
    override = CONFIG.get('channel_overrides',{}).get(stream_id) or CONFIG.get('channel_overrides',{}).get(key)
    if override:
        cat, score, reason = override['category'], 100, 'approved override: ' + override.get('reason','configured')
        geography.update(override.get('geography',{}))
    cat=MERGED_GROUPS.get(cat,cat)
    market,market_call=local_market(name,tvg_id,cat)
    if market and not explicit_event and not override and cat not in ("Religious","Shopping","Spanish","LGBTQ+","International","Black Entertainment"):
        cat="Local Stations - "+market
        score,reason=98,"explicit local market station: "+market_call
        geography.update(CONFIG["local_markets"].get(market_call.lower(),{}))
        geography.update(call_sign=market_call,country="US",dma=market)
        geography.setdefault("market",market)
        geography.setdefault("state","MO" if market=="Kansas City" else "KS")
    language = "es" if cat=="Spanish" or spanish_identity else ""
    if cat=="Local Stations" and not geography.get("market"):
        # Match a single known call sign, including bare and compact forms.
        hits={k for k in re.findall(r"(?<![A-Za-z0-9])([KW][A-Z]{2,3})(?=\b|(?:TV|DT|LD|CD)\b)",name+" "+tvg_id) if k.lower() in CONFIG["local_markets"]}
        if len(hits)==1:
            geography.update(CONFIG["local_markets"][next(iter(hits)).lower()])
    for label,code in (("english","en"),("hindi","hi"),("arabic","ar"),("french","fr"),("portuguese","pt"),("korean","ko"),("japanese","ja"),("german","de"),("punjabi","pa"),("urdu","ur")):
        if not language and re.search(r"\b"+label+r"\b", source_group.casefold()):
            language=code
    return {"category": cat, "confidence": score, "reason": reason,
            "canonical_name": alias[1] if alias else clean, "sport": comp[0] if comp else sport,
            "competition": comp[1] if comp else "", "language": language,
            "geography": geography, "review": score < SCORES["automatic"],
            "alternatives": [{"category": c, "confidence": s} for s,c,_ in ranked[1:4]]}

def event_group(name,decision=None,status="unverified"):
    """An event folder is not evidence that an event is currently live."""
    decision=decision or {}
    comp=competition(name)
    sport,league=(comp[:2] if comp else (decision.get("sport",""),decision.get("competition","")))
    if not sport:
        source_comp=competition(decision.get("source_group",""))
        if source_comp:sport,league=source_comp[:2]
    if not sport:
        key=norm(plain_name(name))
        for phrase,pair in CONFIG.get("event_competition_overrides",{}).items():
            if re.search(r"(?<!\w)"+re.escape(phrase)+r"(?!\w)",key):
                sport,league=pair;break
    sport=sport or sport_identity(name)
    # NFL asserted only by a provider folder is not enough to assign an
    # uncorroborated matchup to the professional league.
    if (sport,league)==("Football","NFL") and not comp:
        league=""
    label="Live: "+(sport or "Unclassified Events")
    if league:label+=" - "+league
    if status=="completed":
        return "Sports - Completed Events"
    return label if sport else "Sports - Unclassified Events"

def local_display_name(name, decision):
    if decision.get("category") not in LOCAL_GROUPS:return name
    geo=decision.get("geography") or {}
    market,state=geo.get("market",""),geo.get("state","")
    if not market or not state:return name
    n=norm(name); m=norm(market)
    # Already contains the region and state, or our prior migration.
    market_forms={m,*[norm(x) for x in re.split(r"[-/]",market) if len(x.strip())>3]}
    if m.endswith(" city"):market_forms.add(m[:-5])
    has_market=any(re.search(r"(?<!\w)"+re.escape(x)+r"(?!\w)",n) for x in market_forms)
    if re.match(r"^(?:KS|MO)\s*\|\s*(?:Kansas City|Wichita|Hutchinson)\s*\|",name,re.I):return name
    if has_market and re.search(r"(?<!\w)"+re.escape(state.lower())+r"(?!\w)",n):
        return name
    if has_market:
        return name+" ("+state+")"
    return name+" ("+market+", "+state+")"
