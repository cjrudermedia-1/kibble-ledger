# Reliability and recovery audit, 2026-12-25

## Observed production baseline

- 300 workflow runs, from December 19, 2026 22:30 UTC to December 25 06:00 UTC:
  262 successful sync runs (including intentional skips), 15 cancelled sync
  runs, 12 successful public integrity checks, 11 failed public integrity checks.
- All 11 integrity failures reported generic EPG on an alternate FOX feed.
  In the inspected failed check, the configured FOX and CW stations still had
  real listings. The configured station identity is the source ID in
  `priority_network_epg`, not merely a matching brand name.
- Publication at December 25 06:16 UTC contained 7,593 entries, 7,925 XMLTV
  channel definitions, 594,021 programme records and 100% current guide
  coverage; 5,096 entries had real current listings and 2,497 had fallback
  listings. No invalid intervals or overlaps were recorded.
- The output contained 81 groups; zero obsolete EN groups, generic Sports -
  Events groups, leading 24/7 markers or misplaced continuous channel markers.
  Classification evidence remains provisional for ambiguous channels; do not
  guess categories or invent EPG to hide incomplete upstream data.

## Changes

- Verify public bytes against their published digests before parsing, with a
  bounded retry budget. A confirmed quality failure is not redundantly
  downloaded and parsed. Configured priority stations still require verified
  real EPG. Alternate generic feeds produce explicit warnings.
- Require strict interval checks on every publication, including reused guides;
  validate the final naming and group policy and persist group-level real
  versus fallback counts.
- Before moving the guide backup ref, verify the prior playlist and guide
  against the previous publication manifest. Record the exact old main and
  guide commits and digests in the next successful atomic publication.
- The daily read-only backup workflow verifies the recorded pair and detects
  concurrent ref movement. A backup is historical, not a fresh guide; restoring
  it is a disaster-recovery action and must be followed by a fresh validated
  publication. It is not automatically deployed over a valid current pair.
- Do not emit arbitrary decoder stderr: it can contain clipped, unredactable
  URL fragments and credentials. Preserve fixed diagnostic classes. Strip
  sensitive and custom request headers when redirecting across origins.
- Treat malformed disposable EPG cache metadata as absent and reject unsafe
  header values and unreasonable cooldowns. No source or access settings were
  added or expanded.

## Restore verification

After the first successful publication that creates the backup record, run
the Historical backup integrity workflow. It verifies the exact recorded
historical playlist and guide digests. A failure needs investigation; never
force-push stale refs or publish one file independently. Main history retains
the old playlist and publication manifest; the guide-backup branch retains the
corresponding compressed guide. The backup record moves only with a successful
atomic publication.

## Residual risks

GitHub schedules are best-effort and external services may be unavailable.
Success means validation was performed or a deliberate timing/supersession
skip occurred; it is not proof every channel is available. The guide source
must supply real listings. Source authorization is independent of a
successful HTTP request. DNS rebinding and nested decoder requests require
network isolation to fully prevent SSRF; hostname syntax checks and redirect
header filtering alone do not provide that isolation. Historical public
commits, artifacts and workflow logs may contain URL fragments; do not publish
credentials, and rotate any that were exposed. These changes do not rewrite
repository history or delete historical logs.
