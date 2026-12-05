"""Read-only review of all configured sources and genuine priority guide listings.
No stream playback assertion or publication. Generated data remain in work/.
"""
import csv
import datetime as dt
import gzip
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
import run
import guide
import events
import categories
import taxonomy

def main():
    out=Path("work/preference-preview").resolve()
    out.mkdir(parents=True,exist_ok=True)
    previous=run.parse(run.OUTPUT.read_text(encoding="utf-8"))
    old={e.url.split("|",1)[0]:e for e in previous}
    prep=run.stage_fetch()
    if not prep:raise RuntimeError("Could not fetch configured sources")
    summary={"sources":[{"label":label,"status":prep["status"][i],"raw_entries":prep["found"][i]} for i,(label,url) in enumerate(prep["sources"])],
             "eligible_after_exclusions_and_dedup":len(prep["entries"]),"excluded":prep["excluded"]}
    required={"STREAM: HBO","Kilirushi US","IPTV-org US pinned","PremiumTV USA","BuiCong OTT"}
    seen={r["label"] for r in summary["sources"] if not r["status"].startswith("FAILED, no")}
    if required-seen:raise RuntimeError("Requested source could not be loaded: "+str(sorted(required-seen)))
    decisions=prep["decisions"]
    rules=run.read_exclusions()
    targets=[]
    priority=[]
    locals_count=0;geo_count=0;name_changes=0
    for order,e in run.prep_entries(prep):
        key=e.url.split("|",1)[0]
        cid=run.stable_id(key)
        d=decisions[cid]
        if any(run.is_excluded(rules,prep["sources"][order][0],g,e.name) for g in (d["category"],d.get("source_group",""),d.get("legacy_group",""),"Spanish" if d.get("language")=="es" else "")):
            raise RuntimeError("Excluded candidate survived initial filtering")
        if d["category"] in ("Local News","Radio & Audio","TV Series"):
            raise RuntimeError("Retired category survived")
        if d["category"]=="Local Stations":
            locals_count+=1
            if d["geography"].get("market") and d["geography"].get("state"):
                geo_count+=1
            if taxonomy.local_display_name(e.name,d)!=e.name:name_changes+=1
        # All formerly published networks plus newly proposed general networks
        # and the user-named comedy channel, using their original tvg-id.
        if d["category"]=="General TV Networks" or taxonomy.norm(taxonomy.plain_name(e.name)) in ("comedy central united states","comedy central"):
            priority.append((order,e))
        if key in old and (old[key].attr("group-title")=="General TV Networks" or taxonomy.norm(taxonomy.plain_name(old[key].name)) in ("comedy central united states","comedy central")):
            targets.append((order,e))
    chosen={e.url.split("|",1)[0]:(order,e) for order,e in priority+targets}
    guide.GUIDE_OUTPUT=out/"priority.xml.gz";guide.MAP_FILE=out/"priority-map.json"
    guide.EVENTS_FILE=out/"events.json";guide.META_FILE=out/"meta.json"
    sub=dict(prep,entries=[[order,e.extinf,e.url,e.options] for order,e in chosen.values()])
    guide.build(sub,guide.read_epg_lines())
    mapping=events.load_json(guide.MAP_FILE)
    counts={}
    now=events.utcnow()
    with gzip.open(guide.GUIDE_OUTPUT,"rb") as f:
        root=None
        for typ,el in ET.iterparse(f,events=("start","end")):
            if typ=="start":
                if root is None:root=el
                continue
            if el.tag=="programme":
                cid=el.get("channel")
                generic="No listings available for this channel" in (el.findtext("desc") or "")
                q=counts.setdefault(cid,[0,0,0])
                q[int(generic)]+=1
                a,b=guide.parse_time(el.get("start","")),guide.parse_time(el.get("stop",""))
                if not generic and a and b and a<=now<b:q[2]+=1
                root.clear()
            elif el.tag=="channel":root.clear()
    rows=[]
    for key,(order,e) in chosen.items():
        cid=run.stable_id(key);i=mapping.get(key,{})
        r=counts.get(cid,[0,0,0])
        rows.append({"channel":old[key].name if key in old else e.name,"source":prep["sources"][order][0],"id":cid,
                     "source_tvg_id":e.attr("tvg-id"),"guide_id":i.get("guide_id",""),"guide_source":i.get("source",""),
                     "real_programmes":r[0],"generic_programmes":r[1],"real_now":r[2],
                     "previously_published":key in old})
    with (out/"priority-epg.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else ["channel"]);w.writeheader();w.writerows(rows)
    summary.update(priority_channels=len(rows),priority_real=sum(x["real_programmes"]>0 for x in rows),
                   previous_priority=sum(x["previously_published"] for x in rows),
                   previous_priority_real=sum(x["previously_published"] and x["real_programmes"]>0 for x in rows),
                   local_candidates=locals_count,verified_market_candidates=geo_count,local_name_changes=name_changes,
                   missing_real=[x["channel"] for x in rows if x["previously_published"] and not x["real_programmes"]])
    (out/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
    for path in (guide.GUIDE_OUTPUT,guide.MAP_FILE,guide.EVENTS_FILE,guide.META_FILE):
        path.unlink(missing_ok=True)
    print(json.dumps(summary,indent=2))
if __name__=="__main__":main()
