#!/usr/bin/env python3
"""Offline self-test. Runs at the start of every sync; if any check fails,
the run stops before anything is published, so a broken edit can never
replace a working playlist or guide. Takes about a second, no network."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402
import guide  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        failures.append(f"{name} {detail}".strip())


def test_playlist_parsing() -> None:
    text = ('﻿#EXTM3U x-tvg-url="http://e/a.xml"\r\n'
            '#EXTINF:-1 tvg-id="x" group-title="News",Name, with comma\r\n'
            '#EXTVLCOPT:http-referrer=https://r/\r\nhttp://s/1\r\n'
            '#EXTINF:-1,No attrs\nhttp://s/2|referer=https://k/&user-agent=UA\n')
    entries = run.parse(run.decode(text.encode("utf-8")))
    check("parse count", len(entries) == 2, str(len(entries)))
    check("name with comma", entries[0].name == "Name, with comma", entries[0].name)
    check("group kept", entries[0].attr("group-title") == "News")
    check("vlc referrer", entries[0].headers().get("Referer") == "https://r/")
    h = entries[1].headers()
    check("kodi headers", h.get("Referer") == "https://k/" and h.get("User-Agent") == "UA", str(h))
    run.tag_source(entries[1], "Lbl")
    check("source tag", entries[1].attr("source") == "Lbl" and entries[1].name == "No attrs", entries[1].extinf)
    run.set_attr(entries[1], "tvg-id", "ch.1")
    run.set_attr(entries[0], "tvg-id", "ch.2")
    check("set_attr add", entries[1].attr("tvg-id") == "ch.1", entries[1].extinf)
    check("set_attr replace", entries[0].attr("tvg-id") == "ch.2" and entries[0].name == "Name, with comma")
    check("stable id", run.stable_id("http://s/1") == run.stable_id("http://s/1")
          and run.stable_id("http://s/1") != run.stable_id("http://s/2"))


def test_sources_file() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "p.txt"
        p.write_text("# c\nA | http://a\nEPG X | http://g\nbad\nA | http://a\nB|http://b\n"
                     "BLOCK | bad.example\nBLOCK | http://1.2.3.4:8080/x\n# BLOCK | off.example\n", encoding="utf-8")
        old = run.SOURCES_FILE
        run.SOURCES_FILE = p
        try:
            check("playlists", run.read_sources() == [("A", "http://a"), ("B", "http://b")], str(run.read_sources()))
            check("epg lines", guide.read_epg_lines() == [("EPG X", "http://g")], str(guide.read_epg_lines()))
            hosts = run.read_blocked_hosts()
            check("block lines", hosts == ["bad.example", "1.2.3.4"], str(hosts))
            check("block match", run.is_blocked("https://cdn.bad.example/a.m3u8", hosts)
                  and run.is_blocked("http://1.2.3.4:8080/s", hosts)
                  and not run.is_blocked("https://notbad.example/a", hosts)
                  and not run.is_blocked("https://off.example/a", hosts))
            check("429 is not a verdict", run.is_throttled(run.UNKNOWN, "HTTP 429")
                  and not run.is_throttled(run.UNKNOWN, "HTTP 403")
                  and not run.is_throttled(run.DEAD, "HTTP 429"))
        finally:
            run.SOURCES_FILE = old


def test_messy_sources_file() -> None:
    """Hand edits on github.com or in other editors must still parse."""
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "p.txt"
        p.write_bytes("\ufeffA\t|  raw.example.com/a.m3u   # my note\r\n"
                      "Blockbuster | https://bb.example/x.m3u\r\n"
                      "  Blocked Hosts |  https://Bad.Example:8080/live \r\n"
                      "EPG X | https://g/x.xml.gz\r\nEPG X | https://g/x.xml.gz\r\n"
                      "only words\r\nC | \r\nD | sources/mine.m3u\r\n".encode("utf-8"))
        old = run.SOURCES_FILE
        run.SOURCES_FILE = p
        try:
            src = run.read_sources()
            check("messy playlists", src == [("A", "https://raw.example.com/a.m3u"),
                                             ("Blockbuster", "https://bb.example/x.m3u"),
                                             ("D", "sources/mine.m3u")], str(src))
            check("messy block", run.read_blocked_hosts() == ["bad.example"], str(run.read_blocked_hosts()))
            check("messy epg", guide.read_epg_lines() == [("EPG X", "https://g/x.xml.gz")],
                  str(guide.read_epg_lines()))
        finally:
            run.SOURCES_FILE = old
    with tempfile.TemporaryDirectory() as tmp:
        old = run.SOURCES_FILE
        run.SOURCES_FILE = Path(tmp) / "missing.txt"
        try:
            check("missing file", run.read_sources() == [] and run.read_blocked_hosts() == [])
        finally:
            run.SOURCES_FILE = old


def test_health_rules() -> None:
    saved = (run.NEW_CLEAN, run.MAX_FAILS)
    run.NEW_CLEAN, run.MAX_FAILS = 3, 1  # test the logic, not the user's settings
    try:
        _health_cases()
    finally:
        run.NEW_CLEAN, run.MAX_FAILS = saved


def _health_cases() -> None:
    cases = {"": False, "P": True, "F": False, "PF": False, "PPP": True, "PPF": True,
             "PPFPPF": False, "PFPFPF": False, "FPPPPP": True, "FFPPPP": False}
    for hist, want in cases.items():
        check(f"is_good({hist!r})", run.is_good(hist) == want)
    check("strict unknown fails", run.is_failure(run.UNKNOWN) == run.STRICT)  # follows the setting
    check("dead fails", run.is_failure(run.DEAD))


def test_matching() -> None:
    chans = {
        "ESPN.HD.us2": guide.GuideChannel("ESPN.HD.us2", ["ESPN HD"], ""),
        "A.and.E.HD.East.us2": guide.GuideChannel("A.and.E.HD.East.us2", ["A&E HD East"], ""),
        "A.and.E.HD.Pacific.us2": guide.GuideChannel("A.and.E.HD.Pacific.us2", ["A&E HD Pacific"], ""),
        "FS1.Fox.Sports.1.HD.us2": guide.GuideChannel("FS1.Fox.Sports.1.HD.us2", ["FS1 Fox Sports 1 HD"], ""),
        "Fox.News.Channel.HD.us2": guide.GuideChannel("Fox.News.Channel.HD.us2", ["Fox News Channel HD"], ""),
        "KTRK-DT.us_locals1": guide.GuideChannel("KTRK-DT.us_locals1", ["KTRK-DT"], ""),
        "KRGV-DT.us_locals1": guide.GuideChannel("KRGV-DT.us_locals1", ["KRGV-DT"], ""),
        "5421f71da6af422839419cb3": guide.GuideChannel("5421f71da6af422839419cb3", ["Pluto Totally Different"], ""),
        "6a16-66635fc0ca7b22f4c3a2d743": guide.GuideChannel("6a16-66635fc0ca7b22f4c3a2d743", ["CW Forever"], ""),
    }
    saved = (guide.USE_CALLSIGN, guide.FUZZY_CUTOFF)
    guide.USE_CALLSIGN, guide.FUZZY_CUTOFF = True, 0.97  # test balanced matching logic
    try:
        _match_cases(chans)
    finally:
        guide.USE_CALLSIGN, guide.FUZZY_CUTOFF = saved


def _match_cases(chans: dict) -> None:
    idx = guide.Index(chans)
    want = {
        ("ESPN.us", "ESPN (1080p)"): "ESPN.HD.us2",
        ("", "A&E"): None,
        ("", "A&E East"): "A.and.E.HD.East.us2",
        ("", "A&E West"): "A.and.E.HD.Pacific.us2",
        ("", "FOX Sports 1"): "FS1.Fox.Sports.1.HD.us2",
        ("", "Fox News Channel"): "Fox.News.Channel.HD.us2",
        ("ABC.us@KTRKTV", "ABC KTRK-TV (1080p)"): "KTRK-DT.us_locals1",
        ("KRGV2.us", "KRGV-TV 5.2 (720p)"): None,      # sub-channel: different programming
        ("", "Fox Weather"): None,                     # must not fuzzy-match Fox News
        ("", "Hits Radio 24/7"): None,
    }
    for (tvg, name), cid in want.items():
        got = idx.match(tvg, name)
        check(f"match {name!r}", (got[0] if got else None) == cid, f"got {got}")
    by_url = {
        "https://jmp2.uk/plu-5421f71da6af422839419cb3.m3u8": "5421f71da6af422839419cb3",
        "http://x.pluto.tv/stitch/hls/channel/5421f71da6af422839419cb3/master.m3u8?a=1": "5421f71da6af422839419cb3",
        "https://jmp2.uk/plex-66635fc0ca7b22f4c3a2d743.m3u8": "6a16-66635fc0ca7b22f4c3a2d743",
        "https://jmp2.uk/plu-000000000000000000000000.m3u8": None,
    }
    for url, cid in by_url.items():
        got = guide.Index(chans,guide.provider_namespace(url)).match("pftv.123", "Some Other Name", url)
        check(f"stream id {url[-40:]!r}", (got[0] if got else None) == cid, f"got {got}")


def test_guide_build() -> None:
    now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    rows = []
    for i in range(6):
        s, e = now + dt.timedelta(hours=i - 2), now + dt.timedelta(hours=i - 1)
        rows.append(f'<programme start="{s:%Y%m%d%H%M%S} +0000" stop="{e:%Y%m%d%H%M%S} +0000" '
                    f'channel="ESPN.HD.us2"><title>Show {i}</title></programme>')
    # Listings before the channel element: some guides mix them.
    xml = ('<?xml version="1.0"?><tv>' + rows[0]
           + '<channel id="ESPN.HD.us2"><display-name>ESPN HD</display-name><icon src="http://i/e.png"/></channel>'
           + "".join(rows[1:]) + "</tv>")
    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.getcwd()
        os.chdir(tmp)
        saved = (run.SOURCES_FILE, guide.GUIDE_OUTPUT, guide.MAP_FILE, guide.META_FILE)
        try:
            Path("g.xml.gz").write_bytes(gzip.compress(xml.encode()))
            Path("p.txt").write_text("EPG T | g.xml.gz\n", encoding="utf-8")
            run.SOURCES_FILE = Path("p.txt")
            guide.GUIDE_OUTPUT, guide.MAP_FILE, guide.META_FILE = Path("o.xml.gz"), Path("m.json"), Path("meta.json")
            prep = {"sources": [["S", "x"]], "source_epg": {},
                    "entries": [[0, '#EXTINF:-1,ESPN', "http://s/espn", []],
                                [0, '#EXTINF:-1,Music Box', "http://s/music", []]]}
            real_root = run.REPO_ROOT
            run.REPO_ROOT = Path(tmp)
            try:
                methods = guide.build(prep, guide.read_epg_lines())
            finally:
                run.REPO_ROOT = real_root
            check("guide methods", methods.get("EPG T (name)") == 1 and methods.get("generic guide") == 1, str(methods))
            root = ET.fromstring(gzip.decompress(Path("o.xml.gz").read_bytes()))
            ids = {c.get("id") for c in root.findall("channel")}
            check("guide ids are stable", ids == {run.stable_id("http://s/espn"), run.stable_id("http://s/music")})
            by: dict[str, list] = {}
            for p in root.findall("programme"):
                by.setdefault(p.get("channel"), []).append((p.get("start")[:14], p.get("stop")[:14]))
            for cid, spans in by.items():
                spans.sort()
                gaps = [1 for a, b in zip(spans, spans[1:]) if b[0] != a[1]]
                check(f"no gaps {cid}", not gaps, str(len(gaps)))
                hours = (dt.datetime.strptime(spans[-1][1], "%Y%m%d%H%M%S")
                         - dt.datetime.strptime(spans[0][0], "%Y%m%d%H%M%S")).total_seconds() / 3600
                check(f"covers window {cid}", hours >= guide.GUIDE_DAYS * 24, f"{hours:.0f}h")
            logo = json.loads(Path("m.json").read_text())
            check("logo map", logo.get("http://s/espn", {}).get("logo") == "http://i/e.png", str(logo))
        finally:
            run.SOURCES_FILE, guide.GUIDE_OUTPUT, guide.MAP_FILE, guide.META_FILE = saved
            os.chdir(cwd)


def test_lineup() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        saved = run.LINEUP_FILE
        run.LINEUP_FILE = Path(tmp) / "lineup.txt"
        try:
            mine = ["# my note", "California | Legislative    (51 channels, 40 playing)",
                    "Texas | General | KRGV-TV 5.2 (720p)    [BAD: slow]", "* | Religious", "Georgia | *"]
            run.LINEUP_FILE.write_text("junk header\n[EXCLUDED]\n\n" + "\n".join(mine)
                                       + "\n\n[INCLUDED]\nold | stuff\n", encoding="utf-8")
            rules = run.read_exclusions()
            check("rule count", len(rules) == 4, str(rules))
            ex = run.is_excluded
            check("group rule (count suffix ignored)", ex(rules, "California", "Legislative", "X"))
            check("group rule case-insensitive", ex(rules, "california", "LEGISLATIVE", "x"))
            check("channel rule", ex(rules, "Texas", "General", "KRGV-TV 5.2 (720p)"))
            check("channel rule leaves siblings", not ex(rules, "Texas", "General", "Other"))
            check("wildcard group everywhere", ex(rules, "Florida", "Religious", "x"))
            check("wildcard whole playlist", ex(rules, "Georgia", "Anything", "y"))
            check("not excluded", not ex(rules, "Florida", "General", "z"))
            run.LINEUP_FILE.write_bytes("\ufeff[EXCLUDED]\r\nCalifornia  |  Culture\r\n[INCLUDED]\r\n".encode("utf-8"))
            check("BOM and CRLF lineup", ex(run.read_exclusions(), "California", "Culture", "x"),
                  str(run.read_exclusions()))
            run.LINEUP_FILE.write_text("junk header\n[EXCLUDED]\n\n" + "\n".join(mine)
                                       + "\n\n[INCLUDED]\nold | stuff\n", encoding="utf-8")
            check("copied OK-warning tag ignored", run.STATUS_RE.sub("", "X | Y | Z    [OK: last check frozen]") == "X | Y | Z")
            check("combined group part", ex(rules, "Florida", "General;Religious", "z"))
            run.write_lineup([["Florida", "General", 1, [["A", "OK"], ["B", "BAD: dead"]]]])
            text = run.LINEUP_FILE.read_text(encoding="utf-8")
            check("EXCLUDED kept verbatim", "\n".join(mine) in text, text[:400])
            check("INCLUDED rewritten", "old | stuff" not in text
                  and "Florida | General    (2 channels, 1 playing)" in text
                  and "    Florida | General | B    [BAD: dead]" in text
                  and "    Florida | General | A    [OK]" in text)
            check("rules survive rewrite", len(run.read_exclusions()) == 4)
            run.write_lineup({"groups": [["F", "News", 2, [["A", "OK"], ["A", "OK"]]]],
                              "summary": ["Last sync: test", "ON   F: 2 listed, 2 playing"]})
            text = run.LINEUP_FILE.read_text(encoding="utf-8")
            check("summary + every copy listed", "# Last sync: test" in text
                  and text.count("    F | News | A    [OK]") == 2
                  and "F | News    (2 channels, 2 playing)" in text
                  and "\n".join(mine) in text, text[:600])
            check("summary lines are not rules", len(run.read_exclusions()) == 4)
            run.LINEUP_FILE.unlink()
            check("no file, no rules", run.read_exclusions() == [])
            run.write_lineup([])
            check("fresh file has sections", "[EXCLUDED]" in run.LINEUP_FILE.read_text()
                  and "[INCLUDED]" in run.LINEUP_FILE.read_text())
        finally:
            run.LINEUP_FILE = saved


def test_categories() -> None:
    import categories as c
    want = {
        ("ABC 7 Denver CO (KMGH) (720p)", ""): "Local Stations",
        ("KGW 8 News Portland", "News"): "Local Stations",
        ("FOX LOCAL Los Angeles", ""): "Local Stations",
        ("ABC News Live (720p)", ""): "News",
        ("Merry Christmas TV", ""): "Holiday",
        ("Pluto TV Movies", ""): "Movies",
        ("Telemundo Noticias Noreste", ""): "Spanish",
        ("WeatherNation New York", ""): "Weather",
        ("Access Hollywood", ""): "Entertainment",
        ("WWE", ""): "Sports - Wrestling",
        ("Daystar", "Religious"): "Religious",
        ("Beach Cam Miami", ""): "Live Cams",
        ("CAN TV19", "General"): "Government & Public Access",
        ("Zzq", "Pluto TV"): "Other",
        ("Zzq", "Comedy"): "Comedy",
    }
    for (name, group), cat in want.items():
        got = c.categorize(name, group)
        check(f"category {name!r}", got == cat, f"got {got}")
    for name,cat in [("WeatherNation (Buddy)","Weather"),("Fox Weather","Weather"),("INSP","Westerns"),
                     ("MotoAmerica TV","Sports - Racing & Motorsports"),("Tooncast (720p)","Kids"),
                     ("HBO Xtreme Latin America (1080p)","Movies"),("GEB Network KBPX-LD","Religious"),
                     ("Mark Rober TV","Technology & Creators"),("RugbyPass TV","Sports - Rugby")]:
        check("audited channel "+name,c.classify(name,"TV")["category"]==cat,str(c.classify(name,"TV")))
    for name,cat in [("BBC News","News"),("Fox News Channel","News"),("Ryan and Friends","Kids"),
                     ("The Jamie Oliver Channel","Food & Cooking"),("Love Pets","Nature & Animals"),
                     ("Reelz Famous & Infamous","True Crime & Justice"),("OuterSphere","Sci-Fi & Fantasy")]:
        check("shared channel identity "+name,c.classify(name,"Documentary")["category"]==cat)
    check("genre fallback", c.categorize("Zzq", "Samsung TV Plus", ["Reality", "Drama"]) == "Reality")
    check("host fallback", c.categorize("Zzq", "", None, "https://livestream.telvue.com/x/y.m3u8")
          == "Government & Public Access")
    cats = sorted(["Sports", "Other", "Arts & Culture", "news"], key=c.sort_key)
    check("categories A-Z, Other last", cats == ["Arts & Culture", "news", "Sports", "Other"], str(cats))
    names = sorted(["channel 10", "Channel 2", "abc", "Zed"], key=c.name_key)
    check("names A-Z natural", names == ["abc", "Channel 2", "channel 10", "Zed"], str(names))
    e = run.Entry(extinf='#EXTINF:-1 group-title="News",A, B', url="http://x")
    e.rename("A, B (Src)")
    check("rename keeps attrs", e.name == "A, B (Src)" and e.attr("group-title") == "News", e.extinf)


def test_live_events() -> None:
    import datetime as dt
    import events as ev
    now = ev.utcnow().replace(second=0, microsecond=0)
    iso = lambda h: (now + dt.timedelta(hours=h)).isoformat()
    espn = {"leagues": {"Basketball|NBA": [{"start": iso(2), "name": "Indiana Pacers at Cleveland Cavaliers",
                                            "short": "IND @ CLE", "teams": [["Indiana Pacers", "Pacers"],
                                            ["Cleveland Cavaliers", "Cavaliers"]], "state": "pre", "completed": False}]}}
    network_fixture = {"broadcasts": [{"names": [" ESPN ", "ABC", None]}],
                       "geoBroadcasts": [{"media": {"shortName": "espn"}}, {"media": {"shortName": "ESPN2"}}, None]}
    check("ESPN broadcast metadata deduplicated", ev.broadcast_networks(network_fixture) == ["ESPN", "ABC", "ESPN2"])
    check("missing broadcast metadata safe", ev.broadcast_networks({}) == [])
    espn["leagues"]["Basketball|NBA"][0]["broadcast_networks"] = ["ESPN", "ABC"]
    sched = ev.Schedule(espn)
    lst = [[iso(2), iso(4.5), "Pacers at Cavaliers", ["Sports event", "Basketball"], True]]
    got = ev.find_event("Some Sports Channel", lst, sched, now)
    check("guide listing -> NBA", got and got["label"] == "Live: Basketball - NBA", str(got))
    check("matched event retains published networks", got and got.get("broadcast_networks") == ["ESPN", "ABC"], str(got))
    far = [[iso(13), iso(15), "Pacers at Cavaliers", ["Basketball"], True]]
    check("over 12 hours away: not yet", ev.find_event("X", far, sched, now) is None)
    replay = [[iso(-0.5), iso(1), "Pacers at Cavaliers (Replay)", ["Basketball"], False]]
    check("replay ignored", ev.find_event("X", replay, sched, now) is None)
    studio = [[iso(-0.5), iso(1), "NBA Today", ["Sports talk"], False]]
    check("studio show ignored", ev.find_event("X", studio, sched, now) is None)
    soccer = [[iso(-1), iso(1), "Arsenal vs Chelsea", ["Soccer"], True]]
    got = ev.find_event("Premier League TV", soccer, ev.Schedule({}), now)
    check("league from text", got and got["label"] == "Live: Soccer - Premier League", str(got))
    got = ev.find_event("X", [[iso(1), iso(3), "Lions vs Tigers", ["Rugby"], True]], ev.Schedule({}), now)
    check("sport only", got and got["label"] == "Live: Rugby", str(got))
    check("event feed tag", ev.is_event_feed("Big 12 Studios (1080p) [Not 24/7]"))
    old = [[iso(-0.5), iso(1), "2014 Hero World Challenge", ["Golf"], True]]
    check("archive year ignored", ev.find_event("PGA Tour", old, sched, now) is None)
    check("past event labelled replay", ev.replay_now("PGA Tour", old, sched, now) == "2014 Hero World Challenge")
    this_year = [[iso(-0.5), iso(1), f"{now.year}- PBR Velocity Series", ["Rodeo"], False]]
    check("this year's event is not a replay", ev.replay_now("PBR", this_year, sched, now) == "")
    reair = [[iso(-0.5), iso(1), "NFL Game Re-Airs", ["Football"], False]]
    check("re-air labelled replay", ev.replay_now("NFL Channel", reair, sched, now) == "NFL Game Re-Airs")
    nowgame = [[iso(-0.5), iso(2), "Pacers at Cavaliers", ["Basketball"], True]]
    espn_in = {"leagues": {"Basketball|NBA": [dict(espn["leagues"]["Basketball|NBA"][0], start=iso(-0.5), state="in")]}}
    s_in = ev.Schedule(espn_in)
    check("game in progress is not a replay", ev.replay_now("X", nowgame, s_in, now) == "")
    got = ev.find_event("X", nowgame, s_in, now)
    check("game in progress is live", got and got["label"] == "Live: Basketball - NBA", str(got))
    talk = [[iso(-0.5), iso(1), "NBA Today", ["Sports talk"], False]]
    check("studio show not a replay", ev.replay_now("X", talk, sched, now) == "")
    import guide as gd
    raw = (f'<programme start="{(now + dt.timedelta(hours=2)):%Y%m%d%H%M%S} +0000" channel="x">'
           f'<title lang="en">Pacers at Cavaliers</title><category>Basketball</category></programme>').encode()
    check("guide title tagged LIVE", b">LIVE: Pacers at Cavaliers<" in gd.tag_title(raw, "X", sched))
    raw2 = raw.replace(b"Pacers at Cavaliers", b"NFL Game Re-Airs")
    check("guide title tagged REPLAY", b">REPLAY: NFL Game Re-Airs<" in gd.tag_title(raw2, "X", sched))
    raw3 = raw.replace(b"Pacers at Cavaliers", b"Morning Show").replace(b"Basketball", b"Talk")
    check("non-sports title untouched", gd.tag_title(raw3, "X", sched) == raw3)
    check("already tagged untouched", gd.tag_title(gd.tag_title(raw, "X", sched), "X", sched).count(b"LIVE:") == 1)
    ff = [[iso(-0.2), iso(1), "Israel Adesanya vs Alex Pereira 2 | FULL FIGHT", ["MMA"], True]]
    check("full fight is a replay, not live", ev.find_event("UFC", ff, sched, now) is None
          and ev.replay_now("UFC", ff, sched, now).startswith("Israel"))
    news = [[iso(1), iso(2), "CBS News Texas at 4pm", ["News"], True]]
    check("news 'at' ignored", ev.find_event("CBS News Texas", news, sched, now) is None)
    one = [[iso(2), iso(4), "Pacers at Celtics", ["Basketball"], False]]
    check("one team is not a match", ev.find_event("X", one, sched, now) is None)

    # Whole publish-side pass with stubbed files.
    with tempfile.TemporaryDirectory() as tmp:
        saved = (ev.STATE_FILE, ev.GUIDE_EVENTS_FILE, ev.refresh_espn)
        ev.STATE_FILE, ev.GUIDE_EVENTS_FILE = Path(tmp) / "live.json", Path(tmp) / "events.json"
        ev.refresh_espn = lambda path=None: espn
        try:
            a = 'http://a/1.m3u8'
            b = 'http://b/2.m3u8'
            ev.GUIDE_EVENTS_FILE.write_text(json.dumps({"format":2,"built":now.isoformat(),"channels":{b:lst}}), encoding="utf-8")
            prep = {"entries": [[0, '#EXTINF:-1 group-title="Sports",Always On', a, []],
                                [0, '#EXTINF:-1 group-title="Sports",Big 12 Studios [Not 24/7]', b, []]]}
            merged = [(0, run.Entry(extinf=prep["entries"][0][1], url=a))]
            live = run.live_pass(prep, merged, {a: ["alive", ""], b: ["dead", "HTTP 404"]})
            names = {e.url: (e.name, e.attr("group-title")) for _, e in merged}
            check("early event feed added", b in names and names[b][1] == "Live: Basketball - NBA"
                  and names[b][0] == "Big 12 Studios [Not 24/7]" and live[b]["early"], str(names))
            check("other channel untouched", names[a] == ("Always On", "Sports"), str(names))
            # Event started, feed now plays: stays; later its feed fails: leaves.
            ev.GUIDE_EVENTS_FILE.write_text("{}", encoding="utf-8")
            merged = [(0, run.Entry(extinf=prep["entries"][1][1], url=b))]
            live = run.live_pass(prep, merged, {b: ["alive", ""]})
            check("event feed kept while playing", b in live, str(live))
            merged = []
            live = run.live_pass(prep, merged, {b: ["dead", "HTTP 404"]})
            check("event feed leaves when broken", b not in live and not merged, str(live))
            # Finished event: an event feed stays (ENDED) while it plays, up to KEEP_DAYS.
            ev.STATE_FILE.write_text(json.dumps({b: {"label": "Live: Basketball - NBA", "start": iso(-3),
                "stop": iso(-1), "title": "Pacers at Cavaliers", "base": "Big 12 Studios", "feed": True, "verified": True, "confidence": 98}}), encoding="utf-8")
            merged = [(0, run.Entry(extinf=prep["entries"][1][1], url=b))]
            live = run.live_pass(prep, merged, {b: ["alive", ""]})
            check("recently ended feed stays, tagged", b in live and "ENDED: Pacers at Cavaliers" in live[b]["name"],
                  str(live))
            ev.STATE_FILE.write_text(json.dumps({b: {"label": "Live: Basketball - NBA", "start": iso(-80),
                "stop": iso(-75), "title": "Pacers at Cavaliers", "base": "Big 12 Studios", "feed": True, "verified": True, "confidence": 98}}), encoding="utf-8")
            merged = [(0, run.Entry(extinf=prep["entries"][1][1], url=b))]
            live = run.live_pass(prep, merged, {b: ["alive", ""]})
            check("ended over 3 days ago leaves", b not in live, str(live))
        finally:
            ev.STATE_FILE, ev.GUIDE_EVENTS_FILE, ev.refresh_espn = saved



def test_stricter_classification_and_matching():
    import categories as c
    import taxonomy
    import events as ev
    for n,expected in {
        "Doctor Who Classic":"Sci-Fi & Fantasy",
        "Murder She Wrote":"Crime & Mystery",
        "Little House on the Prairie":"Westerns",
        "America's Funniest Home Videos":"Comedy",
        "The Bob Ross Channel (720p) [Geo-blocked]":"Arts & Culture",
        "The Martha Stewart Channel (1080p)":"Home & Lifestyle",
        "Miramax Channel":"Movies",
        "Pluto TV Cult Films":"Movies",
        "The Young Turks":"News",
        "Story Television":"Documentary & History",
        "ABC 20/20":"True Crime & Justice",
        "ABC Tallahassee":"Local Stations",
        "Billiard TV":"Sports - Poker & Billiards",
        "MotoGP Channel":"Sports - Racing & Motorsports",
        "[POL 1] Motor Lublin vs Lech Poznan":"Sports - Events",
        "NFL: PITTSBURGH STEELERS 4K":"Sports - Team Channels",
        "[Sweden Hockey SHL] Farjestad vs HV 71":"Sports - Events",
        "Unrelated Channel":"Other",
        "Universal Action (1080p)":"Action & Adventure",
        "MeTV Toons":"Kids",
        "The First 48":"True Crime & Justice",
        "WBTV Classic Cinema":"Movies",
        "Vevo Country Rewind":"Music",
        "ABC KXXV":"Local Stations",
        "Estrella News":"Spanish",
    }.items():
        got=c.classify(n)
        check("strict category "+n,got["category"]==expected,str(got))
    for name,expected in [("ABC News Live","News"),("BBC Drama US","Drama"),("Don't Tell The Bride","Reality"),("WLNG Radio","Music"),("WSOC Now","Local Stations"),("HBO","Movies"),("Hero World Challenge [1:00 PM ET]","Sports - Events")]:
        got=c.classify(name)
        check("preferred taxonomy "+name,got["category"]==expected,str(got))
    local=c.classify("ABC KAAL")
    check("local station market",taxonomy.local_display_name("ABC KAAL",local)!="ABC KAAL",str(local))
    check("market name idempotent",taxonomy.local_display_name(taxonomy.local_display_name("ABC KAAL",local),local)==taxonomy.local_display_name("ABC KAAL",local))
    check("merged unverified event group",taxonomy.event_group("[GER 2] Hertha Berlin vs Hannover 96")=="Live: Soccer - 2. Bundesliga")
    check("ended event group distinct",taxonomy.event_group("[GER 2] Hertha Berlin vs Hannover 96",status="completed")=="Sports - Completed Events")
    check("Austrian league distinct",taxonomy.competition("[AUT 1] Hartberg vs Grazer AK")[:2]==("Soccer","Austrian Bundesliga"))
    check("women's qualifier",taxonomy.competition("[Women World Cup Qualifications] Ireland W vs Poland W")[:2]==("Soccer","FIFA Women's World Cup Qualifying"))
    check("NBA Cup over incidental NBA",taxonomy.competition("[NBA Cup] Boston Celtics vs Detroit Pistons | NBA League Pass")[:2]==("Basketball","NBA Cup"))
    now=ev.utcnow().replace(second=0,microsecond=0)
    iso=lambda h:(now+dt.timedelta(hours=h)).isoformat()
    nba={"start":iso(2),"name":"Boston Celtics at Detroit Pistons","teams":[["Boston Celtics","Celtics","Boston"],["Detroit Pistons","Pistons","Detroit"]],"state":"pre","completed":False,"event_id":"NBA1"}
    nhl={"start":iso(0),"name":"Boston Bruins at Detroit Red Wings","teams":[["Boston Bruins","Bruins","Boston"],["Detroit Red Wings","Red Wings","Detroit"]],"state":"in","completed":False,"event_id":"NHL1"}
    schedule=ev.Schedule({"leagues":{"Hockey|NHL":[nhl],"Basketball|NBA":[nba]}})
    found=ev.find_event("[NBA Cup] Boston Celtics vs Detroit Pistons",[],schedule,now)
    check("cross-sport regression",bool(found and found["label"]=="Live: Basketball - NBA Cup"),str(found))
    check("city-only rejected",schedule.match("Boston vs Detroit") is None)
    check("explicit sport conflict rejected",schedule.match("Boston Celtics vs Detroit Pistons",sport="Hockey") is None)
    check("no missing ESPN replay",ev.classify_listing("Unknown A vs Unknown B",["Soccer"],False,now,"X",schedule,now)=="")
    check("next game placeholder not live",ev.find_event("NFL: PITTSBURGH STEELERS 4K",[[iso(0),iso(2),"Next game: Houston Texans at Pittsburgh Steelers",["Basketball"],True]],schedule,now) is None)
    check("non-matchup live racing",bool(ev.find_event("F1 Channel",[[iso(0),iso(2),"Formula 1 Abu Dhabi Grand Prix",["Racing"],True]],ev.Schedule({}),now)))
    complete=dict(nba,completed=True,state="post",start=iso(0))
    check("completed event rejected",ev.find_event("[NBA] Boston Celtics vs Detroit Pistons",[],ev.Schedule({"leagues":{"Basketball|NBA":[complete]}}),now) is None)
    check("in-progress guide prioritized",ev.find_event("X",[[iso(2),iso(4),"Pacers vs Cavaliers",["Basketball"],True],[iso(-1),iso(1),"Lions vs Tigers",["Rugby"],True]],ev.Schedule({}),now)["label"]=="Live: Rugby")
    chans={"WHO-DT.us":guide.GuideChannel("WHO-DT.us",["WHO-DT"],""),"WCIU-DT.us":guide.GuideChannel("WCIU-DT.us",["Story Television"],""),"WLTV-DT.us":guide.GuideChannel("WLTV-DT.us",["Univision Network"],"")}
    idx=guide.Index(chans)
    check("Doctor Who not a station",idx.match("","Doctor Who Classic") is None)
    check("Story Television not main station",idx.match("","Story Television") is None)
    check("Univision not local affiliate",idx.match("","Univision Network") is None)
    check("explicit incompatible id rejected",idx.match("WHO-DT.us","Doctor Who Classic") is None)
    locals={cid:guide.GuideChannel(cid,[cid.split(".")[0]],"") for cid in ("WCBS-DT.us_locals1","WGN-DT.us_locals1","WFXT-DT.us_locals1","WNBC-DT.us_locals1")}
    local_idx=guide.Index(locals,"epgshare")
    for name,cid in zip(("CBS","CW","Fox","NBC"),locals):
        check("explicit affiliate "+name,local_idx.match(cid,name)==(cid,"id"))
    check("unrelated affiliate rejected",local_idx.match("WCBS-DT.us_locals1","Doctor Who Classic") is None)
    alt=guide.Index({"470335":guide.GuideChannel("470335",["WGN-DT"],""),
                     "470816":guide.GuideChannel("470816",["WFXT-DT"],"")},"epgpw")
    check("CW same-station alternate guide",alt.match("WGN-DT.us_locals1","CW")==("470335","override"))
    check("Fox same-station alternate guide",alt.match("WFXT-DT.us_locals1","Fox")==("470816","override"))
    check("no arbitrary affiliate for generic CW",alt.match("","CW") is None)
    check("no arbitrary affiliate for generic Fox",alt.match("","Fox") is None)
    check("CW priority source identity",guide.priority_network("CW","WGN-DT.us_locals1")["call_sign"]=="WGN")
    check("wrong affiliate not priority",guide.priority_network("CW","WFXT-DT.us_locals1") is None)
    now=dt.datetime(2026,12,5,22,tzinfo=dt.timezone.utc)
    rows=[b'<programme start="20261205230000 +0000" stop="20261206000000 +0000"><title>Future</title></programme>']
    check("future real listings not current coverage",guide.current_real_until(rows,now) is None)
    rows.insert(0,b'<programme start="20261205210000 +0000" stop="20261205230000 +0000"><title>Current</title></programme>')
    check("continuous current real coverage",guide.current_real_until(rows,now)==dt.datetime(2026,12,6,tzinfo=dt.timezone.utc))
    east="Comedy.Central.HD.us2"
    west="Comedy.Central.HD.(Pacific).us2"
    idx=guide.Index({x:guide.GuideChannel(x,[x],"") for x in (east,west)},"epgshare")
    check("explicit Comedy Central East mapping",idx.match("ComedyCentral.us@East","Comedy Central (United States)")== (east,"override"))
    check("no wrong west mapping",guide.Index({west:guide.GuideChannel(west,[west],"")},"epgshare").match("ComedyCentral.us@East","Comedy Central (United States)") is None)
    pbs="PBS.Stream.us2"
    check("PBS national stream identity",guide.Index({pbs:guide.GuideChannel(pbs,[pbs],"")},"epgshare").match("PBS.us@East","PBS")== (pbs,"override"))
    check("do not relabel already located station",taxonomy.local_display_name("ABC 8 Dallas TX (WFAA)",{"category":"Local Stations","geography":{"market":"Dallas-Fort Worth","state":"TX"}})=="ABC 8 Dallas TX (WFAA)")
    check("broad database metadata cannot displace specific genre",c.classify("Deal or No Deal","Series",tvg_id="DealorNoDeal.us@SD")["category"]=="Game Shows")
    check("provider namespace required",guide.Index({"5421f71da6af422839419cb3":guide.GuideChannel("5421f71da6af422839419cb3",["X"],"")},"roku").match("","Y","https://jmp2.uk/plu-5421f71da6af422839419cb3.m3u8") is None)



def test_central_time():
    import event_time as ct
    import events as ev
    winter=dt.datetime(2026,12,5,18,tzinfo=dt.timezone.utc)
    summer=dt.datetime(2026,7,5,18,tzinfo=dt.timezone.utc)
    cases=[
        ("Celtics vs Pistons - Dec 05 (7:30 PM EST) EST",winter,"Celtics vs Pistons - Dec 05 (6:30 PM CT)"),
        ("Game - Jul 05 (7:30 PM EST) EST",summer,"Game - Jul 05 (6:30 PM CT)"),
        ("Game 1:00 PM ET Dec 5 (Source 1)",winter,"Game 12:00 PM CT Dec 5 (Source 1)"),
        ("Game [2:00 PM ET]",winter,"Game [1:00 PM CT]"),
        ("Next game: Team at Team at 12/06/2026 08:20 PM EST",winter,"Next game: Team at Team at 12/06/2026 7:20 PM CT"),
        ("Game Dec 05 (12:15 AM ET)",winter,"Game Dec 04 (11:15 PM CT)"),
        ("Game Jul 5 7:30 PM PDT",summer,"Game Jul 5 9:30 PM CT"),
        ("Game Jul 5 7:30 PM CT",summer,"Game Jul 5 7:30 PM CT"),
        ("Game Jul 5 7 PM ET",summer,"Game Jul 5 6:00 PM CT"),
    ]
    for name,ref,expected in cases:
        got,count,unresolved=ct.normalize(name,ref)
        check("CT "+name,got==expected and unresolved==0,str((got,expected)))
        check("CT idempotent "+name,ct.normalize(got,ref)[0]==got)
    spring=dt.datetime(2026,3,8,12,tzinfo=dt.timezone.utc)
    fall=dt.datetime(2026,11,1,12,tzinfo=dt.timezone.utc)
    check("nonexistent spring clock abstains",ct.normalize("Mar 8 2:30 AM ET",spring)[2]==1)
    check("ambiguous fall clock abstains",ct.normalize("Nov 1 1:30 AM ET",fall)[2]==1)
    check("fall EDT earlier instant",ct.explicit_time("Nov 1 1:30 AM EDT",fall)==dt.datetime(2026,11,1,5,30,tzinfo=dt.timezone.utc))
    check("fall EST later instant",ct.explicit_time("Nov 1 1:30 AM EST",fall)==dt.datetime(2026,11,1,6,30,tzinfo=dt.timezone.utc))
    check("winter UTC",ev.time_tag("2026-12-05T23:00:00Z")=="5:00 PM CT")
    check("summer UTC",ev.time_tag("2026-07-05T23:00:00Z")=="6:00 PM CT")
    entry=run.Entry('#EXTINF:-1 tvg-id="fixed" group-title="Sports - Events",Game Dec 5 7:30 PM ET',"http://example.invalid/1")
    old=entry.attr("tvg-id")
    entry.rename(run.normalized_channel_name(entry,reference=winter))
    check("time-only migration keeps id and URL",entry.name=="Game Dec 5 6:30 PM CT" and entry.attr("tvg-id")==old and entry.url=="http://example.invalid/1")
    nonsports=run.Entry('#EXTINF:-1 group-title="News",News at 7:30 PM ET',"http://example.invalid/2")
    check("non-sports name unchanged",run.normalized_channel_name(nonsports,reference=winter)==nonsports.name)
    source=run.Entry('#EXTINF:-1 group-title="Sports - Events",[NBA] Celtics vs Pistons Dec 5 7:30 PM ET',"http://example.invalid/slot")
    old=run.Entry('#EXTINF:-1 group-title="Sports - Events",[NBA] Celtics vs Pistons Dec 5 6:30 PM CT (Provider)',source.url)
    info={"verified":True,"status":"upcoming","start":"2026-12-06T00:30:00Z"}
    check("same event retains provider suffix",run.retained_display_name(source,old,"Provider",True,info,winter)==old.name)
    next_event=run.Entry('#EXTINF:-1 group-title="Sports - Events",[NBA] Knicks vs Heat Dec 5 7:30 PM ET',source.url)
    check("verified reused event slot retains provider suffix",run.retained_display_name(next_event,old,"Provider",True,info,winter)==next_event.name+" (Provider)")
    check("unverified reused event slot keeps prior name",run.retained_display_name(next_event,old,"Provider",True,{},winter)==old.name)
    raw=b'<programme start="20261205230000 +0000" stop="20261206010000 +0000" channel="fixed"><title>LIVE: NBA Game Dec 5 7:30 PM ET</title><category>Basketball</category></programme>'
    got=guide.tag_title(raw,"NBA",None)
    check("EPG label only changes, not UTC interval",b"Dec 5 6:30 PM CT" in got and b'start="20261205230000 +0000"' in got and b'stop="20261206010000 +0000"' in got)


def test_resilience():
    import events as ev
    now=ev.utcnow()
    check("fresh guide accepted",ev.guide_listings({"format":2,"built":now.isoformat(),"channels":{"x":[]}},now)=={"x":[]})
    check("stale guide ignored",ev.guide_listings({"format":2,"built":(now-dt.timedelta(hours=24)).isoformat(),"channels":{"x":[]}},now)=={})
    check("invalid guide cache ignored",ev.guide_listings({"format":2,"channels":{"x":[]}},now)=={})
    g={"start":now.isoformat(),"name":"Pacers at Cavaliers","teams":[["Pacers"],["Cavaliers"]],"state":"in","event_id":"42"}
    schedule=ev.Schedule({"fetched":now.isoformat(),"league_fetched":{"Basketball|NBA":(now-dt.timedelta(hours=12)).isoformat()},"leagues":{"Basketball|NBA":[g]}})
    check("stale individual league cannot match",schedule.match("Pacers at Cavaliers",now) is None)
    source="Source"
    entry=run.Entry('#EXTINF:-1 source="Source" group-title="News" tvg-id="fixed",News',"https://example.invalid/news")
    previous={"fixed":entry}
    prep={"sources":[[source,"https://example.invalid/list"]],"status":["fetched"],"entries":[[0,entry.extinf,entry.url,[]]]}
    check("empty check results hold",bool(run.publication_hold_reason(prep,{},previous,True)))
    check("success permits publish",not run.publication_hold_reason(prep,{entry.url:[run.ALIVE,""]},previous,True))
    check("mass failure holds",bool(run.publication_hold_reason(prep,{entry.url:[run.BROKEN,""]},previous,True)))
    prep["status"]=["FAILED, no cache"]
    check("lost source holds",bool(run.publication_hold_reason(prep,{},previous,False)))
    prep["status"]=["fetched"];prep["entries"]=[]
    check("intentional exclusion can empty playlist",not run.publication_hold_reason(prep,{},previous,True))
    a=now.replace(second=0,microsecond=0)
    b=a+dt.timedelta(minutes=13)
    filler=guide.generic_programmes("fixed","Gap",a,b,align=False)
    last=filler[-1].encode()
    check("gap filler never overlaps next real program",guide.programme_interval(last)[1]==b)
    def item(start,stop,title):
        return f'<programme start="{start:%Y%m%d%H%M%S} +0000" stop="{stop:%Y%m%d%H%M%S} +0000" channel="x"><title>{title}</title></programme>'.encode()
    one=item(a,b,"one")
    two=item(b,b+dt.timedelta(minutes=10),"two")
    check("guide order and dedup",guide.ordered_programmes([two,one,one])==[one,two])


def test_local_epg_identity():
    channels={
        "KAAL-DT.us":guide.GuideChannel("KAAL-DT.us",["KAAL-DT"],""),
        "KXVA-DT.us":guide.GuideChannel("KXVA-DT.us",["KXVA-DT"],""),
        "KCTV-DT.us":guide.GuideChannel("KCTV-DT.us",["KCTV-DT"],""),
        "WCIU-DT.us":guide.GuideChannel("WCIU-DT.us",["WCIU-DT"],""),
        "WCIU-DT5.us":guide.GuideChannel("WCIU-DT5.us",["Story Television"],""),
        "WSB-LD.us":guide.GuideChannel("WSB-LD.us",["WSB-LD"],""),
    }
    idx=guide.Index(channels)
    def matches(tvg,name,cid):
        hit=idx.match(tvg,name)
        check("station "+name,(hit[0] if hit else None)==cid,str(hit))
    matches("ABC.us@KAAL","ABC KAAL","KAAL-DT.us")
    matches("Fox.us@KXVA","Fox 15 West Texas Abilene TX (KXVA)","KXVA-DT.us")
    matches("MNT.us@KCTV","MNT KCTV",None)
    matches("WCIUDT5.us","Story Television","WCIU-DT5.us")
    matches("","Story Television",None) # no explicit local subchannel identity
    matches("ABC.us@WSBTV","ABC WSB-TV",None)
    check("malformed XMLTV zone rejected",guide.parse_time("20261205230000 +9959") is None)
    a={"entries":[[0,'#EXTINF:-1,A',"http://a",[]],[0,'#EXTINF:-1,B',"http://b",[]]]}
    b={"entries":list(reversed(a["entries"]))}
    check("guide plan stable against source ordering",guide.plan_hash(a,[])==guide.plan_hash(b,[]))
    for label in ("ABC West", "ABC WEST", "ABC west", "FOX West HD1", "ABCWEST.us", "ABC (WEST)", "ABC.us@West"):
        check("West feed not a call sign: "+label, not guide.callsigns(label))
    check("West feed remains a regional feed", guide.feed_signature("ABC West")=={"west"})
    check("Real local call sign preserved",guide.callsigns("ABC.us@KAAL","ABC KAAL")=={"KAAL"})
    check("Compact local call sign preserved",guide.callsigns("FOXKSCW.us")=={"KSCW"})
    check("Mixed case real local call sign preserved",guide.callsigns("ABC Kaal")=={"KAAL"})


def test_publication_integrity():
    import validate_publication as vp
    now=dt.datetime(2026,12,5,18,tzinfo=dt.timezone.utc)
    stream="https://example.invalid/one"
    cid=run.stable_id(stream)
    expected="https://example.invalid/guide.gz"
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp);m=d/"ledger.m3u";g=d/"guide.gz"
        good=f'#EXTM3U url-tvg="{expected}" x-tvg-url="{expected}"\n#EXTINF:-1 tvg-type="live" tvg-id="{cid}" group-title="News",Station\n{stream}\n'
        m.write_text(good)
        xml=f'<tv><channel id="{cid}"><display-name>Station</display-name></channel><programme channel="{cid}" start="20261205170000 +0000" stop="20261205190000 +0000"><title>News</title></programme></tv>'
        g.write_bytes(gzip.compress(xml.encode()))
        check("valid actual M3U/EPG pair",vp.validate(m,g,expected,now)["channels"]==1)
        def reject(name):
            try:vp.validate(m,g,expected,now)
            except (ValueError,OSError,ET.ParseError,EOFError):check(name,True)
            else:check(name,False)
        m.write_text(good+good.split("\n",1)[1]);reject("duplicate stream/id rejected")
        m.write_text(good.replace(cid,"wrong"));reject("wrong permanent ID rejected")
        m.write_text(good);g.write_bytes(gzip.compress(xml.replace(cid,"wrong").encode()));reject("missing guide channel rejected")
        g.write_bytes(gzip.compress(xml.replace("20261205190000","20261205175900").encode()));reject("expired guide rejected")
        g.write_bytes(gzip.compress(xml.replace("</tv>",xml[xml.index("<programme"):xml.index("</tv>")]+"</tv>").encode()));reject("overlapping guide rejected")
        g.write_bytes(gzip.compress(xml.encode())[:-8]);reject("truncated guide rejected")


def test_input_safety():
    import input_safety as safe
    import io
    for url in ("file:///etc/passwd","ftp://example.org/a","http://127.0.0.1/a","http://169.254.169.254/a","http://[::1]/","http://2130706433/a","http://0x7f000001/a","https://u:p@example.org/a","https://example.org/\n","http://localhost/a"):
        check("reject unsafe URL",not safe.public_url(url))
    for url in ("https://https://example.org/live", "https://host/live", "https://example..org/live",
                "https://-example.org/live", "https://example.org:/live", "https://example.org:0/live",
                "https://example.org/live bad", "https://example.org\\bad", "https://%65xample.org/live"):
        check("reject malformed authority or raw URL: "+url,not safe.public_url(url))
    check("public encoded URL accepted",safe.public_url("https://example.org/live%20stream?x=1"))
    check("public HTTPS accepted",safe.public_url("https://example.org/live.m3u8"))
    check("public IPv4 accepted",safe.public_url("http://8.8.8.8/test"))
    check("redact query", "secret" not in safe.redacted("https://example.org/a?token=secret"))
    check("header injection rejected",not safe.safe_header("abc\r\nX: value"))
    for name,fn in [
        ("path traversal",lambda:safe.local_path(Path.cwd(),"../secret.m3u")),
        ("oversized input",lambda:safe.read_limited(io.BytesIO(b"1234"),3)),
        ("oversized decompressed XML",lambda:safe.BoundedXML(io.BytesIO(b"1234"),3).read()),
    ]:
        try:fn()
        except ValueError:check(name,True)
        else:check(name,False)
    with tempfile.TemporaryDirectory() as tmp:
        saved=(run.CACHE_DIR,run.fetch)
        run.CACHE_DIR=Path(tmp)
        def playlist(n):return "#EXTM3U\n"+"".join(f"#EXTINF:-1,Station {i}\nhttps://example.org/{i}\n" for i in range(n))
        try:
            run.fetch=lambda _:playlist(100)
            check("source cache baseline",len(run.load_source("S","https://example.org/list")[0])==100)
            run.fetch=lambda _:playlist(20)
            for i in range(2):check("shrink quarantine "+str(i),len(run.load_source("S","https://example.org/list")[0])==100)
            check("persistent shrink converges",len(run.load_source("S","https://example.org/list")[0])==20)
        finally:run.CACHE_DIR,run.fetch=saved


def test_hls_freshness_and_media():
    import datetime as dt
    import events as ev
    now = dt.datetime(2026, 12, 5, 21, 0, tzinfo=dt.timezone.utc)
    playlist = "#EXTM3U\n#EXT-X-PROGRAM-DATE-TIME:2026-12-05T20:59:40Z\n#EXTINF:5,\na.ts\n#EXTINF:5,\nb.ts\n"
    check("PDT extrapolates through complete segments", run.live_edge_age(playlist, now) == 10)
    check("no timestamps abstain", run.live_edge_age("#EXTM3U\n#EXTINF:5,\na.ts\n", now) is None)
    check("VOD freshness exempt", run.live_edge_age(playlist+"#EXT-X-ENDLIST\n", now) is None)
    check("discontinuity without new anchor abstains", run.live_edge_age(playlist+"#EXT-X-DISCONTINUITY\n#EXTINF:5,\nc.ts\n", now) is None)
    check("plain PNG placeholder detected", run.obvious_non_media(b"\x89PNG\r\n\x1a\nxyz"))
    check("HTML error body detected", run.obvious_non_media(b"  <!DOCTYPE html><html>"))
    check("binary media allowed", not run.obvious_non_media(b"\x47"+b"\x00"*187))
    check("exact network corroboration", ev.corroborating_network("ESPN (720p)", "", ["ESPN2", "ESPN"]) == "ESPN")
    check("network prefix not accepted", ev.corroborating_network("ESPN2", "", ["ESPN"]) == "")


def test_live_tv_policy():
    import taxonomy
    e=run.Entry('#EXTINF:0 tvg-type="live" group-title="Movies",HBO','https://example.org/live.m3u8')
    check("linear movie channel remains",not run.vod_reason(e))
    run.normalize_live_tv(e)
    check("movie channel TV group",e.attr("group-title")=="Movie Channels")
    check("explicit live and infinite duration",e.attr("tvg-type")=="live" and e.extinf.startswith("#EXTINF:-1 "))
    check("channel identity retained",e.name=="HBO" and e.url=="https://example.org/live.m3u8")
    for extinf,url in [('#EXTINF:-1 tvg-type="movies",Film','https://example.org/film.m3u8'),
                        ('#EXTINF:0,Replay','https://example.org/file.mp4?x=1'),
                        ('#EXTINF:-1,Series','https://example.org/series/user/pass/23')]:
        check("VOD excluded "+extinf, bool(run.vod_reason(run.Entry(extinf,url))))
    check("merged legacy event group",run.live_tv_group("Live: Soccer - LaLiga (Unverified)")=="Live: Soccer - LaLiga")
    check("ended group moved outside Live",run.live_tv_group("Live: Soccer (Ended)")=="Sports - Completed Events")
    check("Toonami Movies excluded",bool(run.vod_reason(run.Entry('#EXTINF:-1 tvg-type="live",Toonami Aftermath Movies','http://api.toonamiaftermath.com:3000/movies/playlist.m3u8'))))
    check("Toonami East preserved",not run.vod_reason(run.Entry('#EXTINF:-1,Toonami Aftermath East','http://api.toonamiaftermath.com:3000/est/playlist.m3u8')))
    check("encoded replay URL excluded",bool(run.vod_reason(run.Entry('#EXTINF:-1,Replay','https://example.org/%76ideoclip/foo.m3u8'))))
    check("finite HLS rejected before segment downloads",run.probe_media("#EXTM3U\n#EXT-X-ENDLIST\n","https://example.org/","https://example.org/test.m3u8",{},0)[0]==run.VOD)
    check("VOD playlist type rejected",run.finite_manifest("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n"))
    check("live EVENT manifest permitted",not run.finite_manifest("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n"))
    check("VOD always a failure",run.is_failure(run.VOD))
    import events as ev
    now=ev.utcnow()
    key="Basketball|NBA"
    days=[(key,"20261205"),(key,"20261206")]
    old_stamp=(now-dt.timedelta(hours=2)).isoformat()
    old={"scoreboard_days":{key+"|20261206":{"fetched":old_stamp,"games":[{"event_id":"old","start":"2026-12-06T03:00:00Z"}]}}}
    data=ev.merge_scoreboard_days(old,{key+"|20261205":[]},days,now)
    check("partially failed schedule retains actual per-event age",len(data["leagues"][key])==1 and data["leagues"][key][0]["_verified_at"]==old_stamp)
    old["scoreboard_days"][key+"|20261206"]["fetched"]=(now-dt.timedelta(hours=ev.ESPN_MAX_AGE_H+1)).isoformat()
    data=ev.merge_scoreboard_days(old,{key+"|20261205":[]},days,now)
    check("expired failed date not revived",not data["leagues"][key])
    data=ev.merge_scoreboard_days(data,{key+"|20261205":[]},days,now)
    check("removed date cannot be recreated from newer league timestamp",key+"|20261206" not in data["scoreboard_days"])
    check("group-only NFL unverified falls back to football",taxonomy.event_group("Toledo vs Buffalo - Dec 05 (11:00 AM CT)",{"sport":"Football","competition":"NFL","source_group":"NFL"})=="Live: Football")
    check("Chile league alias",taxonomy.competition("[Chile Liga de Primera] Palestino vs Everton")[:2]==("Soccer","Chile Primera División"))
    check("Spanish Segunda alias",taxonomy.competition("[Spanish Segunda Liga] Tenerife vs Eldense")[:2]==("Soccer","LaLiga 2"))
    check("Serie A misspelling",taxonomy.competition("[Seria A] Napoli vs Lecce")[:2]==("Soccer","Serie A"))
    metrics=run.health_metrics("PPFP","3.0x, 5.5 Mbps, start 1.2s")
    check("observed health metrics",metrics=={"checks":4,"uptime_pct":75.0,"speed_ratio":3.0,"download_mbps":5.5,"startup_s":1.2})
    check("no invented quality metrics",run.health_metrics("P","4 frames")=={"checks":1,"uptime_pct":100.0})


def test_livedemon_policy():
    import taxonomy
    import guide
    import categories
    from unittest.mock import patch
    assert categories.classify("MO | Kansas City | ABC KMBC","EN - Local ABC",tvg_id="ABCKMBC.us")["category"]=="Local Stations - Kansas City"
    assert categories.classify("KS | Hutchinson | CBS KWCH","EN - Local CBS",tvg_id="CBSKWCH.us")["category"]=="Local Stations - Wichita"
    assert categories.classify("KS | Wichita | PBS KPTSⓧ","EN - Kids & Family",tvg_id="PBSKPTS.us")["category"]=="Local Stations - Wichita"
    assert taxonomy.local_market("TX | Wichita Falls | NBC KFDX","NBCKFDX.us","Local Stations")==("","")
    assert taxonomy.local_market("NFL: Kansas City Chiefs","KansasCityChiefs.nfl","Sports - Football")==("","")
    assert taxonomy.local_market("FanDuel Sports Network Kansas City","","Sports - Regional Networks")==("","")
    assert run.is_excluded([("*","local stations",None)],"LiveDemon","Local Stations - Wichita","Station")
    assert run.is_excluded([("*","spanish",None)],"LiveDemon","ES - Local","Station")
    assert run.source_policy_reason("LiveDemon",run.Entry('#EXTINF:-1 group-title="Z - Offline Streams",Station',"https://example.org/a"))
    assert not run.source_policy_reason("Other",run.Entry('#EXTINF:-1 group-title="Z - Offline Streams",Station',"https://example.org/a"))
    cid="KMBC-DT.us_locals1"
    idx=guide.Index({cid:guide.GuideChannel(cid,["ABC KMBC"],"")})
    assert idx.match("ABCKMBC.us","MO | Kansas City | ABC KMBC")== (cid,"call sign")
    k="KSAS-DT.us_locals1"
    assert guide.Index({k:guide.GuideChannel(k,["FOX KSAS"],"")}).match(k,"KS | Wichita | MY KSAS") is None
    cw="KSCW-DT.us_locals1"
    assert guide.Index({cw:guide.GuideChannel(cw,["CW KSCW"],"")}).match("FOXKSCW.us","KS | Wichita | CW KSCW")== (cw,"call sign")
    url=next(iter(taxonomy.CONFIG["source_fallbacks"]))
    cached='#EXTM3U\n#EXTINF:-1,Original\nhttps://example.org/a\n'
    backup='#EXTM3U\n#EXTINF:-1,Duplicate\nhttps://example.org/a\n#EXTINF:-1,Backup\nhttps://example.org/b\n'
    with patch.object(run,"fetch",return_value=backup):
        entries,raw,status=run.fallback_source("LiveDemon",url,cached)
        assert len(entries)==2 and entries[0].name=="Original" and "pinned backup" in status and "x-tvg-url" in raw
    with patch.object(run,"fetch",side_effect=RuntimeError("offline")):
        assert run.fallback_source("LiveDemon",url) is None
        assert len(run.fallback_source("LiveDemon",url,cached)[0])==1
    print("LiveDemon: market identities, source exclusions, EPG matching and failover passed")


def test_direct_streams():
    master="#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-STREAM-INF:BANDWIDTH=1000000\nvideo.m3u8\n"
    media="#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:100\n#EXTINF:6,\nhttps://example.org/100.ts\n#EXTINF:6,\nhttps://example.org/101.ts\n"
    bundle="#EXTM3U\n#EXTINF:-1 group-title=\"News\",News\nhttps://example.org/live.m3u8\n"
    url="https://example.org/HBO/playlist.m3u8"
    check("master HLS recognized",run.is_hls_manifest(master))
    check("media HLS recognized",run.is_hls_manifest(media))
    check("channel bundle not HLS",not run.is_hls_manifest(bundle))
    check("HLS segments not parsed as channels",run.parse(media)==[])
    check("ordinary m3u8 channel list retained",len(run.parse(bundle))==1)
    direct=run.load_source("STREAM: HBO",url)
    check("explicit direct stream does not require fetching",direct[0][0].name=="HBO" and direct[0][0].url==url and len(direct[0])==1)
    with tempfile.TemporaryDirectory() as tmp:
        saved=(run.CACHE_DIR,run.fetch)
        run.CACHE_DIR=Path(tmp)
        try:
            for body in (master,media):
                run.fetch=lambda _,body=body:body
                got=run.load_source("HBO",url)
                check("automatic direct HLS",bool(got and len(got[0])==1 and got[0][0].url==url and got[0][0].name=="HBO"))
            run.fetch=lambda _:bundle
            got=run.load_source("Playlist","https://example.org/list.m3u8")
            check("ordinary m3u8 list auto-detection",bool(got and got[0][0].name=="News"))
        finally:run.CACHE_DIR,run.fetch=saved
    check("invalid direct scheme rejected",run.load_source("STREAM: Test","file:///tmp/x.m3u8") is None)
    tricky=run.Entry('#EXTINF:-1 tvg-id="original" group-title="News",Title group-title="literal", extra',"https://example.org/title")
    check("quoted attribute text in name is not metadata",tricky.name=='Title group-title="literal", extra' and tricky.attr("group-title")=="News")
    run.set_attr(tricky,"group-title","Movies")
    check("title metadata-looking text preserved",tricky.name=='Title group-title="literal", extra' and tricky.attr("group-title")=="Movies")
    dup=run.Entry('#EXTINF:-1 tvg-id="a" tvg-id="b",Station',"https://example.org/dup")
    run.set_attr(dup,"tvg-id","c")
    check("duplicate header attributes normalized",dup.extinf.count('tvg-id=')==1 and dup.attr("tvg-id")=="c")
    saved=run.http_get
    def mock_http(url,headers,limit):
        if url.endswith("/master.m3u8"):
            return b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=6000000\nhigh.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=1500000\nlow.m3u8\n",url
        if url.endswith("/high.m3u8"):raise TimeoutError("high rendition unavailable")
        if url.endswith("/low.m3u8"):return b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg1.ts\n#EXTINF:6,\nseg2.ts\n",url
        return b"segment",url
    try:
        run.http_get=mock_http
        verdict,note,state=run.hls_speed(run.Entry("#EXTINF:-1,Adaptive","https://example.org/master.m3u8"))
        check("adaptive fallback",verdict==run.ALIVE and "adaptive fallback" in note and state["url"].endswith("/low.m3u8"))
    finally:run.http_get=saved


def main() -> int:
    os.environ.pop("GITHUB_STEP_SUMMARY", None)  # keep test output out of the run summary
    os.environ["SYNC_WARNINGS"] = "0"  # test inputs are meant to be messy
    os.environ["EVENTS_OFFLINE"] = "1"
    for test in (test_playlist_parsing, test_sources_file, test_messy_sources_file, test_health_rules, test_matching, test_guide_build,
                 test_lineup, test_categories, test_live_events, test_stricter_classification_and_matching, test_central_time, test_resilience, test_local_epg_identity, test_publication_integrity, test_input_safety, test_direct_streams, test_hls_freshness_and_media, test_live_tv_policy, test_livedemon_policy):
        try:
            test()
        except Exception as err:  # a crash is a failure too
            failures.append(f"{test.__name__} crashed: {type(err).__name__}: {err}")
    if failures:
        print("SELF-TEST FAILED, nothing will be published:", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print("self-test passed", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
