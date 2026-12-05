# LiveDemon integration (2026-12-05)

Primary: https://raw.githubusercontent.com/demonlive-SAS/livedemon/main/combined_playlist.m3u
Declared XMLTV: https://raw.githubusercontent.com/demonlive-SAS/epg-light/main/epgs/light-epg.xml.gz (the original header uses the equivalent GitHub raw redirect URL).
Observed 20,593 EXTINF records; 24 Kansas City and 17 Wichita/Hutchinson explicit market records, including alternate feeds, Spanish and offline entries. No assertion of working playback or redistribution rights is made from catalog metadata.

Ledger retains existing exclusions, global VOD protection, stable URL-derived IDs, health checks, EPG identity validation and atomic publication. Offline/wrong-info groups from LiveDemon are rejected. Source labels are mapped to canonical categories, not copied as folders. Two new groups are Local Stations - Kansas City and Local Stations - Wichita (including Hutchinson). Station identity is required; Wichita Falls, sports team feeds and regional sports networks are not local station groups. Parent Local Stations exclusions also apply.

Recovery: on primary download failure, keep the last good primary cache and consult the five pinned public files actually used by the upstream generator (300rip-wo-events, rocket300, pxm, s247 and direct). Merge only unique candidate stream URLs, never replace the last good primary cache with a partial snapshot. If no cache exists, try those files alone. Every recovered candidate goes through normal validation. The pinned snapshot is not a complete mirror and its streams can expire. The guide URL remains independently checked.

Large-source scaling: 20 check shards maximum; prioritize already published streams, then local-market candidates; extend fetch and guide time budgets. Overall dead count from a new source no longer blocks all healthy existing channels; existing protected-channel outage guard remains. Initial publication refuses unchecked streams after widespread failures.

References: https://github.com/demonlive-SAS/livedemon/blob/main/combine_remote_playlists_with_epg.py ; https://github.com/demonlive-SAS/Private-m3u-2/tree/05bc71fb5535199b022ad699d5cc8beb608874ba ; https://wheresiton.com/local-channels/wichita ; https://www.tvchannellists.com/w/List_of_over-the-air_television_stations_in_Wichita-Hutchinson .
