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
    assert len(kept)==13,(len(kept),families)
    assert len(removed)==5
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
if __name__=="__main__":test()
