"""End-to-end offline production-stage fixture; no external stream requests."""
import datetime as dt
import os
import tempfile
from pathlib import Path
import run
import guide
import events
import validate_publication

def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        old=os.getcwd()
        os.chdir(root)
        try:
            os.environ["GUIDE_URL"]="https://example.invalid/guide.xml.gz"
            run.REPO_ROOT=root
            run.SOURCES_FILE=Path("playlists.txt")
            run.LINEUP_FILE=Path("lineup.txt")
            run.OUTPUT=Path("ledger.m3u")
            run.CACHE_DIR=Path("cache")
            run.HEALTH_FILE=Path(".schedule/health.json")
            run.CHECK_LINKS=True
            events.refresh_espn=lambda *a,**k: {}
            direct="https://example.invalid/hbo/playlist.m3u8"
            news="https://example.invalid/news/playlist.m3u8"
            blocked="https://blocked.example.invalid/bad"
            (root/"playlists.txt").write_text(f"STREAM: HBO | {direct}\nBundle | bundle.m3u\nBLOCK | blocked.example.invalid\n")
            (root/"bundle.m3u").write_text(f'#EXTM3U\n#EXTINF:-1 group-title="Movies",Duplicate HBO\n{direct}\n#EXTINF:-1 group-title="News",News\n{news}\n#EXTINF:-1,Blocked\n{blocked}\n#EXTINF:-1 group-title="Religious",Excluded\nhttps://example.invalid/excluded\n')
            (root/"lineup.txt").write_text("[EXCLUDED]\n* | Religious\n[INCLUDED]\n")
            prep=run.stage_fetch()
            assert prep is not None and len(prep["entries"])==2
            assert [e.name for _,e in run.prep_entries(prep)]==["HBO","News"]
            guide.build(prep,[])
            # Synthetic PASS outcomes only test the production control flow.
            # They do not assert actual network playback.
            results={direct:[run.ALIVE,"fixture"],news:[run.ALIVE,"fixture"]}
            assert run.stage_publish(prep,results)==0
            data=validate_publication.validate(run.OUTPUT,guide.GUIDE_OUTPUT,os.environ["GUIDE_URL"],strict=True)
            assert data["channels"]==2 and data["current_guide_channels"]==2
            entries=run.parse(run.OUTPUT.read_text())
            assert {e.url:e.attr("tvg-id") for e in entries}=={url:run.stable_id(url) for url in (direct,news)}
            assert run.stage_publish(prep,results)==0
            assert {e.url:e.attr("tvg-id") for e in run.parse(run.OUTPUT.read_text())}=={url:run.stable_id(url) for url in (direct,news)}
            assert "Religious" in run.LINEUP_FILE.read_text()
            assert run.stage_publish(prep,{direct:[run.VOD,"finite HLS"],news:[run.ALIVE,"fixture"]})==0
            assert {e.url for e in run.parse(run.OUTPUT.read_text())}=={news}
            assert run.load_health()[direct]["vod"] is True
            assert run.stage_publish(prep,{news:[run.ALIVE,"fixture"]})==0
            assert {e.url for e in run.parse(run.OUTPUT.read_text())}=={news}
            assert run.stage_publish(prep,results)==0
            assert {e.url for e in run.parse(run.OUTPUT.read_text())}=={direct,news}
            # Ended broadcasts remain excluded on an inconclusive probe.
            # The verified replacement must return with its stable channel ID.
            key = guide.BOOMERANG_STREAM
            prep["entries"].append([1, f'#EXTINF:-1 tvg-id="{guide.BOOMERANG_ID}" group-title="Kids",Boomerang Classic', key, []])
            for verdict in (run.VOD, run.UNKNOWN, run.ALIVE):
                assert run.stage_publish(prep,{**results,key:[verdict,"fixture"]})==0
                classic = [e for e in run.parse(run.OUTPUT.read_text()) if e.url == key]
                if verdict == run.ALIVE:
                    assert len(classic)==1 and classic[0].attr("tvg-id")==run.stable_id(key)
                    assert run.load_health()[key]["h"]=="P"
                else:
                    assert not classic and run.load_health()[key]["vod"]
            print("Direct stream, duplicate filtering, exclusions, guide generation, production candidate and stable ID integration passed.")
        finally:os.chdir(old)
if __name__=="__main__":main()
