"""Offline tests for the optimized guide, scheduler and exact publication scope."""
import datetime as dt
import gzip
import tempfile
import os
import time
from unittest.mock import patch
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

def test_source_cache():
    with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,{"EPG_SOURCE_CACHE":temp}):
        d=Path(temp);url="https://example.invalid/guide";target=d/"target"
        def fetch(url,p,conditional=None):p.write_bytes(b"fixture");return {"ETag":'"fixture"'}
        result=guide_cache.obtain(url,target,fetch)
        assert result["kind"]=="fresh"
        guide_cache.remember(url,target,result)
        assert guide_cache.obtain(url,target,lambda *a,**k: (_ for _ in ()).throw(RuntimeError("offline")))=="cached"
        blob,record=guide_cache.paths(url)
        data=guide_cache.meta(record);data["fetched"]=time.time()-guide_cache.FRESH-1
        guide_cache.write_meta(record,data)
        def unchanged(url,p,conditional=None):
            assert conditional=={"If-None-Match":'"fixture"'}
            return {"not_modified":True}
        result=guide_cache.obtain(url,target,unchanged)
        assert result["kind"]=="revalidated" and target.read_bytes()==b"fixture"
        guide_cache.remember(url,target,result)
        guide_cache.reject(url,"cached")
        try:guide_cache.obtain(url,target,fetch)
        except RuntimeError:pass
        else:raise AssertionError("Malformed source did not cool down")

def test_cache_resilience_and_current_match():
    import json
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);old=os.getcwd();os.chdir(root)
        saved=(run.REPO_ROOT,guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE)
        try:
            run.REPO_ROOT=root
            guide.GUIDE_OUTPUT=Path("out.gz");guide.MAP_FILE=Path("map.json");guide.EVENTS_FILE=Path("events.json");guide.META_FILE=Path("meta.json")
            now=dt.datetime.now(dt.timezone.utc)
            key="https://example.invalid/stream"
            url="https://example.invalid/guide"
            def fixture(a,b,title):
                return ('<tv><channel id="fixture"><display-name>Fixture Channel</display-name></channel>'
                        f'<programme channel="fixture" start="{a:%Y%m%d%H%M%S} +0000" stop="{b:%Y%m%d%H%M%S} +0000"><title>{title}</title></programme></tv>')
            current=fixture(now-dt.timedelta(hours=1),now+dt.timedelta(hours=2),"Current listing")
            future=fixture(now+dt.timedelta(hours=1),now+dt.timedelta(hours=2),"Future listing")
            prep={"sources":[["Test","local.m3u"]],"source_epg":{},"entries":[[0,'#EXTINF:-1 tvg-id="fixture",Fixture Channel',key,[]]]}
            with patch.dict(os.environ,{"EPG_SOURCE_CACHE":str(root/"cache")}):
                blob,record=guide_cache.paths(url)
                blob.parent.mkdir()
                blob.write_text(current)
                fetched=time.time()-guide_cache.FRESH-1
                guide_cache.write_meta(record,{"fetched":fetched,"retry_after":"corrupt"})
                def malformed(url,dest,conditional=None):
                    dest.write_text("<tv><broken>")
                    return {}
                with patch.object(guide,"download",side_effect=malformed) as download:
                    guide.build(prep,[("EPG Fixture",url)])
                    assert download.call_count==1
                assert json.loads(guide.MAP_FILE.read_text())[key]["current_real_until"]
                assert blob.read_text()==current
                assert guide_cache.meta(record)["fetched"]==fetched
                assert guide_cache.retry_after(guide_cache.meta(record))>time.time()
                guide_cache.write_meta(record,{"fetched":time.time()-guide_cache.STALE-1})
                assert not guide_cache.restore_validated(url,root/"target")
                for bad in (None,[],{}, "bad", "NaN", "Infinity"):
                    assert guide_cache.retry_after({"retry_after":bad})==0
                orphan=root/"cache"/"orphan.json"
                orphan.write_text('{"retry_after":null}')
                guide_cache.trim(orphan.parent)
                assert not orphan.exists()
            Path("future.xml").write_text(future)
            Path("current.xml").write_text(current)
            guide.build(prep,[("EPG Future","future.xml"),("EPG Current","current.xml")])
            mapping=json.loads(guide.MAP_FILE.read_text())[key]
            assert mapping["current_real_until"], mapping
            parsed=ET.fromstring(gzip.decompress(guide.GUIDE_OUTPUT.read_bytes()))
            assert any(p.findtext("title")=="Current listing" for p in parsed.findall("programme"))
        finally:
            run.REPO_ROOT,guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE=saved
            os.chdir(old)

