#!/usr/bin/env bash
# Publish both refs atomically; no fallback to an unsafe split push.
set -euo pipefail
base="$1"
guide_built="$2"
guide_url="$3"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
export GIT_TERMINAL_PROMPT=0
check_freshness() {
  local status=0
  python3 scripts/publication_guard.py "$base" origin/main --publish || status=$?
  case "$status" in
    0) return 0 ;;
    42) exit 0 ;;  # Confirmed supersession. Stop the entire script before any push.
    *) exit "$status" ;;
  esac
}
git fetch -q origin +refs/heads/main:refs/remotes/origin/main
check_freshness
old_guide=$(git ls-remote --heads origin refs/heads/guide | awk '{print $1}')
old_backup=$(git ls-remote --heads origin refs/heads/guide-backup | awk '{print $1}')
backup_lease=()
backup_ref=()
# Obtain the actual guide before the final event overlay. This runs on
# every publication, including guide reuse, not just full EPG rebuilds.
if [ "$guide_built" != true ]; then
  test -n "$old_guide" || { echo "::error::No existing guide to pair with the playlist"; exit 1; }
  git fetch -q --depth=1 origin +refs/heads/guide:refs/remotes/origin/guide
  test "$(git rev-parse refs/remotes/origin/guide)" = "$old_guide" || { echo "::error::Guide changed during validation"; exit 1; }
  git show "$old_guide:ledger.xml.gz" > ledger.xml.gz
fi
test -s ledger.xml.gz
overlay_args=()
if [ "${COMPACT_GUIDE:-0}" = 1 ] && [ -s .schedule/guide-plan.json ]; then overlay_args+=(--prune --reserve-plan .schedule/guide-plan.json); fi
overlay=$(python3 scripts/event_epg.py "${overlay_args[@]}")
case "$overlay" in changed|unchanged) ;; *) echo "::error::Unexpected event overlay result"; exit 1;; esac
if [ "$guide_built" = true ] || [ "$overlay" = changed ]; then
  if [ -n "$old_guide" ]; then
    git fetch -q --depth=1 origin +refs/heads/guide:refs/remotes/origin/guide
    test "$(git rev-parse refs/remotes/origin/guide)" = "$old_guide" || { echo "::error::Guide changed during backup preparation"; exit 1; }
    backup_lease+=(--force-with-lease="refs/heads/guide-backup:$old_backup")
    backup_ref+=("$old_guide:refs/heads/guide-backup")
  fi
  blob=$(git hash-object -w ledger.xml.gz)
  tree=$(printf '100644 blob %s\tledger.xml.gz\n' "$blob" | git mktree)
  guide_commit=$(printf 'validated guide %s\n' "$(date -u +'%Y-%m-%d %H:%M')" | git commit-tree "$tree")
else
  guide_commit="$old_guide"
fi
# Existing public guide may predate strict interval rules; require identity/current
# coverage regardless. All new guides must satisfy the strict validator.
args=()
if [ "$guide_built" != true ]; then args+=(--legacy-guide); fi
python3 scripts/validate_publication.py --expected-url "$guide_url" --manifest .schedule/publication.json --guide-commit "$guide_commit" --source-commit "$base" "${args[@]}"
mkdir -p .schedule
date -u +%s > .schedule/last-run
saved=$(mktemp -d)
trap 'rm -rf "$saved"' EXIT
cp -a .schedule "$saved/"
cp ledger.m3u "$saved/"
[ ! -d cache ] || cp -a cache "$saved/"
for ((i=1;i<=${PUBLISH_RETRIES:-4};i++)); do
  git fetch -q origin +refs/heads/main:refs/remotes/origin/main
  check_freshness
  # Never overwrite a concurrent guide publication or claim an unverified guide.
  actual_guide=$(git ls-remote --heads origin refs/heads/guide | awk '{print $1}')
  test "$actual_guide" = "$old_guide" || { echo "::error::Guide changed; retry next sync"; exit 1; }
  git reset -q --hard origin/main
  rm -rf .schedule cache
  cp -a "$saved/.schedule" .
  cp "$saved/ledger.m3u" .
  [ ! -d "$saved/cache" ] || cp -a "$saved/cache" .
  python3 scripts/run.py --stage lineup --work work
  git add -A .schedule lineup.txt ledger.m3u
  if [ -d cache ] || git ls-files cache | grep -q .; then git add -A cache; fi
  if ! git diff --cached --quiet; then
    git commit -q -m "sync $(date -u +'%Y-%m-%d %H:%M')"
  fi
  if git push --atomic --force-with-lease="refs/heads/guide:$old_guide" "${backup_lease[@]}" origin HEAD:refs/heads/main "$guide_commit:refs/heads/guide" "${backup_ref[@]}"; then
    echo "Validated playlist and guide published."
    exit 0
  fi
  echo "::warning::Atomic push attempt $i failed; neither ref should have changed."
  if [ "$i" -lt "${PUBLISH_RETRIES:-4}" ]; then sleep $((i*3)); fi
done
echo "::error::Atomic publication failed; previous pair retained."
exit 1
