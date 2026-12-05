"""Offline event-description regression: no network and no production writes."""
import datetime as dt
import gzip
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
import event_epg as overlay
import run
import validate_publication as vp

UTC=dt.timezone.utc

def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp); m=root/"ledger.m3u"; g=root/"ledger.xml.gz"
        url="https://example.invalid/event"; cid=run.stable_id(url)
        url2="https://example.invalid/regular"; cid2=run.stable_id(url2)
        now=dt.datetime(2026,12,5,22,15,tzinfo=UTC)
        def playlist(start="2026-12-05T22:30:00+00:00",source="schedule",live=True,feed="no",anchor="2026-12-05T22:00:00+00:00"):
            group="Live: Basketball - NBA" if live else "Sports - Basketball"
            m.write_text(f'#EXTM3U x-ledger-event-start="1"\n#EXTINF:-1 tvg-type="live" tvg-id="{cid}" group-title="{group}" x-event-start="{start}" x-event-reference="{now.isoformat()}" x-event-time-source="{source}" x-event-feed="{feed}" x-event-title="Cats at Dogs" x-event-programme-start="{anchor}" x-event-programme-title="Cats at Dogs",Cats vs Dogs\n{url}\n#EXTINF:-1 tvg-type="live" tvg-id="{cid2}" group-title="News",News\n{url2}\n')
        def xml(generic=False):
            desc="Cats vs Dogs. No listings available for this channel." if generic else "Original &amp; description."
            return f'<tv generator-info-name="ledger"><channel id="{cid}"><display-name>Event</display-name></channel><channel id="{cid2}"><display-name>News</display-name></channel><programme start="20261205220000 +0000" stop="20261206000000 +0000" channel="{cid}"><title>Cats at Dogs</title><desc lang="en">{desc}</desc><desc lang="es">Original español.</desc><category>Sports</category></programme><programme start="20261206000000 +0000" stop="20261206010000 +0000" channel="{cid}"><title>News</title><desc>Unrelated.</desc></programme><programme start="20261205220000 +0000" stop="20261206010000 +0000" channel="{cid2}"><title>News</title><desc>Keep unchanged.</desc></programme></tv>'
        def read():return ET.fromstring(gzip.decompress(g.read_bytes()))
        playlist();g.write_bytes(gzip.compress(xml().encode()))
        result=overlay.overlay(m,g)
        assert result["changed"] and result["annotated_channels"]==1
        p=read().findall("programme")
        expected="Event start time: 4:30 PM CT (Dec 5, 2026)."
        assert p[0].findtext("desc")=="Original & description.\n\n"+expected
        assert p[0].findall("desc")[1].text=="Original español.\n\n"+expected
        assert p[0].get("start")=="20261205220000 +0000" and p[0].findtext("category")=="Sports"
        assert p[1].findtext("desc")=="Unrelated." and p[2].findtext("desc")=="Keep unchanged."
        assert vp.validate(m,g,now=now)["event_description_known_start_channels"]==1
        previous=g.read_bytes()
        assert not overlay.overlay(m,g)["changed"] and g.read_bytes()==previous
        playlist(start="2026-12-05T22:45:00+00:00")
        assert overlay.overlay(m,g)["changed"]
        assert read().find("programme").findtext("desc")=="Original & description.\n\nEvent start time: 4:45 PM CT (Dec 5, 2026)."
        playlist(live=False)
        assert overlay.overlay(m,g)["changed"] and read().find("programme").findtext("desc")=="Original & description."
        playlist(start="",source="unknown",feed="yes",anchor="")
        g.write_bytes(gzip.compress(xml(True).encode()))
        assert overlay.overlay(m,g)["annotated_channels"]==1
        assert read().find("programme").findtext("desc").endswith("Event start time: Unavailable (CT).")
        playlist(start="2026-12-05T22:30:00+00:00",source="provider",feed="yes",anchor="")
        overlay.overlay(m,g)
        assert read().find("programme").findtext("desc").endswith("[provider-listed, unverified].")
        # Missing descriptions get a valid desc before other XMLTV fields.
        el=ET.fromstring("<programme><title>Event</title><category>Sports</category></programme>")
        overlay.update_programme(el,expected)
        assert [c.tag for c in el]==["title","desc","category"]
        overlay.update_programme(el,None)
        assert [c.tag for c in el]==["title","category"]
        info={"start":dt.datetime(2026,7,5,1,30,tzinfo=UTC),"source":"schedule"}
        assert overlay.line(info)=="Event start time: 8:30 PM CT (Jul 4, 2026)."
        # Publication validation must reject a missing required suffix.
        playlist();g.write_bytes(gzip.compress(xml().encode()))
        try:vp.validate(m,g,now=now)
        except ValueError as err:assert "event description suffix" in str(err)
        else:raise AssertionError("Missing suffix accepted")
        print("Event EPG descriptions: preservation, multi-language, DST, date rollover, reuse, update, cleanup, unknown and validation passed.")
if __name__=="__main__":
    main()
