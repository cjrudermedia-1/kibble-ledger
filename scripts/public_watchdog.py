"""Read-only end-to-end monitor of the exact public TiviMate URLs."""
from __future__ import annotations
import datetime as dt
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
import validate_publication as vp

def download(url,path,limit):
    req=urllib.request.Request(url,headers={"Cache-Control":"no-cache","User-Agent":"ledger-integrity-monitor"})
    from input_safety import read_limited
    with urllib.request.urlopen(req,timeout=30) as f:
        data=read_limited(f,limit,time.monotonic()+120)
    path.write_bytes(data)

def main():
    repo=os.environ["GITHUB_REPOSITORY"]
    base=f"https://raw.githubusercontent.com/{repo}"
    expected=base+"/guide/ledger.xml.gz"
    for i in range(3):
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d=Path(tmp)
                download(base+"/main/.schedule/publication.json",d/"manifest.json",100000)
                manifest=json.loads((d/"manifest.json").read_text())
                age=dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(manifest["verified_at"])
                if not dt.timedelta(minutes=-5)<=age<=dt.timedelta(hours=2):
                    raise ValueError("Last verified publication is older than two hours")
                built=manifest.get("guide_built_at","")
                if not built:
                    raise ValueError("Missing last guide rebuild timestamp")
                guide_age=dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(built)
                if not dt.timedelta(minutes=-5)<=guide_age<=dt.timedelta(hours=24):
                    raise ValueError("Guide has not been rebuilt within 24 hours")
                download(base+"/main/ledger.m3u",d/"ledger.m3u",95*1024*1024)
                download(expected,d/"ledger.xml.gz",95*1024*1024)
                # Fetch the manifest again after both files to detect propagation
                # or a new atomic Git publication during the download window.
                download(base+"/main/.schedule/publication.json",d/"manifest-after.json",100000)
                if (d/"manifest.json").read_bytes()!=(d/"manifest-after.json").read_bytes():
                    raise ValueError("Publication changed during integrity verification")
                data=vp.validate(d/"ledger.m3u",d/"ledger.xml.gz",expected,strict=True)
                if any(data[k]!=manifest[k] for k in ("playlist_sha256","guide_sha256")):
                    raise ValueError("Public bytes differ from verified publication manifest")
                print(json.dumps(data,indent=2))
                for network in data.get("priority_networks",[]):
                    if not network["current_real"]:
                        raise ValueError(f"Priority network {network['name']} currently has generic EPG filler")
                    print(f"Priority network {network['name']}: current real programme: {network['current_title']} (until {network['current_stop']})")
                return 0
        except Exception as err:
            print(f"Public integrity attempt {i+1}/3: {type(err).__name__}: {err}",file=sys.stderr)
            if i<2:time.sleep(30)
    print("::error::Public playlist/guide availability, freshness or integrity check failed.")
    return 1
if __name__=="__main__":sys.exit(main())
