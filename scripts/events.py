"""Live events: find channels that carry a live game or event now or within
the next 4 hours, and file them under "Live: <Sport> - <League>".

Evidence, all free and keyless:
  - ESPN's public scoreboard feeds (today and tomorrow, ~35 leagues worldwide):
    start times, teams, league, status.
  - The combined guide: guide.py saves each channel's upcoming sports and live
    listings to .schedule/events.json at every rebuild.
  - The channel name ("NBA: Lakers vs Celtics 7:30 PM").

Rules (chosen by the user, 2026-12-02):
  - A channel with a live event starting within LEAD_HOURS (12) is added early, even
    if its feed is not up yet, named "<channel> | <time> CT <event>".
  - While live it appears only in its Live category.
  - Event-only feeds ("[Not 24/7]" or added early) stay until their stream
    fails a check after the event started (plus START_GRACE_MIN for late
    starts) or KEEP_DAYS after the event ended, whichever comes first; after
    the end they are named "<channel> | ENDED: <event>". Always-on channels
    leave when the guide shows no live event.
Network failures never stop a sync: the last saved schedule is used.
Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import unicodedata
import taxonomy
import event_time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LEAD_HOURS = float(os.getenv("LIVE_LEAD_HOURS", "12"))
KEEP_DAYS = float(os.getenv("LIVE_KEEP_DAYS", "3"))
START_GRACE_MIN = float(os.getenv("LIVE_START_GRACE_MIN", "45"))
MAX_EVENT_HOURS = float(os.getenv("LIVE_MAX_EVENT_HOURS", "8"))  # safety cap without an end time
GUIDE_MAX_AGE_H = float(os.getenv("LIVE_GUIDE_MAX_AGE_H", "8"))
ESPN_MAX_AGE_H = float(os.getenv("LIVE_SCHEDULE_MAX_AGE_H", "6"))
ESPN_FILE = Path(os.getenv("ESPN_FILE", ".schedule/espn.json"))
STATE_FILE = Path(os.getenv("LIVE_STATE_FILE", ".schedule/live.json"))
GUIDE_EVENTS_FILE = Path(os.getenv("GUIDE_EVENTS_FILE", ".schedule/events.json"))
ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/scoreboard?dates={day}&limit=300"

# (espn sport, espn league, Sport label, League label, name keywords)
LEAGUES: list[tuple[str, str, str, str, str]] = [
    ("football", "nfl", "Football", "NFL", r"\bnfl\b"),
    ("football", "college-football", "Football", "College Football", r"\bncaaf\b|college football|\bcfb\b"),
    ("football", "cfl", "Football", "CFL", r"\bcfl\b"),
    ("football", "ufl", "Football", "UFL", r"\bufl\b"),
    ("basketball", "nba", "Basketball", "NBA", r"\bnba\b"),
    ("basketball", "wnba", "Basketball", "WNBA", r"\bwnba\b"),
    ("basketball", "mens-college-basketball", "Basketball", "College Basketball", r"\bncaab\b|\bncaam\b|college basketball"),
    ("basketball", "womens-college-basketball", "Basketball", "Women's College Basketball", r"\bncaaw\b|women'?s college basketball"),
    ("basketball", "nba-development", "Basketball", "G League", r"\bg league\b"),
    ("baseball", "mlb", "Baseball", "MLB", r"\bmlb\b"),
    ("baseball", "college-baseball", "Baseball", "College Baseball", r"college baseball"),
    ("hockey", "nhl", "Hockey", "NHL", r"\bnhl\b"),
    ("hockey", "mens-college-hockey", "Hockey", "College Hockey", r"college hockey"),
    ("soccer", "eng.1", "Soccer", "Premier League", r"premier league|\bepl\b"),
    ("soccer", "esp.1", "Soccer", "LaLiga", r"\blaliga\b|la liga"),
    ("soccer", "ger.1", "Soccer", "Bundesliga", r"bundesliga"),
    ("soccer", "ita.1", "Soccer", "Serie A", r"serie a\b"),
    ("soccer", "fra.1", "Soccer", "Ligue 1", r"ligue 1"),
    ("soccer", "fra.2", "Soccer", "Ligue 2", r"ligue 2"),
    ("soccer", "esp.2", "Soccer", "LaLiga 2", r"laliga 2|segunda"),
    ("soccer", "ger.2", "Soccer", "2. Bundesliga", r"2\. bundesliga"),
    ("soccer", "pol.1", "Soccer", "Ekstraklasa", r"ekstraklasa"),
    ("soccer", "sui.1", "Soccer", "Swiss Super League", r"swiss super league"),
    ("soccer", "chi.1", "Soccer", "Chile Primera División", r"chile liga de primera"),
    ("soccer", "bol.1", "Soccer", "Bolivia División Profesional", r"bolivia division profesional"),
    ("soccer", "bel.cup", "Soccer", "Belgian Cup", r"belgian cup"),
    ("soccer", "caf.champions", "Soccer", "CAF Champions League", r"caf champions league"),
    ("soccer", "usa.1", "Soccer", "MLS", r"\bmls\b"),
    ("soccer", "usa.nwsl", "Soccer", "NWSL", r"\bnwsl\b"),
    ("soccer", "mex.1", "Soccer", "Liga MX", r"liga mx"),
    ("soccer", "uefa.champions", "Soccer", "Champions League", r"champions league|\bucl\b"),
    ("soccer", "uefa.europa", "Soccer", "Europa League", r"europa league|\buel\b"),
    ("soccer", "uefa.europa.conf", "Soccer", "Conference League", r"conference league|\buecl\b"),
    ("soccer", "eng.fa", "Soccer", "FA Cup", r"\bfa cup\b"),
    ("soccer", "eng.2", "Soccer", "EFL Championship", r"\befl\b|championship"),
    ("soccer", "ned.1", "Soccer", "Eredivisie", r"eredivisie"),
    ("soccer", "por.1", "Soccer", "Primeira Liga", r"primeira liga"),
    ("soccer", "conmebol.libertadores", "Soccer", "Copa Libertadores", r"libertadores"),
    ("soccer", "fifa.world", "Soccer", "World Cup", r"world cup"),
    ("soccer", "fifa.friendly", "Soccer", "International Friendly", r"friendly"),
    ("mma", "ufc", "MMA", "UFC", r"\bufc\b"),
    ("mma", "pfl", "MMA", "PFL", r"\bpfl\b"),
    ("golf", "pga", "Golf", "PGA Tour", r"\bpga\b"),
    ("golf", "lpga", "Golf", "LPGA", r"\blpga\b"),
    ("racing", "f1", "Racing", "Formula 1", r"formula 1|\bf1\b"),
    ("racing", "nascar-premier", "Racing", "NASCAR", r"nascar"),
    ("racing", "irl", "Racing", "IndyCar", r"indycar"),
    ("tennis", "atp", "Tennis", "ATP", r"\batp\b"),
    ("tennis", "wta", "Tennis", "WTA", r"\bwta\b"),
]
LEAGUE_RES = [(re.compile(rx, re.I), sport, league) for _, _, sport, league, rx in LEAGUES]

# Sports without a league we can name.
SPORT_WORDS = [
    ("Boxing", r"\bboxing\b|\bfight night\b"), ("Wrestling", r"\bwwe\b|\baew\b|wrestl"),
    ("Poker", r"\bpoker\b|\bwpt\b|\bwsop\b"), ("Rugby", r"\brugby\b"), ("Cricket", r"\bcricket\b"),
    ("Volleyball", r"volleyball"), ("Pickleball", r"pickleball"), ("Cycling", r"cycling|tour de"),
    ("Esports", r"\besports?\b|\bleague of legends\b|\bvalorant\b|\bcs2\b"),
    ("Soccer", r"\bsoccer\b|\bf[uú]tbol\b|\bfootball club\b|\bfc\b"),
    ("Basketball", r"basketball"), ("Football", r"\bfootball\b"), ("Baseball", r"baseball"),
    ("Hockey", r"hockey"), ("Golf", r"\bgolf\b"), ("Tennis", r"\btennis\b"), ("Racing", r"racing|grand prix"),
    ("MMA", r"\bmma\b"), ("Lacrosse", r"lacrosse"), ("Softball", r"softball"),
    ("Track & Field", r"track and field|athletics"), ("Swimming", r"swimming"), ("Rodeo", r"rodeo|\bpbr\b"),
    ("Bowling", r"bowling"), ("Darts", r"\bdarts\b"), ("Snooker & Pool", r"snooker|billiards|\bpool\b"),
]
SPORT_RES = [(sport, re.compile(rx, re.I)) for sport, rx in SPORT_WORDS]
MATCHUP_RE = re.compile(r"\b(vs\.?|v\.?|versus|at|@)\s", re.I)
NOT_24_7_RE = re.compile(r"\[\s*not 24/7\s*\]", re.I)
CT = event_time.CT

def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_iso(text: str) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except (ValueError, AttributeError):
        return None


# ------------------------------------------------------------------ ESPN

def broadcast_networks(comp: dict) -> list[str]:
    """Published network labels, not evidence of stream availability.

    Inspired by networksOf in Streamed Arena (MIT, Braedennn, 2026);
    independently implemented for Ledger's existing ESPN scoreboard reader.
    """
    names = {}
    def add(value):
        if isinstance(value, str):
            value = " ".join(value.split()).strip()
            if value and len(value) <= 120:
                names.setdefault(value.casefold(), value)
    for broadcast in comp.get("broadcasts") or []:
        if isinstance(broadcast, dict):
            for value in broadcast.get("names") or []:
                add(value)
    for broadcast in comp.get("geoBroadcasts") or []:
        if isinstance(broadcast, dict):
            media = broadcast.get("media")
            if isinstance(media, dict):
                add(media.get("shortName"))
    return list(names.values())


def corroborating_network(channel: str, tvg_name: str, networks: list[str]) -> str:
    """Exact normalized network identity only; never infer playback from a label."""
    def clean(value):
        return re.sub(r"[^a-z0-9]+", "", re.sub(r"\s*\((?:\d{3,4}p|HD|FHD|UHD|4K)\)\s*$", "", value, flags=re.I).casefold())
    candidates = {clean(channel), clean(tvg_name)} - {""}
    return next((n for n in networks if isinstance(n, str) and clean(n) in candidates), "")


def _espn_one(sport: str, league: str, day: str) -> list[dict]:
    url = ESPN_URL.format(sport=sport, league=league, day=day)
    if league in ("mens-college-basketball","womens-college-basketball","college-football"):
        url = url.replace("limit=300","limit=500&groups=50")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as r:
        data = json.loads(r.read(12_000_001).decode("utf-8", "replace"))
    if not isinstance(data,dict) or not isinstance(data.get("events"),list):
        raise ValueError("Invalid ESPN scoreboard response")
    out = []
    for ev in data.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        teams = []  # one list of names per competitor
        participants = []
        for c in comp.get("competitors", []):
            t = c.get("team") or c.get("athlete") or {}
            names = []
            for k in ("displayName", "shortDisplayName", "name", "abbreviation"):
                v = (t.get(k) or "").strip()
                if v and len(v) >= 4 and v not in names:
                    names.append(v)
            if names:
                teams.append(names)
                participants.append({"id": str(t.get("id") or c.get("id") or ""), "aliases": names, "location": t.get("location", "")})
        status = ((ev.get("status") or {}).get("type") or {})
        out.append({"start": ev.get("date", ""), "name": ev.get("name", ""), "short": ev.get("shortName", ""),
                    "teams": teams, "participants": participants, "event_id": str(ev.get("id") or ""),
                    "broadcast_networks": broadcast_networks(comp),
                    "status_detail": status.get("description", ""), "state": status.get("state", ""), "completed": bool(status.get("completed"))})
    return out


def merge_scoreboard_days(previous, observed, jobs, now):
    """A failed date must not erase good data or renew the freshness of stale data."""
    prior = previous.get("scoreboard_days") or {}
    days = {}
    result = {}
    stamps = {}
    for key, day in jobs:
        slot = key + "|" + day
        if slot in observed:
            record = {"fetched": now.isoformat(), "games": observed[slot]}
        else:
            record = prior.get(slot)
            # Migrate the old league cache without renewing its age.
            if record is None and "scoreboard_days" not in previous:
                stamp = (previous.get("league_fetched") or {}).get(key) or previous.get("fetched")
                games = [g for g in (previous.get("leagues") or {}).get(key,[])
                         if (parse_iso(g.get("start","")) or now).strftime("%Y%m%d")==day]
                record = {"fetched":stamp,"games":games} if stamp else None
        if not record:
            continue
        stamp = parse_iso(record.get("fetched") or "")
        if not stamp or not dt.timedelta(minutes=-5)<=now-stamp<=dt.timedelta(hours=ESPN_MAX_AGE_H):
            continue
        days[slot] = record
        stamps[key] = max(stamps.get(key,""),stamp.isoformat())
        result.setdefault(key,{})
        for g in record.get("games") or []:
            ident = (g.get("event_id") or g.get("name",""),g.get("start",""))
            old = result[key].get(ident)
            if old is None or old["_verified_at"] < stamp.isoformat():
                result[key][ident] = dict(g,_verified_at=stamp.isoformat())
    return {"fetched":now.isoformat(),"league_fetched":stamps,
            "scoreboard_days":days,"leagues":{k:list(v.values()) for k,v in result.items()}}


def refresh_espn(path: Path = ESPN_FILE) -> dict:
    """Refresh date-level ESPN snapshots; preserve bounded last-known evidence."""
    if os.getenv("EVENTS_OFFLINE") == "1":
        return load_json(path)
    now = utcnow()
    days = sorted({(now + dt.timedelta(hours=h)).strftime("%Y%m%d") for h in (-8, 0, 12, 24)})
    jobs = [(s,l,sp,lg,d) for s,l,sp,lg,_ in LEAGUES for d in days]
    observed = {}
    def one(job):
        s,l,sp,lg,d = job
        try:
            return sp+"|"+lg+"|"+d,_espn_one(s,l,d)
        except Exception:
            return sp+"|"+lg+"|"+d,None
    with ThreadPoolExecutor(max_workers=12) as pool:
        for slot, games in pool.map(one,jobs):
            if games is not None:
                observed[slot]=games
    data=merge_scoreboard_days(load_json(path),observed,[(sp+"|"+lg,d) for _,_,sp,lg,d in jobs],now)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,separators=(",",":"))+"\n",encoding="utf-8")
    tmp.replace(path)
    log(f"events: ESPN {sum(len(v) for v in data['leagues'].values())} games in {len(data['leagues'])} leagues ({len(observed)}/{len(jobs)} date requests)")
    return data

def load_json(path: Path) -> dict:
    try:
        data=json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except (OSError, ValueError):
        return {}

def guide_listings(data,now):
    built=parse_iso(data.get("built",""))
    if data.get("format")!=2 or not built or not (dt.timedelta(minutes=-5)<=now-built<=dt.timedelta(hours=GUIDE_MAX_AGE_H)):
        return {}
    return data.get("channels",{}) if isinstance(data.get("channels"),dict) else {}


# ------------------------------------------------------------------ matching

def _norm(text: str) -> str:
    return taxonomy.norm(text)

COLLEGE = {"College Football", "College Basketball", "Women's College Basketball", "College Baseball", "College Hockey"}
def _side_aliases(g, league):
    """Remove bare geographic aliases from old and new schedule formats.
    College school-only aliases may be used only with explicit compatible sport.
    """
    out = []
    participants = g.get("participants") or []
    rows = [p.get("aliases",[]) for p in participants] if participants else g.get("teams",[])
    for i, side in enumerate(rows):
        raw = [side] if isinstance(side,str) else side
        aliases = list(dict.fromkeys(_norm(a) for a in raw if len(_norm(a)) >= 3))
        if not aliases:
            continue
        full = aliases[0]
        location = _norm(participants[i].get("location","")) if participants else ""
        strong, school = [], []
        for a in aliases:
            # A leading substring is commonly a city/school, not the participant.
            # E.g. Detroit in Detroit Pistons and Boston in Boston Celtics.
            is_location = a != full and (a == location or full.startswith(a + " "))
            if is_location:
                if league in COLLEGE:
                    school.append(a)
                continue
            if len(a) < 4:
                continue  # short abbreviations are too collision-prone
            strong.append(a)
        if strong:
            for family in taxonomy.CONFIG.get("team_aliases",{}).get(g.get("_competition_key",""),[]):
                normalized=[_norm(a) for a in family]
                if any(a in strong for a in normalized):
                    strong=list(dict.fromkeys(strong+normalized))
            out.append((strong, school))
    return out

def _compatible_league(expected, actual):
    return not expected or expected == actual or {expected,actual} == {"NBA Cup","NBA"}

class Schedule:
    """Match canonical participants and competition, never shared city names."""
    def __init__(self, espn: dict):
        self.games = []
        self.nonteam = []
        self.fetched = parse_iso(espn.get("fetched",""))
        self.league_fetched=espn.get("league_fetched") or {}
        for key, games in (espn.get("leagues") or {}).items():
            if "|" not in key:
                continue
            sport, league = key.split("|",1)
            for g in games:
                stamp=parse_iso(g.get("_verified_at","")) or parse_iso(self.league_fetched.get(key,"")) or self.fetched
                g=dict(g,_verified_at=stamp.isoformat()) if stamp else g
                start = parse_iso(g.get("start",""))
                if not start:
                    continue
                sides = _side_aliases(dict(g,_competition_key=key), league)
                if len(sides) == 2:
                    self.games.append((sport,league,start,g,sides))
                else:
                    self.nonteam.append((sport,league,start,g))

    def fresh(self,g,now=None):
        stamp=parse_iso(g.get("_verified_at","")) or self.fetched
        return not stamp or dt.timedelta(minutes=-5)<=(now or utcnow())-stamp<=dt.timedelta(hours=ESPN_MAX_AGE_H)

    def prior_status(self,prior,now):
        start=parse_iso(prior.get("start",""))
        if not start or not prior.get("event_id"): return ""
        candidates=[]
        for sp,lg,t,g in [(a,b,c,d) for a,b,c,d,_ in self.games]+self.nonteam:
            if g.get("event_id")==prior["event_id"] and self.fresh(g,now) and abs((t-start).total_seconds())<=3600:
                candidates.append(g)
        return _event_status(candidates[0],start,now) if len(candidates)==1 else ""

    def match(self, text, near=None, sport="", league="", earliest=None, latest=None):
        if self.fetched and utcnow() - self.fetched > dt.timedelta(hours=ESPN_MAX_AGE_H):
            return None
        explicit = taxonomy.competition(text)
        if explicit:
            if sport and sport != explicit[0] or league and not _compatible_league(league,explicit[1]):
                return None
            sport, league = explicit[:2]
        sport = sport or taxonomy.sport_identity(text)
        padded = " " + _norm(text) + " "
        segments=re.split(r"\b(?:vs\.?|versus|v\.?|at)\s+|\s@\s",text, maxsplit=1, flags=re.I)
        halves=[" "+_norm(s)+" " for s in segments] if len(segments)==2 else []
        matches = []
        for sp,lg,start,g,sides in self.games:
            if not self.fresh(g):continue
            if sport and sp != sport or not _compatible_league(league,lg):
                continue
            if earliest and start < earliest or latest and start > latest:
                continue
            if near and abs((start-near).total_seconds()) > 3600:
                continue
            def side_score(side, segment):
                strong,school=side
                hits=[a for a in strong if " "+a+" " in segment]
                weak=[a for a in school if " "+a+" " in segment] if sport and lg in COLLEGE else []
                return max((2+len(a.split()) for a in hits),default=1 if weak else 0)
            if halves:
                pairs=[(side_score(sides[0],halves[i]),side_score(sides[1],halves[1-i])) for i in (0,1)]
                scores=max(pairs,key=lambda p:(min(p),sum(p)))
            else:
                # Without a separator, require distinct strong aliases; never reuse a shared nickname.
                left=[a for a in sides[0][0] if " "+a+" " in padded]
                right=[a for a in sides[1][0] if " "+a+" " in padded]
                pairs=[(2+len(a.split()),2+len(b.split())) for a in left for b in right if a!=b and a not in b and b not in a]
                scores=max(pairs,key=sum,default=(0,0))
            if not all(scores):
                continue
            if min(scores)==1 and not sport:
                continue
            matches.append((sum(scores), -abs((start-(near or start)).total_seconds()), sp,lg,start,g))
        if not matches and explicit and not MATCHUP_RE.search(text):
            # Non-team events require a named competition AND a specific scheduled
            # event title, rather than a generic "Formula 1" or "PGA Tour" label.
            key = _norm(text)
            for sp,lg,start,g in self.nonteam:
                if not self.fresh(g):continue
                if sp != sport or not _compatible_league(league,lg):
                    continue
                if earliest and start < earliest or latest and start > latest:
                    continue
                if near and abs((start-near).total_seconds()) > 3600:
                    continue
                title = _norm(g.get("name",""))
                if len(title.split()) >= 3 and (" "+title+" " in " "+key+" " or key == title):
                    matches.append((8,-abs((start-(near or start)).total_seconds()),sp,lg,start,g))
        if not matches:
            return None
        matches.sort(key=lambda x:(x[0],x[1]), reverse=True)
        # Different competitions or event identities cannot win on iteration order.
        first = matches[0]
        other = [m for m in matches[1:] if (m[2],m[3],m[4],m[5].get("event_id") or m[5].get("name")) !=
                 (first[2],first[3],first[4],first[5].get("event_id") or first[5].get("name"))]
        if other and (other[0][0] >= first[0] or (not sport and other[0][2] != first[2])):
            return None
        _,_,sp,lg,start,g = first
        if league == "NBA Cup" and lg == "NBA":
            lg = league
        return sp,lg,start,g

def league_from_text(text: str):
    comp = taxonomy.competition(text)
    return comp[:2] if comp else None

def sport_from_text(text: str) -> str:
    return taxonomy.sport_identity(text)

def label(sport: str, league: str) -> str:
    if sport and league:
        return f"Live: {sport} - {league}"
    if sport:
        return f"Live: {sport}"
    return "Live: Events"


NOT_LIVE_RE = re.compile(
    r"\b(replay|re-?airs?|rerun|encore|classics?|vintage|archives?|film|films|highlights?|recap|preview|"
    r"pregame|postgame|countdown|best of|top \d+|analysis|this week|tonight|daily|show|games of the night|"
    r"spotlight|unbuttoned|uncut|story|stories|history|legends|greatest|rewind|documentary|"
    r"no commentary|the ultimate fighter|world finals|full fights?|full games?|full match(es)?|"
    r"fight library|vault|retro|throwback|flashback|marathon)\b", re.I)
SPORTY_CAT_RE = re.compile(r"sport|football|basketball|baseball|hockey|soccer|golf|tennis|racing|mma|"
                           r"boxing|wrestl|rugby|cricket|volleyball|rodeo|lacrosse|softball", re.I)


NEXT_RE = re.compile(r"\b(?:next game|next match|next event|upcoming|starts in|coming soon)\b",re.I)
NONTEAM_EVENT_RE = re.compile(r"\b(?:grand prix|qualifying|race|tournament|championship|finals?|fight night|main card|prelims|open|round \d+|stage \d+|heat \d+|meet)\b",re.I)
STATUS_BAD = re.compile(r"cancel|postpon|suspend|abandon|forfeit",re.I)
def is_live_listing(title: str, cats: list[str], live_flag: bool, channel: str) -> bool:
    if NOT_LIVE_RE.search(title) or NEXT_RE.search(title) or past_year(title, utcnow()):
        return False
    sporty = any(SPORTY_CAT_RE.search(c) for c in cats)
    event = MATCHUP_RE.search(title) or (taxonomy.competition(title) and NONTEAM_EVENT_RE.search(title))
    return bool(live_flag and sporty and event)

def _explicit_time(text, now, dated_only=False):
    return event_time.explicit_time(text, now, dated_only=dated_only)

def central_label(text, reference=None, trusted=False):
    return event_time.normalize(text, reference or utcnow(), trusted=trusted)[0]

def _event_status(g, start, now):
    if STATUS_BAD.search(g.get("status_detail","")):
        return "canceled"
    if g.get("completed") or g.get("state") == "post":
        return "completed"
    if re.search(r"\bdelay",g.get("status_detail",""),re.I):
        return "delayed"
    if g.get("state") == "in":
        return "in_progress"
    if g.get("state") == "pre":
        return "upcoming" if start > now else "delayed"
    return "unverified"

def _result(sp,lg,start,stop,title,status,confidence,method,g=None):
    return {"label":label(sp,lg),"start":start.isoformat(),"stop":stop.isoformat() if stop else "",
            "title":central_label(title,start,True),"status":status,"confidence":confidence,"method":method,
            "event_id":(g or {}).get("event_id",""),"broadcast_networks":(g or {}).get("broadcast_networks",[]),"verified":True}

def find_event(name: str, listings: list, sched: Schedule, now: dt.datetime, source_group="") -> dict | None:
    horizon = now + dt.timedelta(hours=LEAD_HOURS)
    earliest = now - dt.timedelta(hours=MAX_EVENT_HOURS)
    found = []
    channel_comp = taxonomy.competition(name)
    source_comp = taxonomy.competition(source_group)
    if channel_comp and source_comp and not _compatible_league(channel_comp[1],source_comp[1]):
        return None
    channel_comp = channel_comp or source_comp
    sport_hint = channel_comp[0] if channel_comp else sport_from_text(name)
    league_hint = channel_comp[1] if channel_comp else ""
    named_time = _explicit_time(name,now)
    # Dedicated event feeds may be promoted on exact schedule corroboration.
    if not NOT_LIVE_RE.search(name) and not past_year(name,now) and (taxonomy.is_event_name(name) or MATCHUP_RE.search(name) or (channel_comp and NONTEAM_EVENT_RE.search(name))):
        g = sched.match(name,named_time,sport_hint,league_hint,earliest,horizon)
        # Provider group labels can be wrong (e.g. NCAA football in NFL).
        # A unique independent match may override a group-only NFL hint,
        # never a conflicting explicit competition in the event name.
        if not g and not taxonomy.competition(name) and source_comp and source_comp[:2]==("Football","NFL"):
            g = sched.match(name,named_time,"Football","College Football",earliest,horizon)
        if g:
            status = _event_status(g[3],g[2],now)
            if status in ("upcoming","in_progress","delayed") and g[2]<=horizon:
                found.append(_result(g[0],g[1],g[2],None,g[3].get("name") or name,status,98,"schedule + event feed",g[3]))
    for start_s,stop_s,title,cats,live_flag in listings or []:
        start,stop = parse_iso(start_s),parse_iso(stop_s)
        programme_start = start
        if not start or start>horizon or (stop and stop<=now) or (not stop and start<earliest):
            continue
        if NOT_LIVE_RE.search(title) or past_year(title,now):
            continue
        title_comp = taxonomy.competition(title)
        title_sport = title_comp[0] if title_comp else sport_from_text(" ".join([title]+cats))
        # Competition-specific channel name constrains sport, but multi-league
        # networks such as ESPN/Golazo may legitimately carry different leagues.
        if sport_hint and title_sport and sport_hint != title_sport:
            continue
        sp = title_sport or sport_hint
        lg = title_comp[1] if title_comp else league_hint
        if title_comp and league_hint and is_event_feed(name) and not _compatible_league(league_hint,lg):
            continue
        next_game = NEXT_RE.search(title)
        if next_game:
            if not is_event_feed(name):
                continue
            embedded = _explicit_time(title,now,dated_only=True)
            if not embedded or not (earliest<=embedded<=horizon):
                continue
            start,stop = embedded,None
        g = sched.match(title,start,sp,lg,earliest,horizon)
        if g:
            status = _event_status(g[3],g[2],now)
            if status not in ("upcoming","in_progress","delayed"):
                continue  # completed, canceled or ambiguous cannot fall through
            item = _result(g[0],g[1],g[2],stop,title,status,98,"schedule + guide",g[3])
            if not next_game:
                item.update(programme_start=programme_start.isoformat(), programme_title=title)
            found.append(item)
        elif not next_game and is_live_listing(title,cats,live_flag,name) and sp:
            # If a recognized matchup has a conflicting scheduled time, abstain.
            contradictory = sched.match(title,None,sp,lg,earliest,horizon)
            if contradictory:
                continue
            # Explicit live indicator in a verified guide, with a compatible sport.
            # Unsupported leagues may be classified but never invented from cities.
            if not stop:
                continue
            status = "in_progress" if start<=now<stop else "upcoming"
            item = _result(sp,lg,start,stop,title,status,95,"verified live guide")
            item.update(programme_start=programme_start.isoformat(), programme_title=title)
            found.append(item)
    if not found:
        return None
    # A currently airing event outranks future events, then earliest upcoming.
    found.sort(key=lambda x:(0 if x["status"]=="in_progress" else 1,
                             parse_iso(x["start"]),-x["confidence"],not bool(x.get("programme_start"))))
    return found[0]

def completed_match(name, sched, now, source_group=""):
    if NOT_LIVE_RE.search(name) or not is_event_feed(name):
        return None
    comp = taxonomy.competition(name) or taxonomy.competition(source_group)
    sport,league = comp[:2] if comp else (sport_from_text(name),"")
    match = sched.match(name,_explicit_time(name,now),sport,league,
                        now-dt.timedelta(hours=MAX_EVENT_HOURS),now)
    if not match and not taxonomy.competition(name) and (sport,league)==("Football","NFL"):
        match=sched.match(name,_explicit_time(name,now),"Football","College Football",now-dt.timedelta(hours=MAX_EVENT_HOURS),now)
    return match if match and _event_status(match[3],match[2],now)=="completed" else None


YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20\d\d)(?!\d)")


def past_year(title: str, now: dt.datetime) -> bool:
    """Title names a season or event year before the current one ('2013 ACC ...')."""
    return any(int(y) < now.year - 1 for y in YEAR_RE.findall(title)) or bool(re.search(r"\b(?:19[5-9]\d|20\d\d)\s+(?:classic|archive|replay)\b", title, re.I))


REPLAY_RE = re.compile(r"\b(replay|re-?airs?|rerun|encore|classics?|vintage|archives?|full fights?|full games?|full match(es)?|vault|throwback|flashback|rewind)\b",re.I)

def replay_now(name: str,listings: list,sched: Schedule,now: dt.datetime) -> str:
    for start_s,stop_s,title,cats,live_flag in listings or []:
        start,stop = parse_iso(start_s),parse_iso(stop_s)
        if not start or start>now or (stop and stop<=now) or (not stop and now-start>dt.timedelta(hours=3)):
            continue
        if classify_listing(title,cats,live_flag,start,name,sched,now)=="replay":
            return title
    return ""

def classify_listing(title: str,cats: list[str],live_flag: bool,start: dt.datetime,
                     channel: str,sched: Schedule,now: dt.datetime) -> str:
    text = " ".join([title]+cats)
    sporty = any(SPORTY_CAT_RE.search(c) for c in cats) or taxonomy.competition(text) or sport_from_text(text)
    if not sporty or NEXT_RE.search(title):
        return ""
    if REPLAY_RE.search(title) or past_year(title,now):
        return "replay"
    if NOT_LIVE_RE.search(title):
        return ""
    g = sched.match(title,start,sport_from_text(text))
    if g:
        status = _event_status(g[3],g[2],now)
        if status == "completed":
            # A completed game that is still within the original broadcast window
            # is not proof of a replay. Explicit rebroadcast evidence is required.
            return "replay" if start > g[2]+dt.timedelta(hours=MAX_EVENT_HOURS) else ""
        return "live" if status in ("upcoming","in_progress","delayed") else ""
    if is_live_listing(title,cats,live_flag,channel):
        return "live"
    return ""  # absence from ESPN never proves replay

def time_tag(start_iso: str) -> str:
    t = parse_iso(start_iso)
    if not t:
        return ""
    local = t.astimezone(CT)
    return event_time.time_label(t)


def is_event_feed(name: str) -> bool:
    return bool(NOT_24_7_RE.search(name) or taxonomy.is_event_name(name) or re.match(r"^\s*(NFL|NBA|NHL|MLB|MLS|WNBA)\s*:\s*[^:]+", name, re.I))
