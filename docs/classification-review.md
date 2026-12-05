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
