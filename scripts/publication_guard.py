"""Reject a stale sync when editorial/config inputs changed during the run."""
import os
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
        print("::notice::Input files changed during sync; hold publication and retry on next run.")
        # Git quotes unusual paths; avoid printing raw multiline annotations.
        print("Changed input paths:", repr(changed.splitlines()))
        return 2
    # A concurrent successful publication is also a newer snapshot. Never
    # overwrite its health, cache, guide metadata or playlist with old results.
    if git("diff","--name-only",base,head,"--",".schedule/publication.json").strip():
        print("::notice::A newer verified publication exists; hold stale candidate.")
        return 2
    def show(ref):
        return git("show",ref+":lineup.txt")
    try:
        old_lineup, new_lineup = show(base), show(head)
    except subprocess.CalledProcessError:
        print("::error::Cannot verify lineup exclusions; hold publication.")
        return 1
    if exclusions(old_lineup)!=exclusions(new_lineup):
        print("::notice::Lineup exclusions changed during sync; hold publication and retry.")
        return 2
    return 0
if __name__=="__main__":
    result = main()
    # Only a confirmed supersession can skip the candidate without a failure.
    # A Python startup, Git or I/O failure must never grant permission to publish.
    if sys.argv[3:] == ["--candidate"] and result in (0, 2):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("ready=" + ("true" if result == 0 else "false"), file=output)
        sys.exit(0)
    # Python also exits 2 when it cannot open a script. Reserve a unique
    # status for a deliberate skip so the publisher fails on startup errors.
    if sys.argv[3:] == ["--publish"] and result == 2:
        sys.exit(42)
    sys.exit(result)
