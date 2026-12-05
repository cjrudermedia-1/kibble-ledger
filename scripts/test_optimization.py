"""Offline tests for the optimized guide, scheduler and exact publication scope."""
import datetime as dt
import gzip
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
import event_epg
import guide
import run
import guide_sync
import guide_cache
import sync_policy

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

def test_incremental():
    now=100000
    old={"global":"g","records":{"a":"1","b":"2"}}
    oldmap={"a":{},"b":{}}
    meta={"built":now-60}
    assert guide_sync.choose_mode(old,"g",{"a":"1","b":"2"},{"a"},{"a"},oldmap,meta,now)==("reuse",set())
    assert guide_sync.choose_mode(old,"g",{"a":"1","b":"2"},{"a","b"},{"a"},oldmap,meta,now)==("incremental",{"b"})
    assert guide_sync.choose_mode(old,"g",{"a":"new","b":"2"},{"a"},{"a"},oldmap,meta,now)==("incremental",{"a"})
    assert guide_sync.choose_mode(old,"changed",{"a":"1"},{"a"},{"a"},oldmap,meta,now)[0]=="full"
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        def write(p,ids):
            p.write_bytes(gzip.compress(("<tv>"+"".join(f'<channel id="{i}"/>' for i in ids)+"".join(f'<programme channel="{i}"><title>{i}</title></programme>' for i in ids)+"</tv>").encode()))
        write(d/"old.gz",["a","b","remove"])
        write(d/"new.gz",["b","c"])
        guide_sync.merge_xml(d/"old.gz",d/"new.gz",d/"out.gz",{"a","b","c"},{"b","c"})
        root=ET.fromstring(gzip.decompress((d/"out.gz").read_bytes()))
        assert [x.get("id") for x in root.findall("channel")]==["a","b","c"]
        assert [x.get("channel") for x in root.findall("programme")]==["a","b","c"]

def test_schedule():
    now=100000
    assert sync_policy.select_mode(True,now-1800,now)=="light"
    assert sync_policy.select_mode(True,now-3600,now)=="full"
    assert sync_policy.select_mode(False,now-60,now)=="full"
    assert not sync_policy.due("x",None,{},False,"light",False,now)
    assert sync_policy.due("x",None,{},True,"light",False,now)
    assert not sync_policy.due("x",None,{"h":"FFFFFF","checked":now-3600},False,"full",False,now)
    assert sync_policy.due("x",None,{"h":"FFFFFF","checked":now-13*3600},False,"full",False,now)
    assert len({sync_policy.shard("https://example.invalid/"+str(i),20) for i in range(1000)})<=4
    assert sync_policy.throttle({},now,True)["retry_at"]==now+900

if __name__=="__main__":
    test_prune();test_fuzzy();test_incremental();test_schedule()
    print("Guide scope, idempotence, matching and time cache tests passed.")
