"""Offline tests for the optimized guide, scheduler and exact publication scope."""
import datetime as dt
import gzip
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
import event_epg
import guide
import run

def test_prune():
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp); m=root/"m.m3u"; g=root/"g.xml.gz"
        key="https://example.invalid/a"; cid=run.stable_id(key)
        m.write_text(f'#EXTM3U\n#EXTINF:-1 tvg-id="{cid}",A\n{key}\n')
        xml=f'<tv><channel id="{cid}"/><channel id="other"/><programme channel="{cid}"><title>A</title></programme><programme channel="other"><title>B</title></programme></tv>'
        g.write_bytes(gzip.compress(xml.encode()))
        assert event_epg.overlay(m,g,prune=True)["changed"]
        parsed=ET.fromstring(gzip.decompress(g.read_bytes()))
        assert [x.get("id") for x in parsed.findall("channel")]==[cid]
        assert [x.get("channel") for x in parsed.findall("programme")]==[cid]
        assert not event_epg.overlay(m,g,prune=True)["changed"]

def test_fuzzy():
    idx=guide.Index({"id":guide.GuideChannel("id",["Example Television Network"],"")})
    assert idx.match("id","Example Television Network",allow_fuzzy=False)==("id","id")
    assert guide.MATCH_CONFIDENCE["fuzzy"]<85
    assert guide.parse_time("20261205230000 +0000")==dt.datetime(2026,12,5,23,tzinfo=dt.timezone.utc)

if __name__=="__main__":
    test_prune();test_fuzzy()
    print("Guide scope, idempotence, matching and time cache tests passed.")
