"""Time-aware sync cadence and conservative host-sharded stream probing."""
from collections import defaultdict,deque
from urllib.parse import urlsplit
import hashlib
import time

def select_mode(timed,last_full,now):
    # Pushes, manual triggers and recovery always receive a comprehensive run.
    return "light" if timed and 0<=now-last_full<55*60 else "full"

BOOMERANG_MASTER = "https://raw.githubusercontent.com/cjrudermedia-1/boomerang-classic-epg/main/live.m3u8"

def classic(key,entry):
    return (key==BOOMERANG_MASTER and entry is not None
            and entry.attr("tvg-id")=="boomerang-classic-jpuffle5")

def due(key,entry,record,published,mode,event,now):
    # A rolling master can change broadcasts while the URL stays the same.
    if published or event or classic(key,entry):
        # Priority coverage is deliberately not deferred by long dead-stream backoff.
        return now>=float(record.get("retry_at",0))
    if mode=="light":return False
    if now<float(record.get("retry_at",0)):return False
    checked=float(record.get("checked",0))
    if not checked or checked>now:return True
    if record.get("vod"):return now-checked>=24*3600
    hist=record.get("h","")
    if hist.endswith("P") or not hist:return True
    failures=len(hist)-len(hist.rstrip("F"))
    delay=3600 if failures<3 else 2*3600 if failures<5 else 6*3600 if "P" in hist else 12*3600
    return now-checked>=delay

def number(value):
    return int(hashlib.sha256(value.encode()).hexdigest()[:12],16)

def host(url):
    try:return (urlsplit(url).hostname or "unknown").lower().rstrip(".")
    except ValueError:return "unknown"

def shard(url,shards):
    # A host can occupy at most four runner shards; PER_HOST limits each shard.
    width=min(shards,4)
    return (number(host(url))+number(url)%width)%shards

def fair_order(entries,previous):
    buckets=defaultdict(deque)
    for entry in entries:
        url=entry.url.split("|",1)[0]
        # A replacement broadcast reuses its URL. Probe it early even while
        # its predecessor is quarantined, without changing eligibility or cooldowns.
        priority=(not classic(url,entry),url not in previous,
                  not entry.attr("group-title").startswith("Local Stations - "))
        buckets[(priority,host(url))].append(entry)
    for priority in sorted({k[0] for k in buckets}):
        queues=deque(q for (p,_),q in buckets.items() if p==priority)
        while queues:
            q=queues.popleft()
            yield q.popleft()
            if q:queues.append(q)

def throttle(record,now,published):
    count=min(6,int(record.get("throttle_count",0))+1)
    seconds=min(25*60 if published else 6*3600, 15*60*2**(count-1))
    return {"throttle_count":count,"retry_at":now+seconds}
