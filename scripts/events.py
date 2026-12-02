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
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LEAD_HOURS = float(os.getenv("LIVE_LEAD_HOURS", "12"))
KEEP_DAYS = float(os.getenv("LIVE_KEEP_DAYS", "3"))
START_GRACE_MIN = float(os.getenv("LIVE_START_GRACE_MIN", "45"))
MAX_EVENT_HOURS = float(os.getenv("LIVE_MAX_EVENT_HOURS", "8"))  # safety cap without an end time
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
CT = None
try:
    from zoneinfo import ZoneInfo
    CT = ZoneInfo("America/Chicago")
except Exception:
    CT = dt.timezone(dt.timedelta(hours=-6))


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

def _espn_one(sport: str, league: str, day: str) -> list[dict]:
    url = ESPN_URL.format(sport=sport, league=league, day=day)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    out = []
    for ev in data.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        teams = []  # one list of names per competitor
        for c in comp.get("competitors", []):
            t = c.get("team") or c.get("athlete") or {}
            names = []
            for k in ("displayName", "shortDisplayName", "name", "location"):
                v = (t.get(k) or "").strip()
                if v and len(v) >= 4 and v not in names:
                    names.append(v)
            if names:
                teams.append(names)
        status = ((ev.get("status") or {}).get("type") or {})
        out.append({"start": ev.get("date", ""), "name": ev.get("name", ""), "short": ev.get("shortName", ""),
                    "teams": teams, "state": status.get("state", ""), "completed": bool(status.get("completed"))})
    return out


def refresh_espn(path: Path = ESPN_FILE) -> dict:
    """Download today's and tomorrow's schedules. Keeps the old file on failure."""
    if os.getenv("EVENTS_OFFLINE") == "1":  # self-test: no network
        return load_json(path)
    now = utcnow()
    days = sorted({(now + dt.timedelta(hours=h)).strftime("%Y%m%d") for h in (-6, 0, 12, 24)})
    jobs = [(s, l, sp, lg, d) for s, l, sp, lg, _ in LEAGUES for d in days]
    result: dict[str, list] = {}
    ok = 0

    def one(job):
        s, l, sp, lg, d = job
        try:
            return job, _espn_one(s, l, d)
        except Exception as err:  # one league failing is fine
            return job, err

    with ThreadPoolExecutor(max_workers=12) as pool:
        for (s, l, sp, lg, d), res in pool.map(one, jobs):
            if isinstance(res, Exception):
                continue
            ok += 1
            key = f"{sp}|{lg}"
            seen = {e["name"] + e["start"] for e in result.get(key, [])}
            result.setdefault(key, []).extend(e for e in res if e["name"] + e["start"] not in seen)
    if ok == 0:
        log("events: ESPN schedules unreachable; using the last saved copy")
        return load_json(path)
    data = {"fetched": now.isoformat(), "leagues": result}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
    log(f"events: ESPN {sum(len(v) for v in result.values())} games in {len(result)} leagues "
        f"({ok}/{len(jobs)} feeds)")
    return data


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ matching

def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.casefold()).split())


class Schedule:
    """ESPN games indexed for matching titles like 'Pacers at Cavaliers'."""

    def __init__(self, espn: dict):
        self.games = []
        for key, games in (espn.get("leagues") or {}).items():
            sport, league = key.split("|", 1)
            for g in games:
                start = parse_iso(g.get("start", ""))
                if not start:
                    continue
                teams = []
                for side in g.get("teams", []):
                    side = [side] if isinstance(side, str) else side
                    names = [_norm(t) for t in side if len(_norm(t)) >= 4]
                    if names:
                        teams.append(names)
                if len(teams) == 2:  # team games only; golf/racing fields are not matchups
                    self.games.append((sport, league, start, g, teams))

    def match(self, text: str, near: dt.datetime | None = None) -> tuple[str, str, dt.datetime, dict] | None:
        t = _norm(text)
        best = None
        padded = f" {t} "
        for sport, league, start, g, teams in self.games:
            # Both sides must be named: "Pacers at Cavaliers", "Utah vs TCU".
            if not all(any(f" {n} " in padded for n in side) for side in teams):
                continue
            if near and abs((start - near).total_seconds()) > 3600:
                continue
            score = -abs((start - (near or start)).total_seconds())
            if best is None or score > best[0]:
                best = (score, (sport, league, start, g))
        return best[1] if best else None


def league_from_text(text: str) -> tuple[str, str] | None:
    for rx, sport, league in LEAGUE_RES:
        if rx.search(text):
            return sport, league
    return None


def sport_from_text(text: str) -> str:
    for sport, rx in SPORT_RES:
        if rx.search(text):
            return sport
    return ""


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


def is_live_listing(title: str, cats: list[str], live_flag: bool, channel: str) -> bool:
    """Without an ESPN match: the guide must flag it live, it must name a
    matchup, carry a sports genre, and show no replay/archive marker."""
    if NOT_LIVE_RE.search(title) or past_year(title, utcnow()):
        return False
    sporty = any(SPORTY_CAT_RE.search(c) for c in cats)
    return live_flag and sporty and bool(MATCHUP_RE.search(title))


