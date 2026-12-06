# Lineup policy: 2026-12-05
Maximum two eligible URLs per equivalent channel identity and distinct feed.
Published alternatives are ranked by observed playback history, recency, measured
performance, guide reliability for priority stations, and stable existing IDs.
A similarly reliable backup on an independent hostname is preferred. Quality
labels alone do not establish actual playback quality. Alternate candidates stay
in internal source/health data so future comprehensive syncs can restore them.

Non-US/foreign-language channels are filtered on positive source group, language,
TVG identity and name evidence. International sports remain eligible; blanket
international/Spanish exclusion rules are bypassed only for such sports, with
specific editorial exclusions preserved. Recognizable English BBC and selected
English programmes are explicitly excepted; non-English BBC feeds are not.

Continuous programme feeds use a curated exact-title category table. When no
specific title is verified, explicit series or movie loop groups are used rather
than unrelated keyword categories. Existing normal linear TV remains distinct
from loops. Leading EN provider prefixes are removed from published names.
Retained stream IDs and public URLs remain unchanged, but removed alternative
IDs and changed EN titles can affect favorites or recordings. The policy audit
lists removed IDs and selection details. Unknown region/audio cannot be proven
from metadata alone; do not infer a country from an IP or title substring.

## Stricter backup policy
Default cap is one. A second stream is permitted only for explicitly named popular US networks, recognized US linear movie/sports networks, positively identified US sports, verified live event feeds, or Kansas City/Wichita affiliates. Continuous show/film loops and other local affiliates remain singletons. International sports remain eligible but normally singletons. Popularity list is a conservative editorial selection informed by Nielsen's 2025 total/adults 18–49 and 2025–26 season rankings; sources are in config/lineup-policy.json. These rankings do not measure individual IPTV reliability.

After initial compaction, selected published URLs remain incumbents. Higher speed or a single failure alone cannot cause replacement. An eligible incumbent is displaced only on sustained failure (two consecutive failed observations or expired 24-hour recording grace) with a replacement that has three consecutive passes and a recent successful check. Source disappearance, editorial exclusion or definitive VOD rejection can still remove an identity. Actual TiviMate favorites cannot be migrated remotely; never assign a removed stream's stable ID to an unrelated URL.

Observed equivalent branding and quality labels are normalized in identity matching (MSNBC/MS NOW, Fox News/Fox News Channel, TCM/Turner Classic Movies, Hallmark Mystery, NFL RedZone and MeTV spellings). Display names/IDs remain unchanged for selected existing streams. Explicit West feeds stay distinct. MSNBC rebrand: https://www.sec.gov/Archives/edgar/data/2067876/000119312525306792/d894612dex991.htm
