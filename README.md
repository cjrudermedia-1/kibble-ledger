# Merged playlist

`merged.m3u` combines the playlists listed in `playlists.txt` into one file. A GitHub Actions workflow refreshes it every 10 to 20 minutes, at random. Channels keep their original group titles.

Playlist URL:

```
https://raw.githubusercontent.com/cjrudermedia-1/kibble-ledger/main/merged.m3u
```

## Swap, add or remove playlists

1. Open `playlists.txt` on github.com and click the pencil icon.
2. Edit the lines. Each line is `Source Label | URL or file path`.
3. Click "Commit changes". A run starts right away.
4. Open the Actions tab, click the newest "Merge playlists" run, and read the summary table. It shows each source, whether it loaded, and how many channels it gave.

What works on the right side of a line:

| Type | Example |
|---|---|
| Any public M3U or M3U8 link | `https://example.com/list.m3u` |
| A playlist in another GitHub repo | `https://raw.githubusercontent.com/user/repo/main/list.m3u` |
| A gzip-compressed playlist | `https://example.com/list.m3u.gz` |
| A file in this repo | `sources/my-list.m3u` (upload it to the `sources/` folder) |

Playlists are merged top to bottom. If the same stream URL appears in two playlists, only the first keeps it. Playlists are downloaded in parallel, so adding more does not slow the run much.

Before you commit, open each new URL in a browser. It must show text with lines that start with `#EXTINF`. A login page, a web page, or a `github.com/.../blob/...` link will not work. For GitHub files, use the "Raw" link.

### If a source fails

- The summary table shows `FAILED, used cached copy` if the playlist could not be downloaded but an earlier copy exists. The old channels stay in the merged file.
- `FAILED, no cache` means the source never loaded. Check the URL in a browser. It must return the playlist text, not a web page.
- A run also fails if every source fails. The existing `merged.m3u` is left unchanged.

## How to tell where a channel came from

The top of `merged.m3u` lists every merged playlist:

```
# source: Texas | 24 channels | https://iptv-org.github.io/iptv/subdivisions/us-tx.m3u
```

Each channel also carries a `source` attribute. Players ignore it.

```
#EXTINF:-1 tvg-id="..." group-title="General" source="Texas",ABC KTRK-TV (1080p)
```

EPG (TV guide) links from the source playlists (`x-tvg-url` or `url-tvg`) are combined into the first line of `merged.m3u`.

## Settings

Set these in the `env:` block of `.github/workflows/merge-playlists.yml`.

| Variable | Default | Purpose |
|---|---|---|
| `CHECK_LINKS` | `1` | Drop streams that are clearly dead (404, 410, unknown host, refused connection). Streams that time out or return 403 are kept, since that is often geo or load related. The check sends each stream's own referrer and user agent, including Kodi-style `url\|referer=...` suffixes. |
| `LINK_BUDGET` | `240` | Total seconds the link check may take. Streams not checked in time are kept, so large playlists never stall a run. |
| `SKIP_LABELS` | empty | Drop channels by name label, e.g. `Not 24/7,Geo-blocked` |
| `DEDUPE_BY_ID` | `0` | Set to `1` to also drop channels whose `tvg-id` was already seen. Off by default because some playlists reuse one `tvg-id` for several feeds. |
| `OUTPUT` | `merged.m3u` | Output file |

Safety checks:
- A playlist that fails to download, or comes back empty, is replaced by its last good copy in `cache/`.
- If the link check marks more than half the channels dead, the check is ignored for that run.

## Files

- `playlists.txt`: the list of playlists and their source labels.
- `sources/`: optional local `.m3u` files.
- `scripts/merge_playlists.py`: fetches, removes duplicates, tags sources, writes `merged.m3u`. Standard library only.
- `.github/workflows/merge-playlists.yml`: the scheduled job.
- `cache/`: last good copy of each playlist, named by label and a short code from its URL. Renaming a label keeps its cache. Copies of playlists you remove are deleted on the next run.
- `.schedule/next-run`: Unix time of the next due run.

## Run it on your computer

```
python3 scripts/merge_playlists.py
```

Requires Python 3.10 or later. No packages to install.

## Notes

- GitHub can delay scheduled runs, so real gaps can be longer than 20 minutes. The 5 minute check is offset from the top of the hour, when GitHub's scheduler is busiest.
- Each due run commits `.schedule/next-run`. That adds about 70 to 140 commits per day, and it keeps the repo active so GitHub does not turn off the schedule after 60 days.
- The repo is public, so anyone with the URL can use `merged.m3u`. Only add playlists whose streams you are allowed to share.
