# Category and real EPG QA, December 5, 2026

Baseline 2d4f85bf1991986eb0bf2fcf725bc88d807dbf57: audited the published lineup and saved guide map for all 2,653 entries, including 22 General TV Networks. CW and Fox had non-generic exact-ID mappings to WGN-DT.us_locals1 and WFXT-DT.us_locals1 respectively. The original Buddy cached playlist explicitly supplies these IDs. WGN Chicago returned to The CW September 1, 2024; WFXT is Boston's Fox 25. These establish provider-declared guide identity, not frame-level broadcast verification. Source-specific EPG alternatives for the same station: epg.pw WGN-DT 470335 and WFXT-DT 470816; never use a different affiliate to manufacture coverage. Current coverage wins among compatible priority station matches. When current real coverage expires, the next sync retries guide sources. Unavailable upstream schedules remain honestly marked generic rather than taking down the entire playlist.

Added 98 exact canonical aliases for observed identities; exact alias outranks lower-specificity genre/source label unless a structured event or configured override applies. Existing exclusion rules still apply, so incorrectly categorized excluded channels are removed. Do not infer language from a region alone.

Every successful publication writes .schedule/channel-qa.json with one row per published channel, category rationale, guide identity, actual vs generic programme counts, current real status and current title/stop. The publication manifest distinguishes real listings anywhere in the guide from real listings covering the current time and summarizes CW/Fox. The separate classification audit remains available in Actions artifacts. This is a repeatable evidence audit; opaque titles and generic schedule gaps remain for review, not automatically asserted correct.

References:
- https://github.com/cjrudermedia-1/kibble-ledger/blob/2d4f85bf1991986eb0bf2fcf725bc88d807dbf57/cache/buddy-0501ae16.m3u
- https://thedesk.net/2024/05/nexstar-moving-cw-network-to-wgn-tv-9/
- https://www.rabbitears.info/market.php?facility_id=6463&request=print_station
- https://epg.pw/channels/470335/20261203.html
- https://www.epg.pw/channels/470816/20261123.html
- https://www.insp.com/
- https://www.motoamerica.com/motoamerica-enters-a-new-era-of-growth-with-record-viewership-attendance-and-social-reach/
- https://www.foxweather.com/how-to-watch-fox-weather-on-tv
- https://www.weathernationtv.com/about-us

Follow-up: audited normalized channel names across all published groups; identified further conflicting BBC News, Fox News Channel, Ryan and Friends, Jamie Oliver, Love Pets, Reelz Famous & Infamous, and OuterSphere placements. Added 7 exact identity aliases. Broad or ambiguous identities such as Backstage remain for evidence review. The existing public-integrity workflow now explicitly fails when a present CW/Fox priority network has only a current generic placeholder, and runs on changes to its own code, in addition to its hourly schedule. A failed public health check never rewrites the playlist.
