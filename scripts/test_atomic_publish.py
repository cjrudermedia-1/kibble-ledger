"""Local bare Git remote integration test. No production writes or network."""
import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
import run

ROOT=Path(__file__).resolve().parent.parent

def main():
    with tempfile.TemporaryDirectory() as temp:
        temp=Path(temp);remote=temp/"remote.git";repo=temp/"working";repo.mkdir()
        def cmd(*a,check=True):
            return subprocess.run(a,cwd=repo,check=check,capture_output=True,text=True,timeout=60,env=dict(os.environ,PUBLISH_RETRIES="1",GITHUB_OUTPUT=str(temp/"outputs")))
        def git(*a):return cmd("git",*a).stdout.strip()
        git("init","--bare",str(remote))
        git("init","-b","main");git("config","user.name","test");git("config","user.email","test@example.invalid")
        git("remote","add","origin",str(remote))
        shutil.copytree(ROOT/"scripts",repo/"scripts",ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT/"config",repo/"config")
        (repo/".schedule").mkdir();(repo/"cache").mkdir();(repo/"work").mkdir()
        (repo/"cache/.keep").touch();(repo/"playlists.txt").write_text("S | https://example.invalid/list\n")
        (repo/"lineup.txt").write_text("[EXCLUDED]\n\n[INCLUDED]\n")
        (repo/"work/lineup.json").write_text(json.dumps({"groups":[],"summary":["integration fixture"]}))
        (repo/".gitignore").write_text("work/\nledger.xml.gz\n__pycache__/\n")
        url="https://example.invalid/one";cid=run.stable_id(url);expected="https://example.invalid/guide"
        def write_pair(title):
            (repo/"ledger.m3u").write_text(f'#EXTM3U url-tvg="{expected}" x-tvg-url="{expected}"\n#EXTINF:-1 tvg-type="live" tvg-id="{cid}" group-title="News",{title}\n{url}\n')
            now=dt.datetime.now(dt.timezone.utc)
            start=now-dt.timedelta(hours=2);stop=now+dt.timedelta(hours=24)
            xml=f'<tv><channel id="{cid}"><display-name>{title}</display-name></channel><programme channel="{cid}" start="{start:%Y%m%d%H%M%S} +0000" stop="{stop:%Y%m%d%H%M%S} +0000"><title>{title}</title></programme></tv>'
            (repo/"ledger.xml.gz").write_bytes(gzip.compress(xml.encode()))
        write_pair("Original")
        git("add",".");git("commit","-m","fixture");git("push","origin","main")
        base=git("rev-parse","HEAD")
        result=cmd("bash","scripts/publish_pair.sh",base,"true",expected,check=False)
        if result.returncode:raise RuntimeError(result.stdout+result.stderr)
        def refs():return git("ls-remote","--heads","origin")
        first=refs()
        # A candidate from before this publication must never overwrite it.
        stale=cmd("python3","scripts/publication_guard.py",base,"HEAD",check=False)
        if stale.returncode!=2:raise RuntimeError("Stale verified publication was not rejected")
        if "refs/heads/guide" not in first:raise RuntimeError("Guide ref not created")
        manifest=json.loads((repo/".schedule/publication.json").read_text())
        if manifest["playlist_sha256"]!=hashlib.sha256((repo/"ledger.m3u").read_bytes()).hexdigest():raise RuntimeError("manifest mismatch")
        # Server rejects the guide update. Atomic transaction must also reject main.
        hook=remote/"hooks/update"
        hook.write_text('#!/bin/sh\n[ "$1" != refs/heads/guide ]\n');hook.chmod(0o755)
        write_pair("Replacement")
        base=git("rev-parse","HEAD")
        result=cmd("bash","scripts/publish_pair.sh",base,"true",expected,check=False)
        if result.returncode==0 or refs()!=first:raise RuntimeError("Rejected guide modified remote refs")
        hook.unlink()
        git("reset","--hard","origin/main")
        write_pair("Replacement")
        result=cmd("bash","scripts/publish_pair.sh",base,"true",expected,check=False)
        if result.returncode:raise RuntimeError(result.stdout+result.stderr)
        second=refs()
        if second==first:raise RuntimeError("Replacement failed")
        before=dict((ref,sha) for sha,ref in (line.split() for line in first.splitlines()))
        after=dict((ref,sha) for sha,ref in (line.split() for line in second.splitlines()))
        if after.get("refs/heads/guide-backup")!=before["refs/heads/guide"]:
            raise RuntimeError("Last verified guide backup was not retained")
        backup=json.loads((repo/".schedule/backup-publication.json").read_text())
        if backup["guide_commit"]!=before["refs/heads/guide"] or backup["main_commit"]!=before["refs/heads/main"]:
            raise RuntimeError("Backup does not identify the exact previous pair")
        git("fetch","origin","+refs/heads/guide-backup:refs/remotes/origin/guide-backup")
        result=cmd("python3","scripts/backup_integrity.py","audit",check=False)
        if result.returncode:raise RuntimeError(result.stdout+result.stderr)
        result=cmd("python3","scripts/backup_integrity.py","audit","--backup-ref","origin/main",check=False)
        assert result.returncode!=0
        # A new guide is not needed; existing guide can be reused with matching IDs.
        base=git("rev-parse","HEAD")
        result=cmd("bash","scripts/publish_pair.sh",base,"false",expected,check=False)
        if result.returncode:raise RuntimeError(result.stdout+result.stderr)
        # An edit during a run must skip the candidate and any late publisher.
        def candidate(revision, expected_ready):
            outputs=temp/"outputs"
            outputs.write_text("")
            response=cmd("python3","scripts/publication_guard.py",revision,"HEAD","--candidate",check=False)
            if expected_ready is None:
                assert response.returncode!=0 and not outputs.read_text()
            else:
                assert response.returncode==0 and outputs.read_text().strip()=="ready="+expected_ready
        base=git("rev-parse","HEAD")
        candidate(base,"true")
        candidate("missing-ref",None)
        for path in ("scripts/guide_sync.py","lineup.txt"):
            target=repo/path
            target.write_text(target.read_text()+"\n# changed\n" if path.endswith(".py") else "[EXCLUDED]\nNew exclusion\n[INCLUDED]\n")
            git("add",path)
            git("commit","-m","concurrent edit")
            git("push","origin","main")
            snapshot=refs()
            candidate(base,"false")
            result=cmd("bash","scripts/publish_pair.sh",base,"true",expected,check=False)
            assert result.returncode==0 and "::notice::" in result.stdout and refs()==snapshot
            base=git("rev-parse","HEAD")
        git("rm","lineup.txt")
        git("commit","-m","cannot verify exclusions")
        git("push","origin","main")
        snapshot=refs()
        candidate(base,None)
        result=cmd("bash","scripts/publish_pair.sh",base,"true",expected,check=False)
        assert result.returncode!=0 and refs()==snapshot
        print("Atomic publish, server rejection rollback, replacement and guide reuse passed.")
if __name__=="__main__":main()