def test_scoped_build():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);old=os.getcwd();os.chdir(root)
        saved=(run.REPO_ROOT,guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE)
        try:
            run.REPO_ROOT=root
            guide.GUIDE_OUTPUT=Path("out.gz");guide.MAP_FILE=Path("map.json");guide.EVENTS_FILE=Path("events.json");guide.META_FILE=Path("meta.json")
            now=dt.datetime.now(dt.timezone.utc)
            a=now-dt.timedelta(hours=1);b=now+dt.timedelta(hours=4)
            source='<tv><channel id="a"><display-name>Channel A</display-name></channel><programme channel="a" start="'+a.strftime("%Y%m%d%H%M%S")+' +0000" stop="'+b.strftime("%Y%m%d%H%M%S")+' +0000"><title>Fixture</title></programme></tv>'
            Path("local.xml").write_text(source)
            entries=[[0,'#EXTINF:-1 tvg-id="a",Channel A',f'https://example.invalid/{i}',[]] for i in range(120)]
            prep={"sources":[["Test","local.m3u"]],"source_epg":{},"entries":entries}
            epg=[("EPG Fixture","local.xml")]
            st=time.monotonic();guide.build(prep,epg);full=time.monotonic()-st;full_size=guide.GUIDE_OUTPUT.stat().st_size
            keep={r[2] for r in entries[:20]}
            st=time.monotonic();guide.build(prep,epg,emit_keys=keep);scoped=time.monotonic()-st;scoped_size=guide.GUIDE_OUTPUT.stat().st_size
            xml=ET.fromstring(gzip.decompress(guide.GUIDE_OUTPUT.read_bytes()))
            assert {x.get("id") for x in xml.findall("channel")}=={run.stable_id(k) for k in keep}
            assert len(__import__("json").loads(guide.MAP_FILE.read_text()))==120
            assert scoped_size<full_size
            print(f"Synthetic benchmark: 120 candidates, 20 emitted; full {full:.3f}s/{full_size} bytes; scoped {scoped:.3f}s/{scoped_size} bytes")
        finally:
            run.REPO_ROOT,guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE=saved
            os.chdir(old)

def test_execute_full_reuse_incremental():
    import json
    import shutil
    import validate_publication as vp
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);old=os.getcwd();os.chdir(root)
        saved=(run.REPO_ROOT,run.SOURCES_FILE,run.OUTPUT,guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE)
        try:
            run.REPO_ROOT=root;run.SOURCES_FILE=Path("playlists.txt");run.OUTPUT=Path("ledger.m3u")
            guide.GUIDE_OUTPUT=Path("ledger.xml.gz");guide.MAP_FILE=Path(".schedule/epg-map.json");guide.EVENTS_FILE=Path(".schedule/events.json");guide.META_FILE=Path(".schedule/guide-meta.json")
            now=dt.datetime.now(dt.timezone.utc);a=now-dt.timedelta(hours=1);b=now+dt.timedelta(hours=12)
            keys=["https://example.invalid/a","https://example.invalid/b"]
            def entry(k):
                return f'#EXTINF:-1 tvg-type="live" group-title="News" tvg-id="{run.stable_id(k)}",Channel {k[-1].upper()}\n{k}\n'
            def xml(k):
                c=k[-1];return f'<channel id="{c}"><display-name>Channel {c.upper()}</display-name></channel><programme channel="{c}" start="{a:%Y%m%d%H%M%S} +0000" stop="{b:%Y%m%d%H%M%S} +0000"><title>Actual News</title></programme>'
            Path("local.xml").write_text("<tv>"+"".join(xml(k) for k in keys)+"</tv>")
            run.SOURCES_FILE.write_text("EPG Fixture | local.xml\n")
            run.OUTPUT.write_text("#EXTM3U\n"+entry(keys[0]))
            work=Path("work");work.mkdir()
            prep={"sources":[["Test","local.m3u"]],"source_epg":{},"entries":[[0,f'#EXTINF:-1 tvg-id="{k[-1]}",Channel {k[-1].upper()}',k,[]] for k in keys]}
            (work/"prep.json").write_text(json.dumps(prep))
            with patch.object(run,"load_health",return_value={}), patch.object(run,"CHECK_LINKS",True):
                assert guide_sync.execute(work)
                first=vp.validate(run.OUTPUT,guide.GUIDE_OUTPUT,strict=True)
                assert first["channels"]==first["guide_channels"]==1
                shutil.copyfile(guide.GUIDE_OUTPUT,work/"previous-guide.xml.gz")
                Path(".schedule/publication.json").write_text(json.dumps({"guide_sha256":vp.digest(guide.GUIDE_OUTPUT)}))
                (work/"guide-built").unlink()
                assert not guide_sync.execute(work)
                (work/"results-0.json").write_text(json.dumps({keys[1]:[run.ALIVE,"fixture"]}))
                assert guide_sync.execute(work)
                run.OUTPUT.write_text("#EXTM3U\n"+"".join(entry(k) for k in keys))
                second=vp.validate(run.OUTPUT,guide.GUIDE_OUTPUT,strict=True)
                assert second["channels"]==second["guide_channels"]==2 and second["current_real_guide_channels"]==2
                assert json.loads(guide.META_FILE.read_text()).get("incremental_at")
        finally:
            run.REPO_ROOT,run.SOURCES_FILE,run.OUTPUT,guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE=saved
            os.chdir(old)

def test_expired_real_keys():
    now=dt.datetime(2026,12,6,7,tzinfo=dt.timezone.utc)
    keys=["https://example.invalid/"+x for x in ("expired","fresh","generic","excluded")]
    prep={"entries":[[0,'#EXTINF:-1 tvg-id="fixture",Fixture '+str(i),k,[]] for i,k in enumerate(keys)]}
    oldmap={keys[0]:{"verified":True,"current_real_until":"2026-12-06T06:59:00+00:00"},
            keys[1]:{"verified":True,"current_real_until":"2026-12-06T08:00:00+00:00"},
            keys[2]:{"verified":False,"current_real_until":""},
            keys[3]:{"verified":True,"current_real_until":"2026-12-06T06:00:00+00:00"}}
    with patch.object(guide,"priority_network",return_value=False):
        assert guide_sync.expired_real_keys(prep,set(keys[:3]),oldmap,now)=={keys[0]}

if __name__=="__main__":
    test_expired_real_keys();test_prune();test_fuzzy();test_incremental();test_schedule();test_source_cache();test_cache_resilience_and_current_match();test_scoped_build();test_execute_full_reuse_incremental()
    print("Guide scope, idempotence, matching and time cache tests passed.")
