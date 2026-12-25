"""Validate the actual published M3U and XMLTV pair, not just classification decisions."""
from __future__ import annotations
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
import run
import guide
import input_safety
import event_epg

def digest(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for data in iter(lambda:f.read(1024*1024),b""):
            h.update(data)
    return h.hexdigest()

LOOP_GROUPS = {"24/7 - Movies", "24/7 - Series"}
LOOP_EXCEPTIONS = {"Music", "Ambient & Relaxation", "Not Working"}

def validate_group(name,group):
    if re.match(r"^\s*EN\s*-",group,re.I) or group == "Sports - Events":
        raise ValueError("Deprecated publication group")
    if re.match(r"^\s*24/7\b",name,re.I):
        raise ValueError("Continuous channel marker must be last")
    loop = name.rstrip().endswith(" (24/7)")
    if group in LOOP_GROUPS and not loop:
        raise ValueError("Continuous channel group requires a trailing marker")
    if loop and group not in LOOP_GROUPS | LOOP_EXCEPTIONS:
        raise ValueError("Continuous channel is outside its designated group")

def validate(playlist,epg,expected_url="",now=None,strict=True,qa_path=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    text=Path(playlist).read_text(encoding="utf-8-sig")
    lines=text.splitlines()
    if not lines or not lines[0].startswith("#EXTM3U"):
        raise ValueError("Missing M3U header")
    if expected_url and set(run.EPG_RE.findall(lines[0]))!={expected_url}:
        raise ValueError("Unexpected playlist EPG URL")
    entries=run.parse(text)
    if not entries or len(entries)!=sum(x.startswith("#EXTINF") for x in lines):
        raise ValueError("Empty or incomplete M3U")
    if len(text.encode("utf-8"))>run.MAX_OUTPUT_BYTES:
        raise ValueError("M3U exceeds safe output size")
    ids=set(); urls=set(); group_counts=Counter()
    for e in entries:
        key=e.url.split("|",1)[0]
        try: u=urlsplit(key)
        except ValueError: raise ValueError("Invalid stream URL") from None
        cid=e.attr("tvg-id")
        if not input_safety.public_url(key):
            raise ValueError(f"Unsafe or unsupported stream URL for {cid or 'missing ID'}")
        if not e.name:
            raise ValueError(f"Missing channel name for {cid or 'missing ID'}")
        if not e.attr("group-title"):
            raise ValueError(f"Missing channel category for {cid or 'missing ID'}")
        if run.vod_reason(e) or e.attr("tvg-type")!="live" or not re.match(r"^#EXTINF:-1(?:\s|,)",e.extinf):
            raise ValueError(f"Non-live-TV entry for {cid}")
        if run.live_tv_group(e.attr("group-title"))!=e.attr("group-title"):
            raise ValueError(f"Noncanonical live-TV group for {cid}")
        validate_group(e.name,e.attr("group-title"))
        group_counts[e.attr("group-title")]+=1
        if cid!=run.stable_id(key) or cid in ids or key in urls:
            raise ValueError("Duplicate or inconsistent permanent channel identity")
        ids.add(cid); urls.add(key)
    overlay_enabled,event_plan=event_epg.plan(playlist)
    annotated=set(); annotated_known=set(); annotation_rows=0
    channel_ids=set(); programmes=Counter(); current=set(); actual=set()
    current_real=set(); real_counts=Counter(); generic_counts=Counter()
    current_titles={}; current_stops={}
    mappings=run.events.load_json(Path(".schedule/epg-map.json")) if qa_path else {}
    evidence=run.events.load_json(Path(".schedule/category-evidence.json")) if qa_path else {}
    priority_ids={e.attr("tvg-id"):e for e in entries if e.attr("group-title")=="General TV Networks" and run.events.taxonomy.norm(run.events.taxonomy.plain_name(e.name)) in ("cw","fox")}
    intervals={}; bad_intervals=0; overlap=0; root=None; total=0
    # A gzip CRC/truncation failure raises before the pair can be published.
    guide_bytes=Path(epg).stat().st_size
    if guide_bytes>run.MAX_OUTPUT_BYTES:raise ValueError("Guide exceeds safe output size")
    if guide_bytes>=75*1024*1024:print("::warning::Guide exceeds 75 MiB; scope and compression require attention",file=sys.stderr)
    elif guide_bytes>=50*1024*1024:print("::warning::Guide exceeds 50 MiB monitoring threshold",file=sys.stderr)
    with input_safety.BoundedXML(gzip.open(epg,"rb")) as f:
        for event,el in ET.iterparse(f,events=("start","end")):
            if event=="start":
                if root is None:
                    root=el
                    if root.tag!="tv":raise ValueError("Invalid XMLTV root")
                continue
            if el.tag=="channel":
                cid=el.get("id","")
                if not cid or cid in channel_ids:
                    raise ValueError("Missing or duplicate XMLTV channel ID")
                channel_ids.add(cid)
                root.clear()
            elif el.tag=="programme":
                cid=el.get("channel","")
                st=guide.parse_time(el.get("start",""))
                en=guide.parse_time(el.get("stop",""))
                if not cid or not st or not en or en<=st or not (el.findtext("title") or "").strip():
                    bad_intervals+=1
                    root.clear();continue
                total+=1;programmes[cid]+=1
                if overlay_enabled:
                    wanted=event_epg.expected(el,event_plan)
                    suffixes=[event_epg.existing_suffix(d) for d in el.findall("desc")]
                    if wanted:
                        if not suffixes or any(s!=wanted for s in suffixes):
                            raise ValueError(f"Missing or inconsistent event description suffix for {cid}")
                        annotated.add(cid); annotation_rows+=1
                        if event_plan[cid]["start"] is not None: annotated_known.add(cid)
                    elif any(suffixes):
                        raise ValueError(f"Stale event description suffix for {cid}")
                generic=any(event_epg.GENERIC in "".join(d.itertext()) for d in el.findall("desc"))
                if cid in ids:
                    (generic_counts if generic else real_counts)[cid]+=1
                    if st<=now<en:
                        current.add(cid)
                        if not generic:current_real.add(cid)
                        current_titles[cid]=el.findtext("title") or ""
                        current_stops[cid]=en.isoformat()
                if not generic:actual.add(cid)
                if cid in intervals and st<intervals[cid]:overlap+=1
                intervals[cid]=max(intervals.get(cid,en),en)
                root.clear()
    if not channel_ids or not total or set(programmes)-channel_ids:
        raise ValueError("Empty guide or programmes reference missing channels")
    missing=ids-channel_ids
    uncovered=ids-current
    if missing or uncovered:
        raise ValueError(f"Guide missing {len(missing)} playlist IDs and {len(uncovered)} current listings")
    if strict and (bad_intervals or overlap):
        raise ValueError(f"Invalid XMLTV intervals: {bad_intervals}; overlapping/out-of-order programmes: {overlap}")
    def qa_row(e):
        cid=e.attr("tvg-id")
        info=mappings.get(e.url.split("|",1)[0],{}) or {}
        decision=evidence.get(cid,{}) or {}
        return {"id":cid,"name":e.name,"group":e.attr("group-title"),"category_evidence":decision,
                "guide_method":info.get("method","unknown"),"guide_id":info.get("guide_id",""),
                "guide_source":info.get("source",""),"source_tvg_id":info.get("source_tvg_id",""),
                "guide_call_signs":info.get("guide_call_signs",[]),
                "guide_verified":bool(info.get("verified")),
                "real_programmes":real_counts[cid],"generic_programmes":generic_counts[cid],
                "current_real":cid in current_real,"current_title":current_titles.get(cid,""),
                "current_stop":current_stops.get(cid,"")}
    priority=[qa_row(e) for e in priority_ids.values()]
    if qa_path:
        rows=[qa_row(e) for e in entries]
        p=Path(qa_path);p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps({"checked_at":now.isoformat(),"channels":rows},ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
        for row in priority:
            if not row["current_real"] or not row["guide_verified"]:
                print(f"::warning::Priority network {row['name']} has no verified current real listing; next guide refresh retries.",file=sys.stderr)
    real_by_group=Counter(e.attr("group-title") for e in entries if e.attr("tvg-id") in current_real)
    return {"channels":len(ids),"guide_channels":len(channel_ids),"guide_bytes":guide_bytes,"real_guide_channels":len(ids&actual),
            "group_counts":dict(sorted(group_counts.items())),
            "current_real_by_group":dict(sorted(real_by_group.items())),
            "current_generic_by_group":{g:count-real_by_group[g] for g,count in sorted(group_counts.items())},
            "current_real_guide_channels":len(current_real),"current_generic_guide_channels":len(ids-current_real),
            "priority_networks":priority,
            "current_guide_channels":len(ids&current),"programmes":total,"invalid_intervals":bad_intervals,
            "overlaps":overlap,"playlist_sha256":digest(playlist),"guide_sha256":digest(epg),
            "live_event_channels":len(event_plan),"event_description_channels":len(annotated),
            "event_description_known_start_channels":len(annotated_known),
            "event_description_unmatched_channels":len(set(event_plan)-annotated),
            "event_description_programmes":annotation_rows}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--playlist",default="ledger.m3u")
    p.add_argument("--guide",default="ledger.xml.gz")
    p.add_argument("--expected-url",default=os.getenv("GUIDE_URL",""))
    p.add_argument("--legacy-guide",action="store_true")
    p.add_argument("--manifest")
    p.add_argument("--guide-commit",default="")
    p.add_argument("--source-commit",default="")
    args=p.parse_args()
    try:
        data=validate(args.playlist,args.guide,args.expected_url,strict=not args.legacy_guide,
                      qa_path=Path(args.manifest).with_name("channel-qa.json") if args.manifest else None)
        data.update(verified_at=dt.datetime.now(dt.timezone.utc).isoformat(),guide_commit=args.guide_commit,source_commit=args.source_commit)
        try:
            meta=json.loads(Path(".schedule/guide-meta.json").read_text(encoding="utf-8"))
            data["guide_built_at"]=dt.datetime.fromtimestamp(float(meta["built"]),dt.timezone.utc).isoformat()
        except (OSError,ValueError,KeyError,TypeError,OverflowError):
            data["guide_built_at"]=""
        if args.manifest:
            path=Path(args.manifest);path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        print(json.dumps(data,indent=2,sort_keys=True))
    except (ValueError,OSError,ET.ParseError,EOFError) as err:
        print(f"::error::Publication integrity check failed: {err}",file=sys.stderr)
        return 1
    return 0
if __name__=="__main__":sys.exit(main())