def find_event(name: str, listings: list, sched: Schedule, now: dt.datetime) -> dict | None:
    """The live event a channel carries now or within LEAD_HOURS, if any.
    listings: [[start_iso, stop_iso, title, [categories], live_flag], ...] from the guide."""
    horizon = now + dt.timedelta(hours=LEAD_HOURS)
    # 1. The channel name itself announces a game.
    if MATCHUP_RE.search(name):
        g = sched.match(name, now)
        if g and g[2] <= horizon and not g[3].get("completed") \
                and now - g[2] < dt.timedelta(hours=MAX_EVENT_HOURS):
            return {"label": label(g[0], g[1]), "start": g[2].isoformat(), "stop": "",
                    "title": g[3].get("short") or g[3].get("name") or ""}

    # 2. Guide listings.
    for start_s, stop_s, title, cats, live_flag in listings or []:
        start, stop = parse_iso(start_s), parse_iso(stop_s)
        if not start or start > horizon:
            continue
        if stop and stop <= now:
            continue
        if not stop and now - start > dt.timedelta(hours=MAX_EVENT_HOURS):
            continue
        if NOT_LIVE_RE.search(title) or past_year(title, now):
            continue
        g = sched.match(title, start)
        if g and not g[3].get("completed"):
            sport, league = g[0], g[1]
        elif is_live_listing(title, cats, live_flag, name):
            lg = league_from_text(f"{title} {' '.join(cats)} {name}")
            sport, league = lg if lg else (sport_from_text(f"{title} {' '.join(cats)} {name}"), "")
            if not sport:
                continue  # cannot name the sport: leave the channel where it is
        else:
            continue
        return {"label": label(sport, league), "start": start.isoformat(),
                "stop": stop.isoformat() if stop else "", "title": title}
    return None


YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20\d\d)(?!\d)")


def past_year(title: str, now: dt.datetime) -> bool:
    """Title names a season or event year before the current one ('2013 ACC ...')."""
    return any(int(y) < now.year for y in YEAR_RE.findall(title))


def replay_now(name: str, listings: list, sched: Schedule, now: dt.datetime) -> str:
    """Title of a past game or event airing on the channel right now ('' if none).
    A sports matchup or dated sports event counts as a replay when ESPN does not
    show it as a game happening now, or the listing has a replay/classic/year marker."""
    for start_s, stop_s, title, cats, live_flag in listings or []:
        start, stop = parse_iso(start_s), parse_iso(stop_s)
        if not start or start > now or (stop and stop <= now) or \
                (not stop and now - start > dt.timedelta(hours=3)):
            continue
        text = f"{title} {' '.join(cats)}"
        sporty = any(SPORTY_CAT_RE.search(c) for c in cats) or league_from_text(text) or sport_from_text(text)
        if not sporty:
            continue
        matchup = bool(MATCHUP_RE.search(title))
        dated = past_year(title, now)
        marked = bool(re.search(r"\b(replay|re-?airs?|rerun|encore|classics?|vintage|archives?|"
                                r"rewind|greatest|legends|full fights?|full games?|full match(es)?|vault|throwback|flashback)\b", title, re.I))
        if not (matchup or dated or marked):
            continue
        g = sched.match(title, start)
        if g and not g[3].get("completed") and (g[3].get("state") in ("in", "pre")):
            continue  # a real game happening now: handled as live
        return title
    return ""


def classify_listing(title: str, cats: list[str], live_flag: bool, start: dt.datetime,
                     channel: str, sched: Schedule, now: dt.datetime) -> str:
    """'live', 'replay' or '' for one guide listing (used to tag guide titles)."""
    text = f"{title} {' '.join(cats)}"
    sporty = any(SPORTY_CAT_RE.search(c) for c in cats) or league_from_text(text) or sport_from_text(text)
    if not sporty:
        return ""
    if NOT_LIVE_RE.search(title) and re.search(r"\b(replay|re-?airs?|rerun|encore|classics?|vintage|"
                                               r"archives?|full fights?|full games?|full match(es)?|vault|"
                                               r"throwback|flashback|rewind)\b", title, re.I):
        return "replay"
    if past_year(title, now):
        return "replay"
    matchup = bool(MATCHUP_RE.search(title))
    g = sched.match(title, start) if matchup else None
    if g:
        return "replay" if g[3].get("completed") and g[2] < now - dt.timedelta(hours=MAX_EVENT_HOURS) \
            else "live"
    if is_live_listing(title, cats, live_flag, channel):
        return "live"
    # A matchup inside the window ESPN covers that matches no scheduled game.
    if matchup and sched.games and now - dt.timedelta(hours=6) <= start <= now + dt.timedelta(hours=24):
        return "replay"
    return ""


def time_tag(start_iso: str) -> str:
    t = parse_iso(start_iso)
    if not t:
        return ""
    local = t.astimezone(CT)
    return local.strftime("%-I:%M %p CT")


def is_event_feed(name: str) -> bool:
    return bool(NOT_24_7_RE.search(name))
