"""Read-only audit against current published playlist and cached source metadata."""
import json
import collections
from pathlib import Path
import run
import categories
import lineup_policy as lp
import events

def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate")
    parser.add_argument("--guide",default="work/previous-guide.xml.gz")
    args=parser.parse_args()
    original_text=run.OUTPUT.read_text(encoding="utf-8")
    existing=run.parse(original_text)
    raw={}; source_order={}
    sources=run.read_sources()
    for i,(title,url) in enumerate(sources):
        p=run.find_cache(title,url)
        if p and p.exists():
            for e in run.parse(p.read_text(encoding="utf-8",errors="replace")):
                k=e.url.split("|",1)[0]
                if k not in raw:raw[k]=e;source_order[k]=i
    health=run.load_health()
    guide=events.load_json(Path(".schedule/epg-map.json"))
    kept=[];decisions={};excluded=collections.Counter();examples=[];moves=[];renamed=0;before_groups=collections.Counter(e.attr("group-title") for e in existing)
    for e in existing:
        k=e.url.split("|",1)[0]; original=raw.get(k,e); g=original.attr("group-title")
        info=guide.get(k,{})
        d=categories.classify(lp.display_name(original.name),g,info.get("genre_minutes") if info.get("verified") else None,k,original.attr("tvg-id"))
        d=lp.classify(original.name,g,d,original.attr("tvg-id"));d["source_group"]=g
        decisions[e.attr("tvg-id")]=d
        why=lp.exclusion_reason(original.name,g,original.attr("tvg-id"),d)
        if why:
            excluded[why]+=1
            examples.append({"id":e.attr("tvg-id"),"name":e.name,"reason":why});continue
        oldgroup=e.attr("group-title")
        if not oldgroup.startswith("Live:") and oldgroup!="Not Working":
            newgroup=run.live_tv_group(d["category"])
            if newgroup!=oldgroup:moves.append({"id":e.attr("tvg-id"),"name":e.name,"old":oldgroup,"new":newgroup})
            run.set_attr(e,"group-title",newgroup)
        run.set_attr(e,"group-title",lp.published_group(original.name,e.attr("group-title"),d))
        n=lp.published_name(e.name,e.attr("source"),lp.loop(original.name,g))
        renamed+=n!=e.name;e.rename(n)
        kept.append((source_order.get(k,0),e))
    schedules=lp.guide_evidence(kept,args.guide)
    selected,dropped,families=lp.select(kept,raw,decisions,guide,health,{e.url.split("|",1)[0] for e in existing},schedules=schedules)
    after_groups=collections.Counter(e.attr("group-title") for _,e in selected)
    assert all(not lp.EN_PREFIX.match(e.name) and not lp.LOOP_PREFIX.match(e.name) for _,e in selected)
    assert all(not e.attr("group-title").lower().startswith("en -") for _,e in selected)
    summary={"baseline":len(existing),"after":len(selected),"removed_total":len(existing)-len(selected),
             "international":dict(excluded),"duplicates_removed":len(dropped),"families_capped":len(families),
             "schedule_fingerprints":len(schedules),
             "caps_by_reason":dict(collections.Counter(f["cap_reason"] for f in families)),
             "singleton_family_removals":sum(len(f["removed"]) for f in families if f["cap"]==1),
             "two_slot_family_removals":sum(len(f["removed"]) for f in families if f["cap"]==2),
             "EN_or_loop_prefix_normalized":renamed,"category_changes":len(moves),"before_groups":dict(before_groups),
             "after_groups":dict(after_groups),"raw_source_matches":sum(e.url.split("|",1)[0] in raw for e in existing),
             "syfy_comedy_central":[f for f in families if "syfy" in f["identity"] or "comedy central" in f["identity"]],
             "sample_international":examples[:25],"sample_category_changes":moves[:25]}
    out=Path("work/lineup-policy-preview");out.mkdir(parents=True,exist_ok=True)
    (out/"summary.json").write_text(json.dumps(summary,indent=2,ensure_ascii=False))
    (out/"details.json").write_text(json.dumps({"excluded":examples,"duplicates":families,"moves":moves},ensure_ascii=False))
    if args.candidate:
        candidate=Path(args.candidate);candidate.parent.mkdir(parents=True,exist_ok=True)
        selected.sort(key=lambda row:(categories.sort_key(row[1].attr("group-title")),categories.name_key(row[1].name),row[0]))
        candidate.write_text(original_text.splitlines()[0]+"\n"+"\n".join(e.render() for _,e in selected)+"\n")
    print(json.dumps(summary,indent=2,ensure_ascii=False))
if __name__=="__main__":main()
