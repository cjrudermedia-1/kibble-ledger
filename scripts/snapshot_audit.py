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
    programme_counts={}
    preview_coverage={}
    pair_validation={}
    rules=run.read_exclusions()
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
        import validate_publication as vp
        # The frozen source can predate stricter URL hygiene. Validate the actual
        # proposed candidate, keeping any rejected legacy entries in the audit.
        candidate=directory/"candidate.m3u"
        candidate_entries=[e for e in entries if run.input_safety.public_url(e.url.split("|",1)[0]) and e.name and e.attr("group-title")]
        accepted={e.attr("tvg-id") for e in candidate_entries}
        rejected=[e.attr("tvg-id") for e in entries if e.attr("tvg-id") not in accepted]
        if rejected:
            print("Legacy entries rejected by publication hygiene:",json.dumps(rejected))
        header=raw.decode("utf-8-sig").splitlines()[0]
        candidate.write_text(header+"\n"+"\n".join(e.render() for e in candidate_entries)+"\n",encoding="utf-8")
        # The current public playlist may contain final Live event metadata.
        # Exercise the same final overlay as production before strict validation.
        import event_epg
        event_epg.overlay(candidate,gd.GUIDE_OUTPUT,prune=True)
        pair_validation=vp.validate(candidate,gd.GUIDE_OUTPUT,strict=True)
        pair_validation["legacy_entries_rejected"]=len(rejected)
        candidate.unlink()
        print("Actual generated guide and frozen playlist integrity:",json.dumps(pair_validation,sort_keys=True))
        guide=events.load_json(gd.MAP_FILE)
        listings=events.load_json(gd.EVENTS_FILE).get("channels",{})
        import gzip
        import xml.etree.ElementTree as ET
        with gzip.open(gd.GUIDE_OUTPUT,"rb") as stream:
            root=None
            for typ,el in ET.iterparse(stream,events=("start","end")):
                if typ=="start":
                    if root is None: root=el
                    continue
                if el.tag=="channel": root.clear()
                if el.tag=="programme":
                    counts=programme_counts.setdefault(el.get("channel"),[0,0])
                    generic="No listings available for this channel" in (el.findtext("desc") or "")
                    counts[int(generic)]+=1
                    root.clear()
        preview_coverage={"real_only":sum(a>0 and b==0 for a,b in programme_counts.values()),"mixed":sum(a>0 and b>0 for a,b in programme_counts.values()),"generic_only":sum(a==0 and b>0 for a,b in programme_counts.values()),"non_placeholder_programmes":sum(a for a,b in programme_counts.values()),"placeholder_programmes":sum(b for a,b in programme_counts.values())}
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
        d=categories.classify(n,group,(info.get("genre_minutes") or info.get("genres")) if info.get("verified") else None,key,gid)
        d["source_group"]=group
        d["legacy_group"]=categories.legacy_categorize(n,group,info.get("genres"),key)
        old=e.attr("group-title")
        ev=events.find_event(n,listings.get(key,[]),sched,asof,group) if old!="Not Working" else None
        new="Not Working" if old=="Not Working" else ev["label"] if ev else d["category"]
        if new=="Sports - Events":new=events.taxonomy.event_group(n,d)
        # Preserve exact output identity. Do not fabricate a newly matched guide.
        if not args.refresh_guide and not info.get("verified"):
            info=dict(info,method="legacy map: needs upstream revalidation",confidence=0,verified=False)
        r=audit.row(e,old,new,d,info,ev or {})
        proposed=run.normalized_channel_name(e,ev,d,asof)
        proposed=events.taxonomy.local_display_name(proposed,d)
        r.update(old_channel=e.name,new_channel=proposed,time_label_changed=proposed!=e.name)
        source=sources[source_order[key]][0] if key in source_order else e.attr("source")
        r["source_exclusion"]=bool(run.is_excluded(rules,source,group,n))
        r["legacy_exclusion"]=bool(run.is_excluded(rules,source,d["legacy_group"],n))
        r["new_exclusion"]=bool(run.is_excluded(rules,source,d["category"],n) or (d.get("language")=="es" and run.is_excluded(rules,source,"Spanish",n)))
        counts=programme_counts.get(e.attr("tvg-id"))
        if counts is not None:
            r["new_non_placeholder_programmes"],r["new_placeholder_programmes"]=counts
        rows.append(r)
        ids.append(e.attr("tvg-id"))
        if old.startswith("Live:") and not ev:
            r["reason"] += "; prior live state not independently verified; restored base category"
    summary=audit.write_rows(args.out,rows)
    summary.update({"playlist_sha256":hashlib.sha256(raw).hexdigest(),"as_of":asof.isoformat(),
                    "snapshot_entries":len(entries),"unique_ids":len(set(ids)),
                    "stable_id_mismatches":sum(e.attr("tvg-id")!=run.stable_id(e.url.split("|",1)[0]) for e in entries),
                    "cached_source_matches":sum(e.url.split("|",1)[0] in original for e in entries),
                    "preserved_display_names":sum(not r["time_label_changed"] for r in rows),"preserved_stream_urls":len(entries),
                    "time_labels_changed":sum(r["time_label_changed"] for r in rows),
                    "remaining_eastern_labels":sum(bool(events.event_time.ONLY.search(r["new_channel"]) and __import__("re").search(r"\b(?:ET|EST|EDT)\b",r["new_channel"])) for r in rows),
                    "fresh_epg_methods":fresh_methods,"preview_epg_coverage":preview_coverage,"pair_validation":pair_validation,
                    "excluded_candidates":sum(r["source_exclusion"] or r["legacy_exclusion"] or r["new_exclusion"] for r in rows),
                    "new_exclusions_only":sum(r["new_exclusion"] and not (r["legacy_exclusion"] or r["source_exclusion"]) for r in rows),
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
