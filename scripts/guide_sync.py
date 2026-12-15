"""Incremental EPG build using the last verified public guide and candidate metadata.

The first build after deployment is full. Later builds refresh changed/new identities,
retaining unchanged real programme data until the six-hour full refresh.
"""
from __future__ import annotations
import gzip
import hashlib
import json
import os
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from collections import Counter
import events
import guide
import input_safety
import run
import validate_publication

PLAN=Path(".schedule/guide-plan.json")

def fingerprints(prep, epg_lines):
    global_hash=hashlib.sha256(json.dumps([epg_lines,guide.GUIDE_FORMAT,guide.GUIDE_DAYS,
        guide.GENERIC_BLOCK_MIN,guide.MATCHING,guide.taxonomy.CONFIG,guide.taxonomy.DB_CATEGORIES,run.lineup_policy.CONFIG],
        sort_keys=True).encode()).hexdigest()
    own=prep.get("source_epg",{})
    records={}
    for order,e in run.prep_entries(prep):
        key=e.url.split("|",1)[0]
        data=[e.name,e.attr("tvg-id"),e.attr("tvg-url"),own.get(str(order),own.get(order,[]))]
        records[key]=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
    return global_hash,records

def read_results(work):
    out={}
    for p in sorted(Path(work).glob("results-*.json")):
        try:out.update(json.loads(p.read_text()))
        except (OSError,ValueError,TypeError):continue
    return out

def scope(prep,results,previous,health,now=None):
    now=time.time() if now is None else now
    out=set()
    for _,e in run.prep_entries(prep):
        key=e.url.split("|",1)[0]
        h=health.get(key,{})
        verdict=(results.get(key) or [None])[0]
        # Conservative superset: prior published/recent, any pass, and dedicated
        # events eligible for early insertion. Final publish prunes exact IDs.
        if verdict==run.VOD or (h.get("vod") and verdict!=run.ALIVE):continue
        if not run.CHECK_LINKS or key in previous or verdict==run.ALIVE or run.is_good(h.get("h","")) or now-int(h.get("ok",0))<run.KEEP_LISTED_H*3600 or events.is_event_feed(e.name):
            out.add(key)
    return out

def choose_mode(old,global_hash,records,emitted,previous,oldmap,oldmeta,now):
    if not old or old.get("global")!=global_hash or not oldmap or not oldmeta:
        return "full",set(records)
    age=now-float(oldmeta.get("built",0))
    if age<0 or age>=guide.GUIDE_REFRESH_H*3600:
        return "full",set(records)
    prior=old.get("records",{})
    changed={k for k,v in records.items() if prior.get(k)!=v or k not in oldmap}
    affected=changed|(emitted-previous)
    if len(affected)>max(1000,len(records)//3):
        return "full",set(records)
    return ("incremental" if affected else "reuse"),affected

def merge_xml(old,new,dest,keep,replace):
    """Retain old unchanged programme bytes semantically; new IDs replace old."""
    with tempfile.TemporaryFile(mode="w+b") as programmes, open(dest,"wb") as raw, gzip.GzipFile(fileobj=raw,filename="",mode="wb",mtime=0,compresslevel=6) as out:
        out.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="ledger">\n')
        for path,allowed in ((old,keep-replace),(new,replace)):
            with input_safety.BoundedXML(gzip.open(path,"rb")) as f:
                root=None;depth=0
                for event,el in ET.iterparse(f,events=("start","end")):
                    if event=="start":
                        depth+=1
                        if depth==1:
                            root=el
                            if root.tag!="tv":raise ValueError("Invalid guide root")
                        continue
                    if depth==2:
                        cid=el.get("id" if el.tag=="channel" else "channel","")
                        if cid in allowed and el.tag in ("channel","programme"):
                            el.tail=None
                            (out if el.tag=="channel" else programmes).write(ET.tostring(el,encoding="utf-8")+b"\n")
                        root.remove(el);el.clear()
                    depth-=1
        programmes.seek(0);shutil.copyfileobj(programmes,out)
        out.write(b"</tv>\n")

def write_json(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,sort_keys=True,separators=(",",":"))+"\n")

def expired_real_keys(prep, selected, oldmap, now):
    affected=set()
    for _,e in run.prep_entries(prep):
        key=e.url.split("|",1)[0]
        if key not in selected:continue
        prior=oldmap.get(key,{})
        coverage=events.parse_iso(prior.get("current_real_until",""))
        priority=guide.priority_network(e.name,e.attr("tvg-id"))
        if (priority or prior.get("verified") or guide.boomerang_classic(key, e.attr("tvg-id"))) and (not coverage or coverage<=now):
            affected.add(key)
    return affected

