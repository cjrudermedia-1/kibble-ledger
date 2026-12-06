"""Verify channel cap, feed separation, region exclusions and 24/7 sorting."""
import lineup_policy as lp
import run
import categories

def entry(name,url,group="Entertainment",tvg="",source="Test"):
    e=run.Entry(f'#EXTINF:-1 tvg-id="{tvg}" group-title="{group}" source="{source}",{name}',url)
    return e

def decide(n,g="",tvg=""):
    return lp.classify(n,g,categories.classify(lp.display_name(n),g,None,"https://example.org/one",tvg),tvg)

def test():
    assert lp.display_name("EN 24/7 | Friendsⓧ")=="24/7: Friendsⓧ"
    assert lp.display_name("EN | CNN")=="CNN"
    assert lp.display_name("Entertainment Tonight")=="Entertainment Tonight"
    assert not lp.loop("PBS (720p) [Not 24/7]")
    assert decide("24/7: Money Heist","EN - 24/7")["category"]=="Crime & Mystery"
    assert decide("24/7: Peter Kays Car Share","EN - 24/7")["category"]=="Comedy"
    assert decide("EN 24/7 | Fosters Home For Imaginary Friendsⓧ","EN - 24/7")["category"]=="Anime & Animation"
    assert decide("24/7: Unknown fictional title","EN - 24/7")["category"]=="24/7 - Series"
    assert decide("24/7: Unknown fictional film","EN - 24/7 Movies")["category"]=="24/7 - Movies"
    for n,g,tvg in [("Comedy Central UK HD","EN - Entertainment UK","ComedyCentral.uk"),
                    ("Comedy Central Latin America","Entertainment","ComedyCentral.ar"),
                    ("Arirang","EN - Entertainment","Arirang.kr"),
                    ("BBC Alba UK","EN - Local UK BBC","BBCAlba.uk"),
                    ("Some channel","FR - Divertissement",""),
                    ("24/7: Money Heist","EN - 24/7","")]:
        assert lp.exclusion_reason(n,g,tvg,decide(n,g,tvg)),n
    for n,g,tvg in [("BBC One UK","EN - Local UK BBC","BBCOne.uk"),
                    ("EN 24/7 | Top Gearⓧ","EN - 24/7",""),
                    ("CA | Los Angeles | PBS KCET","EN - Local PBS","KCET.us"),
                    ("Sky Sports Main Event UK","EN - Sports UK","SkySports.uk"),
                    ("TUDN","ES - Deportes","TUDN.mx")]:
        assert not lp.exclusion_reason(n,g,tvg,decide(n,g,tvg)),n
    rules=[("*","spanish",None),("*","international",None),("test","sports","bad")]
    assert lp.editorial_rules(rules,"TUDN","ES - Deportes",decide("TUDN","ES - Deportes"))==[rules[2]]
    rows=[];raw={};decisions={};health={}
    for i,(name,tvg,hist) in enumerate([
        ("Syfy (East) HD1 USA","Syfy.us","PPPPPP"),
        ("Syfy (East) HD2 USA","Syfy.us","PPPFPP"),
        ("Syfy (East) SD","Syfy.us","PPPPPP"),
        ("Syfy (West) HD","SyfyPacific.us","PPPPPP"),
        ("Syfy (West) SD","SyfyPacific.us","PPPPP"),
        ("Syfy (West) HD (Alt)","SyfyPacific.us","P"),
        ("Syfy (1080p)","Syfy.us","PPPPPP"),
        ("Comedy Central (East) HD","ComedyCentral.us","PPP"),
        ("Comedy Central (East) SD","ComedyCentral.us","PP"),
        ("Comedy Central (United States)","ComedyCentral.us","PPPP"),
        ("Comedy Central (West) HD","ComedyCentralPacific.us","PPP"),
        ("Comedy Central (West) SD","ComedyCentralPacific.us","PPP"),
        ("Comedy Central Pluto TV","ComedyCentralPluto.us","PPP"),
        ("EN 24/7 | Friendsⓧ","","PPP"),
        ("24/7: Friends","","PPPP"),
        ("24/7: Friends (720p)","","PPPPPP"),
        ("24/7: Perry Mason (1957)","","PPP"),
        ("24/7: Perry Mason (2020)","","PPP")]):
        u=f"https://host{i%3}.example.org/{i}";e=entry(name,u,tvg=tvg)
        raw[u]=entry(name,u,tvg=tvg);run.set_attr(e,"tvg-id",run.stable_id(u))
        decisions[e.attr("tvg-id")]=decide(name,"Entertainment",tvg)
        health[u]={"h":hist,"ok":99999,"metrics":{"startup_s":1,"speed_ratio":3}}
        rows.append((0,e))
    kept,removed,families=lp.select(rows,raw,decisions,{},health,set(),100000)
    assert len(kept)==12,(len(kept),families)
    assert len(removed)==6
    names=[e.name for _,e in kept]
    assert "Syfy (East) HD2 USA" not in names
    assert "Syfy (West) HD (Alt)" not in names
    assert "Comedy Central Pluto TV" in names
    assert "24/7: Perry Mason (1957)" in names and "24/7: Perry Mason (2020)" in names
    # A US affiliate and a different city are distinct, not national copies.
    e=entry("ABC WABC","https://one.example.org/abc",tvg="WABC.us")
    f=entry("ABC KABC","https://two.example.org/abc",tvg="KABC.us")
    assert lp.identity(e)!=lp.identity(f)
    east=entry("Syfy (East) HD US","https://one.example.org/one",tvg="Syfy.us")
    other=entry("Syfy HD2 USA","https://two.example.org/two",tvg="Syfy.us")
    assert lp.identity(east)==lp.identity(other)
    assert lp.loop_key("24/7: Austin Powers Movies")==lp.loop_key("EN 24/7 | Austin Powers")
    assert lp.loop_key("24/7: Star Trek Movies")!=lp.loop_key("24/7: Star Trek")
    a=entry("NY | NYC | ABC WABC HD1","https://one.example.org/local","Local Stations","ABCWABC.us")
    b=entry("ABC WABC (1080p)","https://two.example.org/local","Local Stations","WABC-DT.us")
    d={"category":"Local Stations"}
    assert lp.identity(a,decision=d)==lp.identity(b,decision=d)
    c=entry("ABC WABC 7.2","https://three.example.org/local","Local Stations","WABC-DT2.us")
    assert lp.identity(a,decision=d)!=lp.identity(c,decision=d)
    print("Lineup policy: region, language, sports exception, loop classification, stable feed cap and reliability ranking passed.")
