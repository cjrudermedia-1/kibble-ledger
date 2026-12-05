#!/usr/bin/env python3
"""Read-only replay of the frozen published playlist using saved source caches.
No playback, network requests, or upstream EPG refresh. Legacy EPG identity
cannot be proven from retargeted ids; all such rows are explicitly unverified.
"""
import argparse
import collections
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import run
import events
import categories
import audit

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--playlist",default="ledger.m3u")
    p.add_argument("--out",default="work/review-audit")
    p.add_argument("--as-of",default="")
    p.add_argument("--refresh-guide",action="store_true")
    args=p.parse_args()
    path=Path(args.playlist)
    raw=path.read_bytes()
    entries=run.parse(raw.decode("utf-8-sig"))
    original={}
    source_epg={}
    source_order={}
    sources=run.read_sources()
    for order,(title,url) in enumerate(sources):
        cache=run.CACHE_DIR/run.cache_name(title,url)
        if cache.exists():
            text=cache.read_text(encoding="utf-8-sig",errors="replace")
            header=next((l for l in text.splitlines() if l.startswith("#EXTM3U")),"")
            source_epg[order]=[v.strip() for value in run.EPG_RE.findall(header) for v in value.split(",") if v.strip()]
            for e in run.parse(text):
                key=e.url.split("|",1)[0]
                original.setdefault(key,e)
                source_order.setdefault(key,order)
    old_guide=events.load_json(Path(".schedule/epg-map.json"))
    guide=old_guide
    listings={}
    fresh_methods={}
    if args.refresh_guide:
        import guide as gd
        directory=Path(args.out).resolve()
        directory.mkdir(parents=True,exist_ok=True)
        gd.GUIDE_OUTPUT=directory/"preview.xml.gz"
        gd.MAP_FILE=directory/"preview-map.json"
        gd.META_FILE=directory/"preview-meta.json"
        gd.EVENTS_FILE=directory/"preview-events.json"
        prep={"sources":sources,"source_epg":source_epg,"entries":[]}
        for e in entries:
            key=e.url.split("|",1)[0]
            raw_entry=original.get(key,e)
            prep["entries"].append([source_order.get(key,0),raw_entry.extinf,e.url,raw_entry.options])
        fresh_methods=gd.build(prep,gd.read_epg_lines())
        guide=events.load_json(gd.MAP_FILE)
        listings=events.load_json(gd.EVENTS_FILE).get("channels",{})
        for pth in (gd.GUIDE_OUTPUT,gd.MAP_FILE,gd.META_FILE,gd.EVENTS_FILE):
            pth.unlink(missing_ok=True)
    schedule_data=events.load_json(Path(".schedule/espn.json"))
    asof=events.parse_iso(args.as_of) or (dt.datetime.now(dt.timezone.utc) if args.refresh_guide else events.parse_iso(schedule_data.get("fetched",""))) or dt.datetime.now(dt.timezone.utc)
    events.utcnow=lambda: asof
    sched=events.Schedule(schedule_data)
    rows=[]
    ids=[]
    for e in entries:
        key=e.url.split("|",1)[0]
        orig=original.get(key)
        n=orig.name if orig else e.name
        group=orig.attr("group-title") if orig else ""
        gid=orig.attr("tvg-id") if orig else ""
        info=guide.get(key,{}) or {}
        d=categories.classify(n,group,info.get("genres") if info.get("verified") else None,key,gid)
        d["source_group"]=group
        d["legacy_group"]=categories.legacy_categorize(n,group,info.get("genres"),key)
        old=e.attr("group-title")
        ev=events.find_event(n,listings.get(key,[]),sched,asof) if old!="Not Working" else None
        new="Not Working" if old=="Not Working" else ev["label"] if ev else d["category"]
        # Preserve exact output identity. Do not fabricate a newly matched guide.
        if not args.refresh_guide and not info.get("verified"):
            info=dict(info,method="legacy map: needs upstream revalidation",confidence=0,verified=False)
        r=audit.row(e,old,new,d,info,ev or {})
        rows.append(r)
        ids.append(e.attr("tvg-id"))
        if old.startswith("Live:") and not ev:
            r["reason"] += "; prior live state not independently verified; restored base category"
    summary=audit.write_rows(args.out,rows)
    summary.update({"playlist_sha256":hashlib.sha256(raw).hexdigest(),"as_of":asof.isoformat(),
                    "snapshot_entries":len(entries),"unique_ids":len(set(ids)),
                    "stable_id_mismatches":sum(e.attr("tvg-id")!=run.stable_id(e.url.split("|",1)[0]) for e in entries),
                    "cached_source_matches":sum(e.url.split("|",1)[0] in original for e in entries),
                    "preserved_display_names":len(entries),"preserved_stream_urls":len(entries),
                    "fresh_epg_methods":fresh_methods,
                    "limitations":["Category preview, not a generated production playlist; no playback check.",
                                   "New EPG matches use current upstream listings; baseline lacks original provider IDs." if args.refresh_guide else "No fresh upstream EPG identity verification.",
                                   "Legacy EPG live evidence deliberately excluded; only schedule or freshly matched guide evidence may promote Live."]})
    Path(args.out,"summary.json").write_text(json.dumps(summary,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps(summary,indent=2,sort_keys=True))
    print("Unresolved previously categorized examples (maximum 50):")
    for r in [r for r in rows if r["new_group"]=="Other" and r["old_group"]!="Other"][:50]:
        print(r["old_group"],"|",r["channel"],"|",r["reason"])
    if summary["stable_id_mismatches"] or len(ids)!=len(set(ids)):
        raise SystemExit("Identity invariant failed")

if __name__=="__main__":
    main()
