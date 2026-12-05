# Live TV-only and shared sports groups (2026-12-05)

The published playlist had separate "(Unverified)" groups and direct video file entries. The former were a deliberate distinction between schedule verification and feed availability; grouping now uses shared sport/competition labels, with event status retained in x-event-status and lineup/audit state. No unsupported event is marked in_progress solely on the strength of its category.

Live-TV-only policy rejects explicit VOD types and standalone video files/provider VOD routes. Output uses EXTINF:-1 and tvg-type="live". Movie-themed linear stations use Movie Channels, not Movies. Existing names, URLs, and stable EPG IDs remain unchanged. Existing Movies exclusions continue to apply. The client may still apply its own heuristics, so verify after a TiviMate refresh.

Nexonic US country playlist is dynamic. Per upstream docs/TIERS.md, community entries are x-tier="community" while official records are unmarked. Only official tier entries are admitted for this source; normal Ledger validation/dedup applies. https://github.com/nexonic-technologies/nexonic-iptv/blob/main/docs/TIERS.md

Dearbulut's health and ranking design (https://github.com/dearbulut/iptv/blob/main/docs/API.md) inspired recording rolling uptime and measured HLS throughput/startup in health state, without treating advertised resolution or one short sample as quality. No blanket import or channel reranking; preserve alternatives, recordings and identities.

Publication guard checks the actual TV-only M3U and canonical groups. Legacy validation mode still permits pre-migration pairs.
