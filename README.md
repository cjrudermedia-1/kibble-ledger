# Merged state playlist

`merged.m3u` combines the playlists listed in `playlists.txt` into one file. Channels keep their original group titles. A GitHub Actions workflow refreshes it every 10 to 20 minutes, at random.

Playlist URL after the first run:

```
https://raw.githubusercontent.com/cjrudermedia-1/kibble-ledger/main/merged.m3u
```

## Change playlists

Edit `playlists.txt`. One playlist per line:

```
Source Label | Playlist URL
```

- Change the URL to swap a playlist.
- Change the text on the left to rename its source label.
- Delete the line, or put `#` in front of it, to remove a playlist.
- Channels keep the `group-title` from their own playlist.
- Channels are listed by source, in the order of the lines, and A to Z within each source.
- If a stream is in two playlists, it stays only under the first source.

## How to tell where a channel came from

The top of `merged.m3u` lists every merged playlist:

```
# source: Texas | 25 channels | https://iptv-org.github.io/iptv/subdivisions/us-tx.m3u
```

Each channel also carries a `source` attribute. Players ignore it.

```
#EXTINF:-1 tvg-id="..." group-title="General" source="Texas",ABC KTRK-TV (1080p)
```

You can edit the file on github.com (pencil icon). Saving it starts a run right away.

## Files

- `playlists.txt`: the list of playlists and their source labels.
- `scripts/merge_playlists.py`: fetches, removes duplicates, tags sources, writes `merged.m3u`.
- `.github/workflows/merge-playlists.yml`: the scheduled job.
- `cache/`: last good copy of each playlist. Used when a fetch fails.
- `.schedule/next-run`: Unix time of the next due run.

## Settings

Set these in the workflow `env:` block.

| Variable | Default | Purpose |
|---|---|---|
| `OUTPUT` | `merged.m3u` | Output file |
| `CHECK_LINKS` | `1` | Drop streams that are clearly dead (404, 410, unknown host, refused connection). Streams that time out or return 403 are kept, since that is often geo or load related. |
| `SKIP_LABELS` | empty | Drop channels by iptv-org name label, e.g. `Not 24/7,Geo-blocked` |

Safety checks:
- A playlist that fails to download, or comes back empty, is replaced by its last good copy in `cache/`.
- If the link check marks more than half the channels dead, the check is ignored for that run.
- Duplicates are removed by stream URL and by `tvg-id`. The first source listed keeps the channel.

## Setup

1. Push these files to the default branch.
2. In Settings > Actions > General > Workflow permissions, select "Read and write permissions".
3. In the Actions tab, run "Merge playlists" once by hand.

## Notes

- GitHub can delay scheduled runs, so real gaps can be longer than 20 minutes. The 5 minute check is offset from the top of the hour, when GitHub's scheduler is busiest.
- Each due run commits `.schedule/next-run`. That adds about 70 to 140 commits per day, and it keeps the repo active so GitHub does not turn off the schedule after 60 days.
- Sources: [iptv-org/iptv](https://github.com/iptv-org/iptv). iptv-org lists only publicly available streams. Check each channel's terms before you share the playlist.
