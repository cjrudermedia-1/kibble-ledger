"""Audit reports exclude stream URLs and credentials. Publish writes only local reports."""
import csv
import events
import json
from collections import Counter
from pathlib import Path

FIELDS = ["tvg_id","channel","old_group","new_group","base_group","source_group","legacy_group","confidence",
          "review","reason","canonical_name","sport","competition","language","geography","epg_method","epg_identity",
          "epg_confidence","live_status","live_event","change","source_exclusion","legacy_exclusion","new_exclusion",
          "new_non_placeholder_programmes","new_placeholder_programmes","old_channel","new_channel","time_label_changed","live_start_utc","live_start_ct"]
def write_rows(directory, rows):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, selected in (("classification-audit.csv", rows),
        ("category-changes.csv", [r for r in rows if r["old_group"] != r["new_group"]]),
        ("time-label-changes.csv", [r for r in rows if r.get("time_label_changed")]),
        ("unclassified-channels.csv", [r for r in rows if r["review"] or r["new_group"] == "Other"]),
        ("epg-match-audit.csv", rows),
        ("sports-classification-audit.csv", [r for r in rows if any(str(r[k]).startswith(("Sports","Live:")) for k in ("old_group","new_group","base_group"))]),
        ("live-event-match-audit.csv", [r for r in rows if r["live_status"] or str(r["old_group"]).startswith("Live:")]),
        ("unverified-sports-events.csv", [r for r in rows if r["base_group"]=="Sports - Events" and not str(r["new_group"]).startswith("Live:")])):
        with (directory/name).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows({k: ("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v) for k,v in r.items()} for r in selected)
    summary = {"rows": len(rows), "before": dict(Counter(r["old_group"] for r in rows)),
               "after": dict(Counter(r["new_group"] for r in rows)),
               "changes": sum(r["old_group"] != r["new_group"] for r in rows),
               "review": sum(bool(r["review"]) for r in rows),
               "epg_methods": dict(Counter(r["epg_method"] for r in rows))}
    (directory/"summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    return summary

def row(e, old_group, group, decision, guide, event):
    return {"tvg_id": e.attr("tvg-id"), "channel": e.name, "old_group": old_group, "new_group": group,
            "base_group": decision.get("category",""), "source_group": decision.get("source_group",""),
            "legacy_group": decision.get("legacy_group",""), "confidence": decision.get("confidence",0),
            "review": decision.get("review",True), "reason": decision.get("reason","not classified"),
            "canonical_name": decision.get("canonical_name",""), "sport": decision.get("sport",""),
            "competition": decision.get("competition",""), "language": decision.get("language",""),
            "geography": json.dumps(decision.get("geography",{}), ensure_ascii=False, sort_keys=True),
            "epg_method": guide.get("method","unverified legacy mapping" if guide else "no mapping"),
            "epg_identity": guide.get("guide_id",""), "epg_confidence": guide.get("confidence",0),
            "live_status": event.get("status","") if event else "", "live_event": event.get("title","") if event else "",
            "live_start_utc":event.get("start",""),"live_start_ct":events.time_tag(event.get("start","")),
            "change": "unchanged" if old_group == group else ("added" if not old_group else "moved")}

def write_publish_audit(previous, merged, decisions, epg, live):
    rows = []
    retained = set()
    for _, e in merged:
        cid = e.attr("tvg-id")
        retained.add(cid)
        key = e.url.split("|",1)[0]
        old = previous.get(cid)
        r=row(e, old.attr("group-title") if old else "", e.attr("group-title"),
                        decisions.get(cid,{}), epg.get(key,{}) or {}, live.get(key,{}) or {})
        r.update(old_channel=old.name if old else "",new_channel=e.name,time_label_changed=bool(old and old.name!=e.name))
        rows.append(r)
    for cid, old in previous.items():
        if cid not in retained:
            r = row(old, old.attr("group-title"), "", decisions.get(cid,{}), {}, {})
            r["change"] = "removed"
            rows.append(r)
    return write_rows(Path("work")/"audit", rows)