def event_refresh_keys(prep, selected, trigger):
    if trigger != "boomerang":
        return set()
    return {e.url.split("|",1)[0] for _,e in run.prep_entries(prep)
            if e.url.split("|",1)[0] in selected
            and guide.boomerang_classic(e.url.split("|",1)[0], e.attr("tvg-id"))}

def execute(work):
    work=Path(work)
    prep=json.loads((work/"prep.json").read_text())
    epg_lines=guide.read_epg_lines()
    gh,records=fingerprints(prep,epg_lines)
    previous={e.url.split("|",1)[0] for e in run.parse(run.OUTPUT.read_text(encoding="utf-8"))} if run.OUTPUT.exists() else set()
    oldpath=work/"previous-guide.xml.gz"
    manifest=events.load_json(Path(".schedule/publication.json"))
    old_ok=oldpath.is_file() and validate_publication.digest(oldpath)==manifest.get("guide_sha256")
    oldmap=events.load_json(guide.MAP_FILE);oldmeta=events.load_json(guide.META_FILE)
    oldevents=events.load_json(guide.EVENTS_FILE)
    if oldevents.get("format")!=2 or not isinstance(oldevents.get("channels"),dict):old_ok=False
    oldplan=events.load_json(PLAN)
    selected=scope(prep,read_results(work),previous,run.load_health())
    if not selected:raise ValueError("No candidate guide scope")
    # The guide plan and public guide must refer to the same validated pair.
    # A missing/invalid cache or expired evidence causes a full rebuild.
    inventory=set(oldplan.get("emitted",[])) if old_ok and "emitted" in oldplan else previous
    mode,affected=choose_mode(oldplan if old_ok else {},gh,records,selected,inventory,oldmap,oldmeta,time.time())
    # Refresh selected channels whose previously verified real coverage expired,
    # not just priority networks. Otherwise unchanged identities can degrade to
    # generic coverage until the next full refresh.
    if mode!="full":
        affected.update(expired_real_keys(prep, selected, oldmap, events.utcnow()))
        affected.update(event_refresh_keys(prep, selected, os.getenv("GUIDE_TRIGGER", "")))
        if affected:mode="incremental"
    run.log(f"guide plan: {mode}; {len(selected)} likely publishable; {len(affected)} identities to refresh")
    if mode=="reuse":return False
    if mode=="full":
        guide.build(prep,epg_lines,emit_keys=selected)
    else:
        subset=dict(prep,entries=[r for r in prep["entries"] if r[2].split("|",1)[0] in affected])
        guide.build(subset,epg_lines,emit_keys=selected&affected,
            allow_empty_matches=not any(oldmap.get(k,{}).get("verified") for k in affected
                if k != guide.BOOMERANG_STREAM))
        freshmap=events.load_json(guide.MAP_FILE)
        freshevents=events.load_json(guide.EVENTS_FILE)
        keepids={run.stable_id(k) for k in selected}
        replaced={run.stable_id(k) for k in selected&affected}
        tmp=work/"merged-guide.xml.gz"
        merge_xml(oldpath,guide.GUIDE_OUTPUT,tmp,keepids,replaced)
        tmp.replace(guide.GUIDE_OUTPUT)
        mergedmap={k:v for k,v in oldmap.items() if k in records and k not in affected}
        mergedmap.update(freshmap)
        merged_events={k:v for k,v in oldevents.get("channels",{}).items() if k in records and k not in affected}
        merged_events.update(freshevents.get("channels",{}))
        write_json(guide.MAP_FILE,mergedmap)
        # Never relabel old evidence as newly downloaded.
        write_json(guide.EVENTS_FILE,{"format":2,"built":oldevents.get("built",freshevents.get("built","")),"channels":merged_events})
        methods=Counter(v.get("method","generic") for v in mergedmap.values())
        write_json(guide.META_FILE,dict(oldmeta,plan=guide.plan_hash(prep,epg_lines),methods=methods,incremental_at=int(time.time())))
    reserve={k for _,e in run.prep_entries(prep) if events.is_event_feed(e.name) for k in [e.url.split("|",1)[0]]}
    write_json(PLAN,{"global":gh,"records":records,"emitted":sorted(selected),"reserve":sorted(reserve&selected)})
    (work/"guide-built").write_text("1")
    return True

if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--work",default="work");a=p.parse_args()
    execute(a.work)
