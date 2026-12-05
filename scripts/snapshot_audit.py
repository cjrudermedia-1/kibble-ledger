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
    args=p.parse_args()
    path=Path(args.playlist)
    raw=path.read_bytes()
    entries=run.parse(raw.decode("utf-8-sig"))
    original={}
    for title,url in run.read_sources():
        cache=run.CACHE_DIR/run.cache_name(title,url)
        if cache.exists():
            for e in run.parse(cache.read_text(encoding="utf-8-sig",errors="replace")):
                original.setdefault(e.url.split("|",1)[0],e)
    guide=events.load_json(Path(".schedule/epg-map.json"))
    schedule_data=events.load_json(Path(".schedule/espn.json"))
    asof=events.parse_iso(args.as_of) or events.parse_iso(schedule_data.get("fetched","")) or dt.datetime.now(dt.timezone.utc)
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
        ev=events.find_event(n,[],sched,asof) if old!="Not Working" else None
        new="Not Working" if old=="Not Working" else ev["label"] if ev else d["category"]
        # Preserve exact output identity. Do not fabricate a newly matched guide.
        if not info.get("verified"):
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
                    "limitations":["Offline category preview, not a generated production playlist.",
                                   "No fresh upstream EPG identity or playback verification.",
                                   "Legacy EPG live evidence deliberately excluded; only independently schedule-matched event names may be promoted."]})
    Path(args.out,"summary.json").write_text(json.dumps(summary,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps(summary,indent=2,sort_keys=True))
    if summary["stable_id_mismatches"] or len(ids)!=len(set(ids)):
        raise SystemExit("Identity invariant failed")

if __name__=="__main__":
    main()
