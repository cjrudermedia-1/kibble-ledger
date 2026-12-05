# Streamed Arena follow-up
2026-12-05

Independent implementations based on Streamed Arena's published ideas (https://github.com/Braedennn/streamed-arena) and RFC 8216 (https://www.rfc-editor.org/rfc/rfc8216).
- Live edge age: derive from the last program-date-time anchor and complete segment durations. Default 900 seconds; HLS_MAX_EDGE_AGE=0 disables this check. Missing timestamps abstain, VOD exempt.
- Reject plain image/HTML segment bodies; FFmpeg remains the actual decode test.
- Adaptive HLS tries up to three resolution-ranked variants, measuring speed before acceptance. This does not replace global stream quality ranking.
- Exact ESPN network corroboration recorded only after an independently verified event match. Never used to invent a broadcast or move a channel.
- Report multi-feed verified events without removing alternatives or renaming favorites.

Two free broadcaster feeds were added to sources/free-sports-broadcasters.m3u. Both returned HTTP 200 master and media playlists with current timestamps in external tests; runner decode verification remains required. The playlist is included in the existing sync. Source references:
- https://www.redbullmediahouse.com/en/partnerships/media-partnerships/
- https://github.com/iptv-org/iptv/issues/34695
- https://www.sportsgrid.com/where-to-watch
- https://github.com/freecasthub/public-iptv/blob/main/sports.m3u

StreamFree, DaddyLive, PPV.st and AK47Live were not added: no independently verified authorized direct media feed. No bypass of provider access controls or private credentials, no new persistent relay.
