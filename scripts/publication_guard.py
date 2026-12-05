"""Reject a stale sync when editorial/config inputs changed during the run."""
import subprocess
import sys

def git(*args):
    return subprocess.check_output(["git",*args],text=True)

def exclusions(text):
    # Exact EXCLUDED section only; INCLUDED is generated.
    lines=text.splitlines()
    out=[]
    active=False
    for line in lines:
        tag=line.strip().upper()
        if tag=="[EXCLUDED]":
            active=True
            continue
        if tag=="[INCLUDED]":
            break
        if active:
            out.append(line)
    return "\n".join(out).strip()

def main():
    base,head=sys.argv[1:3]
    changed=git("diff","--name-only",base,head,"--","playlists.txt","sources/","config/","scripts/",".github/workflows/sync.yml")
    if changed.strip():
        print("::error::Input files changed during sync; hold publication and retry on next run.")
        return 2
    def show(ref):
        try: return git("show",ref+":lineup.txt")
        except subprocess.CalledProcessError: return ""
    if exclusions(show(base))!=exclusions(show(head)):
        print("::error::Lineup exclusions changed during sync; hold publication and retry.")
        return 2
    return 0
if __name__=="__main__":
    sys.exit(main())
