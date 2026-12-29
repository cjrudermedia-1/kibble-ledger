# Boomerang Classic guide independence

The December 29 audit found that the canonical source still supplied one
playlist entry, but Ledger's health record classified the previous endpoint
as VOD. Recent full source checks failed with HTTP 403 and the last known
media endpoints failed validation. Do not override that gate or label a
failed URL as a working live channel.

Every Ledger timer execution checks the dedicated public guide-health report
before the timing skip. It reports missing lineup entries separately from
guide freshness; >30-minute stale heartbeats, missing current coverage,
source failures and coverage ending within one hour are actionable warnings.
The check cannot block unrelated publication.

Optional: add a distinct repository Actions secret named
`BOOMERANG_GUIDE_DISPATCH_TOKEN` to Ledger, using a fine-grained GitHub token
scoped only to `boomerang-classic-epg` with Actions read/write. It is never
committed or printed. When present, the normal timer can request a guide-only
workflow dispatch if the guide is stale. Existing running workflows or a
recent request suppress duplicate dispatch. Native schedule and normal
Ledger refresh remain the fallback if no token is configured.

The guide continues independently of playback. No streaming endpoint is
substituted, no access denial is bypassed, no inaccurate EPG entries are
invented, and no new paid service is required.
