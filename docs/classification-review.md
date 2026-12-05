# Classification / EPG / sports review

The review branch does not publish the live playlist or guide. The offline review workflow runs compilation, original regression tests (updated only where requirements changed), new targeted tests and an all-entry snapshot audit.

## Configuration

`config/classification.json` holds channel category aliases, source mappings, league aliases and geography, confidence thresholds, exact channel overrides and EPG overrides. These are seeded from the approved review and source metadata; they are not an independently verified international station directory. New categories are emitted only when used. Add verified aliases rather than general words.

Channel override keys are a canonical normalized name or stable ch. ID; values contain category, reason and optional geography. EPG overrides use stable ch. ID, namespace and original guide_id. The guide rejects explicit identity contradictions. All scores are policy weights, not calibrated probabilities.

The existing ESPN endpoint list remains the verified-by-repository integration. League aliases expand classification, not guaranteed schedule coverage. New provider endpoints require separate verification. Generic blocks never count as classification evidence. Live status is only asserted with schedule or accepted XMLTV evidence; legacy Live state and unverified old EPG evidence are not reused.

## Audit and safeguards

Run `python3 scripts/selftest.py` and `python3 scripts/snapshot_audit.py` in a checkout. Audit outputs are CSVs and summary.json in work/review-audit. They include every published channel's proposed category, confidence, reason, old category, review flags, EPG provenance and status. No raw stream URLs are exported. Production sync uploads a separate per-publish audit artifact. The snapshot audit uses cached source groups and schedule, and deliberately does not pretend to reproduce the upstream guide rebuild or stream health checks. After merge (only with approval), a normal guide rebuild and subsequent fetch are required to use trusted new guide genres.

Existing exclusions are checked against source group, legacy group and new group; published retained channels keep existing display names and stable IDs. Production URLs, health settings, and recording protections are unchanged. Existing source-level exclusions still take precedence.

No third-party schedule endpoint or playback has been independently tested. Before merging, inspect the offline audit and the regression workflow. In particular, the Other target is not a reason to force weak matches.

## Operational QA and Central Time
- Sports display time labels are normalized using IANA America/Chicago, with CT suffix year-round. UTC/XMLTV intervals remain authoritative. A single historical EST label may be interpreted as regional Eastern time; explicit EST/EDT disambiguates fall-back folds. Nonexistent/ambiguous local times are not guessed.
- Existing retained station IDs and URLs remain stable; the approved time-label-only migration changes sports display names when necessary. A reused dedicated event slot can update its label when a new verified matchup is identified.
- Production sync may publish only from main. Failed download/check outages and missing or stale EPG data are bounded, not asserted as live. A retained event without fresh corroboration returns to Sports - Events. Stale cache data retains its original freshness timestamp.
- Publication is held on widespread failures (default >50% of previously working checked streams) or insufficient check coverage (default <50%). Severe loss of verified EPG coverage holds the previous guide (default <60% retained among previously verified candidates, minimum 50). Environment overrides are available for intentional operational tuning; no manual DST adjustment is required.
- The guide plan hashes classification config; an input change triggers a rebuild. Programme intervals are ordered, duplicates/overlaps rejected, gaps filled with explicitly generic blocks without shifting genuine listing timestamps.
- The production run checks for editorial changes before publishing and on retry. The two Git branches (main/guide) cannot be published atomically; a guide push and a later main push can still be separated by a remote change or failure. The next normal sync retries.
- Local station matching recognizes explicit affiliate call signs and subchannels, but never treats a main feed as an unrelated subchannel or an unverified CW/MNT affiliate.
- Public references used to resolve several ambiguous category aliases: https://pluto.tv/us/watch/live-tv/ ; https://www.bloombergmedia.com/press/bloomberg-media-and-youtube-tv-announce-first-ever-distribution-agreement-for-bloomberg-tv-and-bloomberg-originals-beginning-october-28/ ; https://www.tcm.com/ .

## Publication integrity and security
The proposed production sync pins all GitHub actions to resolved commit SHAs, uses a read-only token except in the publisher, and installs FFmpeg from the runner or signed Ubuntu package rather than a moving third-party binary. All jobs use one captured main revision. The new publisher validates the exact playlist and XMLTV pair (header, unique stable IDs, stream references, coverage at the current time, gzip CRC, XML structure, new-guide programme intervals) and stores SHA-256 digests in .schedule/publication.json. The guide branch remains compact using a new root commit. Both refs are pushed atomically with a guide lease; failure does not fall back to separate pushes. The public read-only hourly monitor verifies the exact raw URLs and matching publication hashes, retries transient/CDN failures and reports stale or invalid publications. It does not require paid services or write access. GitHub raw caching and provider playback remain outside the repository's control. Dependabot proposes action updates for review. Do not assume a successful offline test establishes GitHub production write permissions or branch rules.