def test_priority_and_stickiness():
    rows=[];raw={};decisions={};health={};previous=set()
    def add(name,slug,group,tvg,h,prior=False,now=100000,ok=None,dma=""):
        u="https://"+slug+".example.org/live";e=entry(name,u,group,tvg)
        raw[u]=entry(name,u,group,tvg);run.set_attr(e,"tvg-id",run.stable_id(u))
        d={"category":group,"source_group":group,"geography":{"dma":dma} if dma else {}}
        decisions[e.attr("tvg-id")]=d
        health[u]={"h":h,"ok":now-10 if ok is None else ok,"metrics":{"speed_ratio":5 if "new" in slug else 2}}
        rows.append((0,e))
        if prior:previous.add(u)
        return u
    old=add("24/7: Friends","old","Comedy","","PPPPPF",True)
    new=add("EN 24/7 | Friends","new","Comedy","","PPPPPP")
    add("MeTV","metv1","Classic TV","MeTV.us","PPP")
    add("MeTV HD","metv2","Classic TV","MeTV.us","PPP")
    add("HBO","hbo1","Movie Channels","HBO.us","PPP")
    add("HBO HD","hbo2","Movie Channels","HBO.us","PPP")
    add("Sky Sports Main Event","sky1","Sports - General Networks","Sky.uk","PPP")
    add("Sky Sports Main Event HD","sky2","Sports - General Networks","Sky.uk","PPP")
    add("ESPN","espn1","Sports - General Networks","ESPN.us","PPP")
    add("ESPN HD","espn2","Sports - General Networks","ESPN.us","PPP")
    add("ABC WABC","ny1","Local Stations","WABC.us","PPP")
    add("ABC WABC HD","ny2","Local Stations","WABC.us","PPP")
    add("NBC KSHB","kc1","Local Stations - Kansas City","KSHB.us","PPP",dma="Kansas City")
    add("NBC KSHB HD","kc2","Local Stations - Kansas City","KSHB.us","PPP",dma="Kansas City")
    add("24/7: Star Wars","loop1","Movie Channels","","PPP")
    add("24/7: Star Wars HD","loop2","Movie Channels","","PPP")
    kept,_,_=lp.select(rows,raw,decisions,{},health,previous,100000)
    keys={e.url for _,e in kept}
    assert old in keys and new not in keys
    assert len(kept)==12,len(kept)
    health[old]["h"]="PPPPFF"
    kept,_,_=lp.select(rows,raw,decisions,{},health,previous,100000)
    keys={e.url for _,e in kept}
    assert new in keys and old not in keys
    # No switch to a candidate with only one successful check.
    health[new]["h"]="P"
    kept,_,_=lp.select(rows,raw,decisions,{},health,previous,100000)
    assert old in {e.url for _,e in kept}
    # Real catalog variants: equivalent branding and quality labels.
    for a,b in [
        ("MS NOW HD1 US","USA | MSNBCⓧ (Backup)"),
        ("Fox News Channel","Fox News HD"),
        ("TCM (East) SHD","Turner Classic Movies"),
        ("Hallmark Mystery (East) FHD","Hallmark Movies & Mysteries"),
        ("NFL Red Zone (PXM)ⓧ","NFL RedZone UHD"),
        ("MeTV (East) HD","Me TV")]:
        first=entry(a,"https://one.example.org/test",tvg="")
        second=entry(b,"https://two.example.org/test",tvg="")
        assert lp.identity(first)==lp.identity(second),(a,b,lp.identity(first),lp.identity(second))
    assert lp.identity(entry("TCM (West)","https://one.example.org/test"))!=lp.identity(entry("TCM (East)","https://two.example.org/test"))
    print("Default singleton, priority exceptions, foreign sports singleton, recording-safe incumbent failover and observed aliases passed.")

