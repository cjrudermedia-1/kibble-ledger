"""Verify and describe a recoverable historical publication without exposing URLs."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

RECORD = Path(".schedule/backup-publication.json")
MANIFEST = ".schedule/publication.json"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def commit(ref):
    value = git("rev-parse", "--verify", ref + "^{commit}").decode().strip()
    if not SHA.fullmatch(value):
        raise ValueError("Invalid Git commit")
    return value


def digest_blob(ref, path):
    # Check the actual Git blob contents, not a working tree or mutable URL.
    digest = hashlib.sha256()
    with subprocess.Popen(["git", "show", f"{ref}:{path}"], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        while chunk := proc.stdout.read(1024 * 1024):
            digest.update(chunk)
        if proc.wait():
            raise ValueError("Cannot read historical publication blob")
    return digest.hexdigest()


def describe(main_ref, guide_ref):
    main, guide = commit(main_ref), commit(guide_ref)
    manifest = json.loads(git("show", f"{main}:{MANIFEST}"))
    if manifest.get("guide_commit") != guide:
        raise ValueError("Previous guide ref does not match its publication manifest")
    for field, ref, path in (("playlist_sha256", main, "ledger.m3u"),
                             ("guide_sha256", guide, "ledger.xml.gz")):
        wanted = manifest.get(field, "")
        if not isinstance(wanted, str) or not DIGEST.fullmatch(wanted) or digest_blob(ref, path) != wanted:
            raise ValueError(f"Historical {field} does not match the manifest")
    return {"main_commit": main, "guide_commit": guide,
            "playlist_sha256": manifest["playlist_sha256"],
            "guide_sha256": manifest["guide_sha256"],
            "verified_at": manifest["verified_at"]}


def record(main_ref, guide_ref, output=RECORD):
    data = describe(main_ref, guide_ref)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return data


def audit(main_ref="HEAD", backup_ref="refs/remotes/origin/guide-backup"):
    # Read the record from the same fixed main snapshot checked out by CI.
    expected = json.loads(git("show", f"{commit(main_ref)}:{RECORD.as_posix()}"))
    for key in ("main_commit", "guide_commit"):
        if not isinstance(expected.get(key), str) or not SHA.fullmatch(expected[key]):
            raise ValueError("Invalid backup commit")
    if commit(backup_ref) != expected["guide_commit"]:
        raise ValueError("Backup ref does not match its recorded guide commit")
    if describe(expected["main_commit"], expected["guide_commit"]) != expected:
        raise ValueError("Backup pair does not match recorded digest or metadata")
    return expected


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("record")
    create.add_argument("main_ref")
    create.add_argument("guide_ref")
    check = sub.add_parser("audit")
    check.add_argument("--main-ref", default="HEAD")
    check.add_argument("--backup-ref", default="refs/remotes/origin/guide-backup")
    args = parser.parse_args()
    try:
        if args.command == "record":
            record(args.main_ref, args.guide_ref)
        else:
            audit(args.main_ref, args.backup_ref)
        print("Historical playlist and guide digests verified.")
    except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError) as err:
        print(f"::error::Backup integrity check failed: {type(err).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
