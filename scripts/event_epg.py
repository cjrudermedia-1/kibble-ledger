"""Append final Live-group event clocks to XMLTV descriptions, idempotently.

The final M3U is the source of event identity, evidence and selected programme.
No inferred UTC offset, invented start, or replacement of upstream description.
"""
from __future__ import annotations
import argparse
import datetime as dt
import gzip
import json
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
import events
import event_time
import guide
import input_safety
import run

PREFIX = "Event start time: "
SUFFIX_RE = re.compile(
    r"(?:\n\n|^)" + re.escape(PREFIX) +
    r"(?:\d{1,2}:\d{2} [AP]M CT \([A-Z][a-z]{2} \d{1,2}, \d{4}\)"
    r"(?: \[(?:guide-listed|provider-listed, unverified|previously listed, unverified)\])?"
    r"|Unavailable \(CT\))\.\Z")
GENERIC = "No listings available for this channel"

def plan(playlist):
    text=Path(playlist).read_text(encoding="utf-8-sig")
    enabled='x-ledger-event-start="1"' in text.splitlines()[0] if text else False
    entries={}
    for e in run.parse(text):
        if not e.attr("group-title").startswith("Live: "):
            continue
        source=e.attr("x-event-time-source")
        if not source and not enabled:
            continue  # pre-migration public pair
        start=events.parse_iso(e.attr("x-event-start"))
        reference=events.parse_iso(e.attr("x-event-reference"))
        if source not in ("schedule","guide","provider","retained","unknown") or not reference:
            raise ValueError("Missing or invalid Live event time metadata")
        if (source=="unknown") != (start is None):
            raise ValueError("Inconsistent Live event time metadata")
        entries[e.attr("tvg-id")]={
            "start":start, "source":source,"reference":reference,
            "stop":events.parse_iso(e.attr("x-event-stop")),
            "anchor":events.parse_iso(e.attr("x-event-programme-start")),
            "anchor_title":e.attr("x-event-programme-title"),
            "title":e.attr("x-event-title"),"feed":e.attr("x-event-feed")=="yes"}
    return enabled, entries

def line(info):
    start=info["start"]
    if start is None:
        return PREFIX+"Unavailable (CT)."
    local=start.astimezone(event_time.CT)
    date=f"{local:%b} {local.day}, {local.year}"
    label={"guide":" [guide-listed]", "provider":" [provider-listed, unverified]",
           "retained":" [previously listed, unverified]"}.get(info["source"],"")
    return PREFIX+event_time.time_label(start)+f" ({date})"+label+"."

def title_key(title, reference):
    title=re.sub(r"^(?:LIVE|REPLAY):\s*","",title,flags=re.I)
    title=events.central_label(title,reference,True)
    return events.taxonomy.norm(title)

def same_event_title(title, expected, reference):
    if not title or not expected:
        return False
    a,b=title_key(title,reference),title_key(expected,reference)
    if a==b:
        return True
    def sides(s):
        pieces=re.split(r"\b(?:versus|vs|at|v)\b",s,maxsplit=1)
        return sorted(x.strip() for x in pieces) if len(pieces)==2 and all(x.strip() for x in pieces) else []
    return bool(sides(a) and sides(a)==sides(b))

def expected(el, entries):
    info=entries.get(el.get("channel",""))
    if not info:
        return None
    st,en=guide.parse_time(el.get("start","")),guide.parse_time(el.get("stop",""))
    if not st or not en or en<=st:
        return None
    titles=[t.text or "" for t in el.findall("title")]
    start,ref=info["start"],info["reference"]
    if info["anchor"]==st and any(same_event_title(t,info["anchor_title"],st) for t in titles):
        return line(info)
    if any(t.upper().startswith("REPLAY:") for t in titles):
        return None
    generic=any(GENERIC in "".join(d.itertext()) for d in el.findall("desc"))
    if info["feed"] and generic:
        if start is None:
            return line(info) if st<=ref<en else None
        # Generic blocks describe the event feed, not real programming.
        # Include the current block before the start and the event window,
        # without placing a future event time on unrelated real listings.
        stop=info["stop"]
        if not stop or stop<=start:
            stop=start+dt.timedelta(hours=events.MAX_EVENT_HOURS)
        lower=min(start,ref)
        if st<stop and en>lower:
            return line(info)
    if start and st<=start+dt.timedelta(hours=1) and en>start-dt.timedelta(hours=1):
        if any(same_event_title(t,info["title"],st) for t in titles):
            return line(info)
    if start is None and info["feed"] and st<=ref<en and any(same_event_title(t,info["title"],st) for t in titles):
        return line(info)
    return None

