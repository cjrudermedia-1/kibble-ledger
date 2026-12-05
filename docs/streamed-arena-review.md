# Streamed Arena source review

Reviewed Streamed Arena v1.8.6, MIT application code, https://github.com/Braedennn/streamed-arena.

Ledger already uses ESPN scoreboard data, canonical team matching, event state, XMLTV and FFmpeg health checks. This change retains ESPN broadcaster labels from both competition broadcasts and geoBroadcasts, and includes them in verified event state. The labels are metadata only, not proof of a playable channel or broadcasting rights. No new provider streams, media relays, or access-control workarounds are introduced; the existing playlist source configuration is unchanged.

Relevant upstream design: lib/server/board.ts (networksOf). Other reviewed modules include lib/server/sources/providers/{strmfree,daddylive,ppv,ak47live}.ts and lib/server/direct/probe.ts. Provider playback requires more than a static playlist; the app's own server maintains its media delivery. Do not confuse a public event listing with an authorized direct HLS feed.

Implementation is independent Python code, not a copy of the TypeScript implementation.
