"""Bounded, disposable validated XMLTV source cache; never trusted without parsing."""
import hashlib
import json
import math
import os
import shutil
import time
from pathlib import Path

FRESH=90*60
STALE=6*3600
COOLDOWN=2*3600
LIMIT=384*1024*1024
# A small, frequently edited dedicated guide must not wait behind the generic
# 90-minute cache or two-hour malformed-source cooldown.
BOOMERANG_GUIDE="https://raw.githubusercontent.com/cjrudermedia-1/boomerang-classic-epg/main/epg.xml"

def paths(url):
    root=os.getenv("EPG_SOURCE_CACHE")
    if not root or not url.startswith(("https://","http://")):
        return None,None
    p=Path(root)/hashlib.sha256(url.encode()).hexdigest()
    return p.with_suffix(".xml"),p.with_suffix(".json")

def meta(path):
    try:
        if path.is_symlink() or path.stat().st_size>32768:return {}
        data=json.loads(path.read_text())
        if not isinstance(data,dict):return {}
        # A disposable cache must not crash a build or create an unbounded
        # cooldown when a restored metadata file is malformed.
        cleaned={}
        now=time.time()
        for key in ("fetched","retry_after"):
            value=data.get(key)
            if isinstance(value,(int,float)) and not isinstance(value,bool) and 0<=value<=now+COOLDOWN+60 and math.isfinite(value):
                cleaned[key]=value
        for key in ("ETag","Last-Modified"):
            value=data.get(key)
            if isinstance(value,str) and 0<len(value)<=4096 and not any(ord(c)<32 or ord(c)==127 for c in value):
                cleaned[key]=value
        return cleaned
    except (OSError,ValueError,AttributeError):return {}

def valid(blob,data,age):
    now=time.time()
    try:
        return (blob.is_file() and not blob.is_symlink() and 0<=now-float(data.get("fetched",0))<=age
                and 0<blob.stat().st_size<=128*1024*1024)
    except (OSError,ValueError,TypeError,AttributeError):return False

def obtain(url,dest,download):
    if url == BOOMERANG_GUIDE and os.getenv("BOOMERANG_RECOVERED_XML"):
        recovered = Path(os.environ["BOOMERANG_RECOVERED_XML"])
        if recovered.is_file() and not recovered.is_symlink() and 0 < recovered.stat().st_size <= 2097152:
            shutil.copyfile(recovered, dest)
            # This file is not an HTTP response. Never cache it with upstream validators.
            return "recovered"
    blob,record=paths(url)
    data=meta(record)
    fresh = 0 if url == BOOMERANG_GUIDE else FRESH
    if blob and fresh and valid(blob,data,fresh):
        shutil.copyfile(blob,dest);return "cached"
    if record and data.get("retry_after",0)>time.time():
        if valid(blob,data,STALE):
            shutil.copyfile(blob,dest);return "cached"
        raise RuntimeError("EPG source in temporary validation cooldown")
    try:
        conditional={}
        if blob and blob.is_file():
            for key,header in (("ETag","If-None-Match"),("Last-Modified","If-Modified-Since")):
                if isinstance(data.get(key),str) and data[key]:conditional[header]=data[key]
        response=download(url,dest,conditional=conditional) or {}
        if response.get("not_modified"):
            if not blob or not blob.is_file():raise ValueError("304 without cached guide")
            shutil.copyfile(blob,dest)
            return {"kind":"revalidated","validators":{k:data[k] for k in ("ETag","Last-Modified") if k in data}}
        return {"kind":"fresh","validators":{k:response[k] for k in ("ETag","Last-Modified") if k in response}}
    except Exception:
        if blob and valid(blob,data,STALE):
            shutil.copyfile(blob,dest);return "cached"
        raise

def write_meta(record,data):
    record.parent.mkdir(parents=True,exist_ok=True)
    tmp=record.with_suffix(".tmp")
    tmp.write_text(json.dumps(data));tmp.replace(record)

def trim(root):
    files=sorted(root.glob("*.xml"),key=lambda x:x.stat().st_mtime)
    total=sum(x.stat().st_size for x in files)
    for p in files:
        if total<=LIMIT:break
        total-=p.stat().st_size;p.unlink(missing_ok=True)
        p.with_suffix(".json").unlink(missing_ok=True)
    for p in root.glob("*.json"):
        if not p.with_suffix(".xml").exists() and meta(p).get("retry_after",0)<time.time():
            p.unlink(missing_ok=True)

def remember(url,source,kind):
    blob,record=paths(url)
    if not blob or not isinstance(kind,dict) or kind.get("kind") not in ("fresh","revalidated"):return
    try:
        if source.stat().st_size>LIMIT:return
        blob.parent.mkdir(parents=True,exist_ok=True)
        if kind.get("kind")=="fresh":
            tmp=blob.with_suffix(".download")
            shutil.copyfile(source,tmp);tmp.replace(blob)
        write_meta(record,{"fetched":time.time(),**kind.get("validators",{})})
        trim(blob.parent)
    except OSError:
        pass  # caching is optional, never blocks guide production

def reject(url,kind):
    blob,record=paths(url)
    if not blob:return
    try:
        data=meta(record)
        if kind=="cached" or (isinstance(kind,dict) and kind.get("kind")=="revalidated"):
            blob.unlink(missing_ok=True);data={}
        data["retry_after"]=time.time()+(60 if url == BOOMERANG_GUIDE else COOLDOWN)
        write_meta(record,data)
    except OSError:pass
