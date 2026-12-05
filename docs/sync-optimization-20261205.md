# Ledger sync optimization

Baseline (Sync #245, 2026-12-05): 23,275 candidates, 13,390 published,
27m07s guide job, 83.8 MB generated guide, 1,800,587 programme records,
100% current guide coverage (including fallback), zero invalid intervals or overlaps.

## Changes
- Timers retain their 30-minute triggers; successful comprehensive start timestamps
  choose a full cycle roughly hourly. Manual/push/recovery always run full.
  Lightweight cycles still fetch catalogs for fresh event discovery and editorial
  exclusions, but probe published streams and event feeds only.
- Bounded per-host probe sharding (four shards, eight in-flight per shard),
  round-robin queues, no immediate HTTP 429 retry, persisted adaptive cooldown.
  Established playback gates and permanent IDs are unchanged. Candidate retries
  back off up to 12 hours (24 hours for confirmed VOD). These are hostname-level,
  not shared-CDN or redirect-level guarantees.
- Guide discovery preserves candidate metadata, but XML emission is scoped to
  likely publication/recording candidates and upcoming event reserves. Publication
  removes nonpublished, nonreserve identities. Existing programme data are reused
  from the digest-verified public guide for unchanged channels. Per-identity
  fingerprints trigger incremental refresh; six-hour age, global configuration
  change or missing/invalid state forces full refresh.
- Validated source-cache data are disposable, size bounded, and reused up to
  90 minutes, with bounded stale fallback and malformed-source cooldown. Cache
  misses do not prevent rebuilding. Expired cache entries use conditional HTTP
  ETag/Last-Modified requests when supported and are reparsed for validation.
- Strict public integrity check every 15 minutes; repeated failures may dispatch
  recovery only if no active/pending sync is found, with a one-hour recovery cooldown. Existing atomic publication,
  backup guide, hash manifest and stale-revision guard remain mandatory.
- Size warnings at 50/75 MiB; hard 95 MiB gate remains.

## Deployment acceptance
Review and merge-candidate offline tests must pass. Preview builds are read-only.
Production is not certified until a full and light run publish successfully, the
public watchdog confirms both exact URLs, and the manifest reports complete
current coverage, zero invalid/overlapping intervals and no unexpected channel-ID
or real-listing loss. Compare guide duration/size and rate-limit observations to
the baseline. Do not claim guaranteed third-party playback or synthetic timings
as production measurements. Roll back the code via a new commit, not by
rewinding main or overwriting published state.
