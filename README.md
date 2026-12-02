# Merged state playlist

`merged.m3u` combines the playlists listed in `playlists.txt` into one file. Each playlist gets its own group. A GitHub Actions workflow refreshes it every 10 to 20 minutes, at random.

Playlist URL after the first run:

```
https://raw.githubusercontent.com/cjrudermedia-1/kibble-ledger/main/merged.m3u
```

## Change playlists or group titles

Edit `playlists.txt`. One playlist per line:

```
Group Title | Playlist URL
```

- Change the URL to swap a playlist.
- Change the text on the left to rename its group.
- Delete the line, or put `#` in front of it, to remove a playlist.
- Groups appear in the same order as the lines. Channels are sorted A to Z inside each group.
- If a stream is in two playlists, it stays only in the first group.

You can edit the file on github.com (pencil icon). The change applies on the next run, or run the workflow by hand from the Actions tab.

## Files

- `playlists.txt`: the list of playlists and group titles.
- `scripts/merge_playlists.py`: fetches, removes duplicates, sets groups, writes `merged.m3u`.
- `.github/workflows/merge-playlists.yml`: the scheduled job.
- `cache/`: last good copy of each playlist. Used when a fetch fails.
- `.schedule/next-run`: Unix time of the next due run.

## Settings

Set these in the workflow `env:` block.

| Variable | Default | Purpose |
|---|---|---|
| `OUTPUT` | `merged.m3u` | Output file |
| `CHECK_LINKS` | `0` | Set to `1` to drop streams that do not respond |

## Setup

1. Push these files to the default branch.
2. In Settings > Actions > General > Workflow permissions, select "Read and write permissions".
3. In the Actions tab, run "Merge playlists" once by hand.

## Notes

- GitHub can delay scheduled runs, so real gaps can be longer than 20 minutes.
- Each due run commits `.schedule/next-run`. That adds about 70 to 140 commits per day, and it keeps the repo active so GitHub does not turn off the schedule after 60 days.
- Sources: [iptv-org/iptv](https://github.com/iptv-org/iptv). iptv-org lists only publicly available streams. Check each channel's terms before you share the playlist.