def desc_slot(desc):
    # XMLTV desc normally contains only text. Preserve any existing children.
    return (desc[-1],"tail") if len(desc) else (desc,"text")

def existing_suffix(desc):
    node,attr=desc_slot(desc)
    m=SUFFIX_RE.search(getattr(node,attr) or "")
    return m.group().lstrip("\n") if m else None

def update_programme(el,wanted):
    changed=False
    descs=el.findall("desc")
    for desc in descs:
        node,attr=desc_slot(desc)
        old=getattr(node,attr) or ""
        m=SUFFIX_RE.search(old)
        base=old[:m.start()] if m else old
        new=base+("\n\n" if base else "")+wanted if wanted else base
        if new!=old:
            setattr(node,attr,new)
            changed=True
        # Remove only an empty description previously created by this overlay.
        if m and not wanted and not base and not len(desc):
            el.remove(desc)
            changed=True
    if wanted and not descs:
        desc=ET.Element("desc",{"lang":"en"})
        desc.text=wanted
        index=0
        while index<len(el) and el[index].tag in ("title","sub-title"):
            index+=1
        el.insert(index,desc)
        changed=True
    return changed

def overlay(playlist, epg, prune=False, reserve=(), present=None):
    enabled,entries=plan(playlist)
    wanted_ids={e.attr('tvg-id') for e in run.parse(Path(playlist).read_text(encoding='utf-8-sig'))}|set(reserve) if prune else None
    path=Path(epg)
    changed=False
    matched=set()
    tmp=None
    try:
        fd,tmp=tempfile.mkstemp(prefix=".event-epg-",suffix=".gz",dir=path.parent)
        os.close(fd)
        with input_safety.BoundedXML(gzip.open(path,"rb")) as src, open(tmp,"wb") as raw, gzip.GzipFile(fileobj=raw,filename="",mode="wb",mtime=0,compresslevel=6) as out:
            depth=0
            root=None
            out.write(b'<?xml version="1.0" encoding="UTF-8"?>\n')
            for kind,el in ET.iterparse(src,events=("start","end")):
                if kind=="start":
                    depth+=1
                    if depth==1:
                        root=el
                        if el.tag!="tv":
                            raise ValueError("Invalid XMLTV root")
                        header=ET.tostring(ET.Element("tv",el.attrib),encoding="utf-8")
                        out.write(header[:-3]+b">\n")
                    continue
                if depth==2:
                    if wanted_ids is not None and el.tag in ("channel","programme"):
                        cid=el.get("id" if el.tag=="channel" else "channel","")
                        if cid not in wanted_ids:
                            changed=True
                            root.remove(el)
                            el.clear()
                            depth-=1
                            continue
                    if el.tag=="channel" and present is not None:
                        present.add(el.get("id",""))
                    if el.tag=="programme":
                        wanted=expected(el,entries)
                        if wanted:
                            matched.add(el.get("channel",""))
                        # Also remove previous Ledger suffixes from channels
                        # which no longer belong to Live or changed events.
                        if enabled or wanted:
                            changed=update_programme(el,wanted) or changed
                    el.tail=None
                    out.write(ET.tostring(el,encoding="utf-8")+b"\n")
                    root.remove(el)
                    el.clear()
                depth-=1
            out.write(b"</tv>\n")
        if changed:
            os.replace(tmp,path)
        return {"changed":changed,"live_channels":len(entries),"annotated_channels":len(matched),
                "unmatched_channels":len(set(entries)-matched)}
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--playlist",default="ledger.m3u")
    p.add_argument("--guide",default="ledger.xml.gz")
    p.add_argument("--prune",action="store_true")
    p.add_argument("--reserve-plan")
    a=p.parse_args()
    planpath=Path(a.reserve_plan) if a.reserve_plan else None
    inventory=json.loads(planpath.read_text()) if planpath and planpath.is_file() else {}
    reserve={run.stable_id(k) for k in inventory.get("reserve",[])}
    present=set()
    report=overlay(a.playlist,a.guide,prune=a.prune,reserve=reserve,present=present)
    if a.prune and inventory:
        inventory["emitted"]=[k for k in inventory.get("emitted",[]) if run.stable_id(k) in present]
        planpath.write_text(json.dumps(inventory,sort_keys=True,separators=(",",":"))+"\n")
    print(json.dumps(report),file=sys.stderr)
    if report["unmatched_channels"]:
        print("::warning::Some Live channels have no safely matching programme; no start time invented.",file=sys.stderr)
    print("changed" if report["changed"] else "unchanged")
if __name__=="__main__":
    main()
