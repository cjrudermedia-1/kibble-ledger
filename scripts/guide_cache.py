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

def paths(url):
    root=os.getenv("EPG_SOURCE_CACHE")
    if not root or not url.startswith(("https://","http://")):
        return None,None
    p=Path(root)/hashlib.sha256(url.encode()).hexdigest()
    return p.with_suffix(".xml"),p.with_suffix(".json")

def meta(path):
    try:
        data=json.loads(path.read_text())
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError,AttributeError):return {}

def valid(blob,data,age):
    now=time.time()
    try:
        return (blob.is_file() and 0<=now-float(data.get("fetched",0))<=age
                and blob.stat().st_size<=128*1024*1024)
    except (OSError,ValueError,TypeError,AttributeError):return False

def retry_after(data):
    """Treat corrupt disposable cooldown metadata as absent."""
    try:
        value=float(data.get("retry_after",0))
        return value if math.isfinite(value) else 0
    except (TypeError,ValueError,OverflowError):
        return 0

def restore_validated(url,dest):
    """Restore only a bounded previously parsed copy; caller must parse again."""
    blob,record=paths(url)
    if not blob or not valid(blob,meta(record),STALE):
        return False
    try:
        shutil.copyfile(blob,dest)
        return True
    except OSError:
        return False

def obtain(url,dest,download):
    blob,record=paths(url)
    data=meta(record)
    if blob and valid(blob,data,FRESH):
        shutil.copyfile(blob,dest);return "cached"
    if record and retry_after(data)>time.time():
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
        if not p.with_suffix(".xml").exists() and retry_after(meta(p))<time.time():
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
        data["retry_after"]=time.time()+COOLDOWN
        write_meta(record,data)
    except OSError:pass