def test_epg_and_display():
    import gzip
    import tempfile
    from pathlib import Path
    assert lp.published_name("24/7: Fast and Furious Movies")=="Fast and Furious Movies (24/7)"
    assert lp.published_name("Friends (24/7)")=="Friends (24/7)"
    assert lp.loop_key("Friends (24/7)")==lp.loop_key("24/7: Friends")
    assert lp.published_name("PBS [Not 24/7]")=="PBS [Not 24/7]"
    assert lp.published_group("24/7: Friends","Comedy",{"category":"Comedy"})=="24/7 - Series"
    assert lp.published_group("24/7: Fast and Furious Movies","Movie Channels",{"category":"Movie Channels"})=="24/7 - Movies"
    assert lp.published_group("CNN","EN - News",{"category":"News"})=="News"
    assert lp.identity(entry("Showtime Extreme (East)","https://a.example.org/1"))==lp.identity(entry("Showtime Extreme","https://b.example.org/1"))
    assert lp.identity(entry("Showtime FamilyZone (East)","https://a.example.org/2"))==lp.identity(entry("Showtime Family (East)","https://b.example.org/2"))
    assert lp.identity(entry("Showtime Extreme (West)","https://a.example.org/3"))!=lp.identity(entry("Showtime Extreme (East)","https://b.example.org/3"))
    a=entry("Example TV","https://a.example.org/4","Entertainment","a")
    b=entry("Example Television","https://b.example.org/4","Entertainment","b")
    c=entry("Unrelated Channel","https://c.example.org/4","Entertainment","c")
    rows=[(0,a),(0,b),(0,c)]
    guides={e.url:{"verified":True,"guide_id":"Example.us"} for e in (a,b,c)}
    health={e.url:{"h":"PPP","ok":100000} for e in (a,b,c)}
    kept,removed,_=lp.select(rows,{}, {},guides,health,{a.url},100000,schedules={"a":"same","b":"same","c":"same"})
    assert len(kept)==2 and b.url in removed and c.url not in removed
    assert len(lp.select(rows,{}, {},guides,health,{a.url},100000,schedules={"a":"one","b":"two","c":"one"})[0])==3
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"guide.gz"
        xml="<tv>"+''.join(f'<programme channel="{cid}" start="202601010{i}0000 +0000" stop="202601010{i+1}0000 +0000"><title>Film {i}</title></programme>' for cid in ("a","b") for i in range(3))+"</tv>"
        with gzip.open(path,"wt") as f:f.write(xml)
        sig=lp.schedule_fingerprints(path,{"a","b"},1767225600)
        assert sig["a"]==sig["b"]
    print("Final naming, continuous groups, Showtime multiplex aliases and multi-programme EPG duplicate evidence passed.")

if __name__=="__main__":test();test_priority_and_stickiness();test_epg_and_display()
