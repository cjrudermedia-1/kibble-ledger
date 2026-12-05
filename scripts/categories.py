"""Sort channels into one shared set of categories (the group-title in ledger.m3u).

Order of evidence, first hit wins:
  1. a US broadcast call sign in the name (KGW-TV, WABC)        -> Local Stations
  2. words in the channel name ("news", "movies", "en espanol")
  3. the source playlist's own group (CeresLabX "Religious", ...)
  4. genres from the channel's guide listings (saved by guide.py)
  5. the stream host (public-access hosting such as telvue)
  6. Other
Edit RULES to move channels around; the self-test checks a set of examples.
Standard library only.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

OTHER = "Other"
NOT_WORKING = "Not Working"  # recently played, failing now; kept listed for recordings

# (category, pattern). Patterns run on lowercase text; \b is a word edge.
# Earlier rules win, so specific ones come before broad ones.
RULES: list[tuple[str, str]] = [
    ("Spanish", r"en espa[nñ]ol|\bespa[nñ]ol\b|\blatin[oa]s?\b|telemundo|univisi[oó]n|unim[aá]s|"
                r"\bestrella\b|azteca|\bnoticias\b|\bnovelas?\b|\bcine\s|\bpel[ií]culas?\b|"
                r"\bm[eé]xico\b|\bmexicana?\b|\bfutbol\b|\bf[uú]tbol\b|\bf[uú]tbol\b|\bcanal\b|\bse[nñ]al\b|\bteleformula\b|"
                r"\binfantil\b|\bcr[ií]men(es)?\b|\bcasos\b|\basombros\w*|\ben vivo\b|\bdeportes\b|\bcomedia\b|"
                r"\bmisterios?\b|\bdel\b|\bsin\b|\bhistorias\b|\bsala de\b|\bm[aá]s\b|\bcanela\w*|\bnovel\w*|\btudn\b|\btve\b|\bvenevisi[oó]n\b|\bquisqueya\b|\bsemillitas\b|\bhispan\w*|\bestrellatv\b|\bacci[oó]n\b|\bteve\b|\bgalavisi[oó]n\b|\bv-?me\b|\bpasiones\b|\bhoy\b|\bfamosos\b"),
    ("Weather", r"weather|accuweather|\bclima\b|\bstorm\b"),
    ("Ambient & Relaxation", r"\bvibes\b|\bfireplace\b|\byule ?log\b|\bambient\b|\brelax\w*|\bcalm\b|\bsleep\b|\bscreensaver\b|\bzen\b|\blo-?fi\b|\bslow tv\b"),
    ("Live Cams", r"\bcams?\b|\bwebcams?\b|\blive view\b|\bbeach ?cam|\bearthcam\b"),
    ("Business & Finance", r"\bbusiness\b|bloomberg|\bcnbc\b|fox business|\bcheddar\b|\bfinanc|\bmoney\b|"
                           r"\bmarkets?\b|\binvest|\bwall street\b|\bstocks?\b|\btrading\b|\bcrypto"),
    ("News", r"\busa today\b|\bthe first\b|\btoday all day\b|\bnews\b|\bnewsmax\b|\bnewsnation\b|\bcnn\b|\bmsnbc\b|\bcbsn\b|\blivenow\b|\breuters\b|"
             r"al jazeera|france 24|\bdw\b|euronews|sky news|\bi24\b|\bnhk world\b|\bcgtn\b|\bwion\b|"
             r"\bc-span\b|\bcspan\b|\bnewsy\b|\bjournal\b|\bheadlines?\b|\breport\b|\bpolitic|\bbreaking\b|\b60 minutes\b|\b20/20\b|\boan\b|\binfowars\b|\bwashington post\b|"
             r"\blife minute\b|\bthe hill\b|\bscripps\b|\bnbc now\b|\bcbs 24/7\b|\bfox weather\b|\bnewsmax\w*|\breal america\'?s voice\b|\bblaze\b"),
    ("Shopping", r"\bqvc\b|\bhsn\b|\bshop|\bjewelry\b|\bdeals?\b|\bshophq\b|\bshopping\b|\bmarketplace\b"),
    ("Religious", r"\bchurch\b|\bchrist(?!mas)|\bgod\b|\bgospel\b|\bfaith\b|\bjesus\b|\bbible\b|\bcatholic\b|\bewtn\b|"
                  r"\btbn\b|\bdaystar\b|\b3abn\b|\bworship\b|\bministr|\bislam|\bquran\b|\btorah\b|\bjewish\b|"
                  r"\bprayer\b|\bsermon|\brevival\b|\bapostolic\b|word network|\bsalvation\b|\bholy\b|\bhope\b|"
                  r"\bgrace\b|\bpraise\b|\bbaptist\b|\bevangel|\bprophe|\btabernacle\b|\bshalom\b|\bmessiah\b|"
                  r"\bsmile\b|\bjuce\b|\bhillsong\b|\bcbn\b|\bgod tv\b|\bfaithful\b|\bspiritual\b"),
    ("Kids", r"\bninja kidz\b|\bzoomoo\b|\bsensical\b|\bcaillou\b|\bbatterypop\b|\bbrat\b|\bkiddo\+?|\bhi-5\b|\bturtles\b|\bkids?\b|\bpeppa\b|\bkartoon\w*|\bmister rogers\b|\bicarly\b|\blittle stars\b|\brainbow ruby\b|\bjack hanna\b|\bcartoons?\b|\bnick\b|nickelodeon|\bnicktoons\b|\bjunior\b|\bjr\.?\b|\btoons?\b|"
             r"\bbaby\b|babyfirst|pbs kids|sesame|\bbarney\b|teletubbies|pok[eé]mon|paw patrol|\bchildren|"
             r"\bpreschool|\bdora\b|\bblippi\b|\bcocomelon\b|\bspongebob\b|"
             r"\bpbs kids\b|\bduck ?tv\b|\bpowerpuff\b|\bmoonbug\b|\bryan'?s\b|\bstrawberry shortcake\b"),
    ("Anime & Animation", r"\byu ?gi ?oh\b|\bretrocrush\b|\bmidnight pulp\b|\bslugterra\b|\bsonic\b|\banime\b|\bsailor moon\b|\bone piece\b|\binuyasha\b|\bgundam\b|crunchyroll|naruto|yu-gi-oh|dragon ball|\banimation\b|\banimated\b|"
                          r"\bfuturama\b|\bsimpsons\b|\bfamily guy\b|\bking of the hill\b|\badult swim\b|\bdbz\b"),
    ("Holiday", r"christmas|\bholiday|\bxmas\b|\bhanukkah\b|\bhalloween\b|\bthanksgiving\b|\bnoel\b|\bsanta\b"),
    ("Game Shows", r"game shows?|\bsupermarket sweep\b|\bwipeout\b|\bgame\+|\bjeopardy\b|wheel of fortune|family feud|price is right|deal or no deal|"
                   r"match game|\bbuzzr\b|who wants to be|\bpress your luck\b|\bweakest link\b|\bgame show\b"),
    ("Gaming & Esports", r"\bteam liquid\b|\bgaming\b|\besports?\b|\bgamer\b|\bvideo ?games?\b|\btwitch\b|\bfortnite\b|"
                         r"\bminecraft\b|\bmachinima\b|\bign\b"),
    ("Sports", r"\buefa\b|champions league|\bmonster jam\b|\bmonster trucks?\b|\btop rank\b|\bbellator\b|\bpbr\b|\bsportszone\b|\bpfl\b|\brugby\w*|\bpickleball\w*|\bracer\b|\bpac[ -]?12\b|\bteam usa\b|\bninja warrior\b|\bvictory\+|\bsports\w*|\bespn\w*|\bfifa\w*|\baccdn\b|\bbig 12\b|\bhard knocks\b|\bthe ocho\b|\bsports?\b|\btennis\w*|\bpga\b|\bpokergo\b|\bvsin\b|\bespn\b|\bnfl\b|\bnba\b|\bmlb\b|\bnhl\b|\bmls\b|\bgolf\b|\btennis\b|\bsoccer\b|"
               r"\bfootball\b|\bbaseball\b|\bbasketball\b|\bhockey\b|\bracing\b|\bnascar\b|\bf1\b|\bformula\b|"
               r"\bmotorsport|\bboxing\b|\bufc\b|\bmma\b|\bwwe\b|\bwrestl|\bfight|\bpoker\b|\bolympic|"
               r"\bfanduel\b|\bdraftkings\b|\bgolf\w*|\bgolazo\b|\bdazn\b|\bsportsgrid\b|\bawsn\b|\bhorse\w*|\bbetting\b|\bstadium\b|\bpickleball\b|\bbowling\b|"
               r"\bbilliards\b|\bcycling\b|\bvolleyball\b|\brugby\b|\bcricket\b|\bathlet|\bsportsnet\b|"
               r"\bpac-12\b|\bbig ten\b|\bsec\b|\bacc\b|\bsurf|\bskate|\bski\b|"
               r"\bextreme\b|\brodeo\b|\bpbr\b|\bhorse\b|\bequestrian\b|\bswimming\b|\bnhra\b"),
    ("Outdoors", r"\boutdoors?\b|\boutside tv\b|\bpursuit\b|\bhunt|\bfishing\b|\bfish\b|\bcamping\b|\bwilderness\b|\bsportsman\b|"
                 r"\bangler\b|\bboating\b|\bbackcountry\b|\bwaypoint\b|\bmeateater\b|\bnautical\b|\bsailing\b|\bboats?\b"),
    ("Nature & Animals", r"\bwildearth\b|\bnature\w*|\bbeach\b|\banimals?\b|\bpets?\b|\bdogs?\b|\bcats?\b|\bwildlife\b|\bocean\b|"
                         r"\bearth\b|\bplanet\b|\bzoo\b|\baquarium\b|\bsafari\b|\bwild\b|\bbirds?\b|\bshark\b"),
    ("Science & Tech", r"\bscience\b|\boutersphere\b|\bxplore\b|\bcosmos\b|\btech\b|\btechnology\b|\bspace\b|\bnasa\b|\bastronom|\bengineer|"
                       r"\bmythbusters\b|\bhow it'?s made\b|\binventions?\b|\bgadget"),
    ("Food & Cooking", r"\bjamie oliver\b|\brachael ray\b|\bhungry\b|\bgusto\b|\bhot ones\b|\btasty\b|\bbon app[eé]tit\b|\bsweet escapes\b|\bfood\b|\bgordon ramsay\b|\bno reservations\b|\bcook|\bkitchen\b|\bchefs?\b|\brecipes?\b|\bbbq\b|\beats\b|\btastemade\b|"
                       r"\bbak(e|ing|ers?)\b|\bgourmet\b|\bdiner|\bwine\b|\bgrill"),
    ("Travel", r"\btravel|\broads?\b|\bjourneys?\b|\bdestinations?\b|\bexplore\b|\bvoyage|\bwanderlust\b|\bglobe\b|"
               r"\brick steves\b|\bscenic\b|\bslow tv\b|\btrains?\b|\bcruise\b"),
    ("Home & Lifestyle", r"\bhome\w*|\bproperty brothers\b|\brustic\b|\blocalish\b|\bgrowthday\b|\bgarden|\bdiy\b|\bdecor|\brenovat|\bhouse\b|\bdesign\b|\blifestyle\b|"
                         r"\bfashion\b|\bbeauty\b|\bstyle\b|\bwedding|\bmakeover\b|\breal estate\b|\btiny\b|"
                         r"\bflip|\bcraft"),
    ("Health & Fitness", r"\bfitness\b|\bhealth\b|\byoga\b|\bworkout\b|\bwellness\b|\bmedical\b|\bdoctor\b|"
                         r"\bnurse|\bhospital\b|\bmeditat|\bmindful"),
    ("Auto", r"\bchopper\w*|\bhagerty\b|\btest my ride\b|\bautomotion\b|\bmotor\b|\bcars?\b|\btop gear\b|\bpowernation\b|\brev and roll\b|\bauto\b|\bautos\b|\bmotor ?trend\b|\bgarage\b|\btrucks?\b|\bmotorcycle|"
             r"\bmechanic|\bhot rod\b|\bvehicle"),
    ("True Crime & Justice", r"\bcrimes?\b|\bkillers?\b|\bcults?\b|\b60 days in\b|\bthe first 48\b|\bnew detectives\b|\btrue crime\b|\blive pd\b|\bcaught in providence\b|\bmost evil\b|\bliving with evil\b|\bamerican crimes\b|\bcrime\b|\bcops\b|\bcourt\b|\bjustice\b|\bforensic|"
                             r"\binvestigat|\bdateline\b|\b48 hours\b|\bunsolved\b|\bjudge\b|\bbench\b|"
                             r"\bpolice\b|\bfbi\b|\bprison\b|\bjail\b|\bmurder\b|\bcold case\b|\binterrogat"),
    ("Crime & Mystery", r"\bmystery\b|\bnash bridges\b|\bperry mason\b|\bsilent witness\b|\bnew tricks\b|\bion\b|\bion plus\b|\bcriminal minds\b|\bblue bloods\b|\bmurder she wrote\b|\bmysteries\b|\bdetective\b|\bthriller|\bcsi\b|\bncis\b|law & order|"
                        r"law and order|\bsherlock\b|\bmidsomer\b|\bcolumbo\b|\bmatlock\b|\bmonk\b|\bwhodunit\b"),
    ("Sci-Fi & Fantasy", r"\bvan helsing\b|\bwalking dead\b|\bunxplained\b|sci-?fi|\bgalactica\b|\bdinos?\b|\bdinosaurs?\b|\bscifi\b|star trek|stargate|\bfantasy\b|x-files|doctor who|twilight zone|"
                         r"\bsyfy\b|\bsupernatural\b|\bparanormal\b|\baliens?\b|\bufo\b|\bmonsters?\b|\bunexplained\b"),
    ("Horror", r"\bhorror\b|\bhaunt\w*|\bevil\b|\bscream\b|\bfright|\bzombie|\bterror\b|\bscary\b|\bslasher\b|\bghost"),
    ("Westerns", r"\bdeath valley days\b|\bwesterns?\b|\brifleman\b|\bwanted:? dead or alive\b|\bcowboys?\b|\bgunsmoke\b|\bbonanza\b|\bfrontier\b|\bgrit\b|\bwild west\b|"
                 r"\brawhide\b|\byellowstone\b|\bheartland\b"),
    ("Reality", r"\bforged in fire\b|\bmountain men\b|\boperation repo\b|\bmarried\b|\blittle women\b|\bbring it\b|\bi survived\b|\btalent\b|\bax men\b|\btough jobs\b|\bcaught on tape\b|\bdanger\w*|\buntold stories\b|\bchallenge\b|\bwicked tuna\b|\bsay yes to the dress\b|\bultimate builds\b|\breality\b|\bamazing race\b|\bproject runway\b|\bfear factor\b|\bbiggest loser\b|\bmasked singer\b|\bcompetition\b|\bdisaster\b|\bantiques?\b|\bnext top model\b|\bbad girls club\b|\bshore\b|\bacapulco\b|\bmaking the team\b|\bvault\b|\bsurvivor\b|bar rescue|\bink\b|\bthe challenge\b|big brother|real housewives|"
                r"\bdating\b|love island|\bpawn\b|\bstorage\b|\bduck dynasty\b|\bdog the\b|\bhoarders\b|"
                r"\bintervention\b|\bteen mom\b|\bjersey shore\b|\bthe bachelor|\bdance moms\b|\bmillionaire\b|"
                r"\brescue\b|\bswamp\b|\bdeadliest\b|\bice road\b|\bgold rush\b|\bamerican pickers\b|\bpickers\b"),
    ("Comedy", r"\bnational lampoon\b|\bportlandia\b|\bafv\b|\bfunniest\b|\bhumor\b|\bthe conners\b|\broseanne\b|\btosh\.?0\b|\bcomedy\b|\banger management\b|\blol\b|\bsketchy\b|\bmst3k\b|\brifftrax\b|\bare we there yet\b|\bfail ?army\b|\bfails?\b|\bpranks?\b|\bridiculousness\b|\blaugh|\bfunny\b|\bsitcoms?\b|stand-?up|\bsnl\b|\bjokes?\b|\bcomedians?\b|"
               r"\bimprov\b|\bparody\b|\bseinfeld\b|\bfriends\b|\bthe office\b|\bcheers\b|\bfrasier\b|"
               r"\bthat '?70s show\b|\bhappy days\b|\bthree'?s company\b|\bmash\b|\bm\*a\*s\*h\b"),
    ("Classic TV", r"\balfred hitchcock\b|\bgold\b|\blone ranger\b|\b21 jump street\b|\bclassic|\bretro\b|\brewind\b|\bnostalgi|\bmetv\b|\bme tv\b|\bantenna\b|\bi love lucy\b|"
                   r"\bandy griffith\b|\bgilligan|\bbeverly hillbillies\b|\bleave it to beaver\b|\bthe brady\b|"
                   r"\bgreen acres\b|\bbewitched\b|\bstar trek\b|\bdecades\b|\bcozi\b|\bforever\b"),
    ("Black Entertainment", r"\ballblk\b|\bebony\b|\brevolt\b|\bdef jam\b|\bbet\b|\bbounce\b|\bcleo\b|\btv one\b|\bblack\b|\burban\b|\bbronze\b|\bkweli\b|\bthegrio\b|\bthe grio\b|\baspire\b"),
    ("Movies", r"\bmovie\w*|\btribeca\b|\bshout!? factory\b|\bparamount\+? picks\b|\bstories by amc\b|\bfilms?\b|\bcinema\b|\bcine\b|\bflix\b|\btheat(er|re)\b|\bblockbuster|"
               r"\bhallmark\b|\blifetime\b|\bpremiere\b"),
    ("Music", r"\bxite\b|\bbillboard\b|\biheart\w*|\bmusic\b|\bmtv\b|\bvh1\b|\bcmt\b|\bradio\b|\bhits\b|\brock\b|\bpop\b|\bjazz\b|\bclassical\b|"
              r"\bhip ?hop\b|\brap\b|\br&b\b|\breggae\b|\bconcerts?\b|\bkaraoke\b|\bvevo\b|\bstingray\b|"
              r"\bqello\b|\bqwest\w*|\btrace\b|\bjukebox\b|\b[6-9]0s\b|\b(19)?[6-9]0'?s\b|\bfm\b|\bdj\b|\bsongs?\b|\bsoul\b|\bblues\b|"
              r"\bdisco\b|\bmetal\b|\bpunk\b|\bedm\b|\btrance\b|\bhouse music\b|\bbluegrass\b|\bopry\b|"
              r"\bk-?pop\b|\bsalsa\b|\bmariachi\b|\bbanda\b|\bgrupera\b|\bcountry music\b|\bthe country network\b"),
    ("International", r"\bk ?stories\b|\bkmovies\b|\bcoreano\b|\bnaija\b|\bmama benz\b|\bfran[cç]ais|\brtr\b|\brtvi\b|\bpars\b|\btapesh\b|\bpanou\b|\btele pam\b|\bpacific island\b|\bviki\b|\bmaawj\b|\barmenia\w*|\bguangdong\b|\bmbc\b|\blbc\b|\bguyana\b|\bdiya\b|\bhozour\b|\bfilam\w*|\bsinovision\b|\bntd\b|\bzee\b|\bfrance\b|\bdeutsch|\bgerman\b|\bitalia|\barab|\bhindi\b|\bbollywood\b|"
                      r"\bkorean?\b|\bk-?drama\b|\bjapan|\bchinese\b|\bmandarin\b|\bcantonese\b|\bportugu|"
                      r"\bbrasil\b|\bbrazil|\bfilipino\b|\bpinoy\b|\btagalog\b|\bvietnam|\brussia|\bpolsk|"
                      r"\bpolish\b|\bgreek\b|\bturk|\bpersian\b|\bfarsi\b|\burdu\b|\bpunjabi\b|\btamil\b|"
                      r"\bafrica|\bnollywood\b|\bcaribbean\b|\bhaiti|\bindia\b|\bukrain|\barmenian\b|\bisrael"),
    ("Documentary & History", r"\bhistoria\b|\bmagellan\w*|\bcurse of oak island\b|\binwonder\b|\bwonder\b|\bdocumentar|\bdocs?\b|\bhistory\b|\bhistorical\b|\bbiograph|\bwar\b|"
                              r"\bmilitary\b|\bww ?ii\b|\bwwii\b|\bancient\b|\barchaeolog|\bcivilization|"
                              r"\bcuriosity\b|\bsmithsonian\b|\bnat ?geo|\bdiscovery\b|\bpbs\b|\bamerican experience\b"),
    ("Arts & Culture", r"\barts?\b|\bculture\b|\bopera\b|\bballet\b|\bmuseum\b|\bpoetry\b|\bliterat|"
                       r"\bphotograph|\bpainting\b|\bgallery\b"),
    ("Education", r"\beducation|\blearn|\bschool\b|\buniversity\b|\bcollege\b|\bted\b|\blectures?\b|"
                  r"\bhow-?to\b|\bacademy\b|\bclassroom\b|\bstudent|\bknowledge\b|\bkhan\b"),
    ("Government & Public Access", r"\bgovernment\b|\bgov\b|\bcity of\b|\bcounty\b|\bcouncil\b|"
                                   r"\bpublic access\b|\bcommunity\b|\bcable access\b|\bmunicipal|\btownship\b|"
                                   r"\btown of\b|\bvillage of\b|\bcity tv\b|\bctv\b|\bpeg\b|\blegislat|"
                                   r"\bsenate\b|\bhouse of rep|\bassembly\b|\bcapitol\b|\bpublic affairs\b|"
                                   r"\baccess\s*(tv|channel|\d)|\bgtv\b|\bcatv\b|\bboard of\b|\bschools tv\b"),
    ("Talk & Variety", r"\bin depth with\b|\bthe ringer\b|\btony robbins\b|\bconan\b|\bbreakfast club\b|\btalk\b|\bdr\.? phil\b|\bnosey\b|\bconfess\b|\bcheaters\b|\bjerry springer\b|\bmaury\b|\bsteve wilkos\b|\btonight\b|\blate night\b|\bvariety\b|\bpodcast|\binterview|\bdaytime\b|"
                       r"\bconversation"),
    ("Drama", r"\bdrama\b|\bbaywatch\b|\bromance\b|\bhearties\b|\bheartfelt\b|\b90210\b|\bdegrassi\b|\bdynasty\b|\bbeyond the gates\b|\bmelrose\b|\bknots landing\b|\bsoaps?\b|\bmelodrama\b|\bmedical drama\b|\bgrey'?s anatomy\b|\bthis is us\b"),
    ("LGBTQ+", r"\bpride\b|\blgbt|\bqueer\b|\bout ?tv\b|\brevry\b"),
    ("Action & Adventure", r"\baction\b|\bhi-?yah!?|\bmission impossible\b|\bel rey\b|\bflicks of fury\b|\badrenalin\w*|\badventure\b|\bmartial arts\b|\bkung fu\b|\bspy\b|\bheroes?\b"),
    ("Entertainment", r"\bmrbeast\b|\bmark rober\b|\bsmosh\b|\btry guys\b|\bmythical\b|\bhollywire\b|\bvice\b|\bbackstage\b|\bsorrygirls\b|\bceleb\w*|\bbuzzfeed\b|\bdhar mann\b|\bentertainment\b|\breelz\b|\bmr\.? beast\b|\btrending\b|\bspotlight\b|\bstaff picks\b|\bfavorites\b|\bicons\b|\bspike\b|\blogo\b|\bet\b|\bvegas\b|\bcelebrit|\bhollywood\b|\bpop culture\b|\btmz\b|\bet live\b|"
                      r"\baccess hollywood\b|\bvariety\b|\bfame\b|\bstar\b"),
    ("TV Series", r"\bseries\b|\bepisodes?\b|\bbinge\b|\bmarathon\b|\bshows?\b|\btv\s*land\b|\bseason\b"),
    ("Family", r"\bfamily\b|\bfamilies\b|\bparenting\b|\bmom\b|\bdad\b"),
]
_COMPILED = [(cat, re.compile(rx)) for cat, rx in RULES]

# Source playlist groups -> category (lowercase keys). Used when the name has no hint.
GROUP_MAP: dict[str, str] = {
    "news": "News", "local news": "Local Stations", "business": "Business & Finance",
    "comedy": "Comedy", "culture": "Arts & Culture", "documentary": "Documentary & History",
    "education": "Education", "entertainment": "Entertainment", "kids": "Kids",
    "lifestyle": "Home & Lifestyle", "movies": "Movies", "music": "Music", "outdoor": "Outdoors",
    "religious": "Religious", "series": "TV Series", "sports": "Sports", "animation": "Anime & Animation",
    "auto": "Auto", "classic": "Classic TV", "cooking": "Food & Cooking", "family": "Family",
    "legislative": "Government & Public Access", "public": "Government & Public Access",
    "science": "Science & Tech", "shop": "Shopping", "travel": "Travel", "weather": "Weather",
    "relax": "Health & Fitness", "general": "", "undefined": "",
}

# Guide genre words -> category. Guides use free text like "Movie", "Kids & Family", "Reality".
GENRE_RULES: list[tuple[str, str]] = [
    ("Kids", r"\bchildren|\bkids?\b|\banimated\b|\bcartoon"),
    ("News", r"\bnews\b|\bcurrent affairs\b|\bpublic affairs\b|\bpolitic"),
    ("Sports", r"\bsports?\b|\bsports event\b|\bfootball\b|\bbasketball\b|\bbaseball\b|\bsoccer\b|\bgolf\b"),
    ("Movies", r"\bmovies?\b|\bfilm\b|\bfeature\b"),
    ("Religious", r"\breligio|\bfaith\b|\bspiritual\b"),
    ("Music", r"\bmusic\b|\bconcert"),
    ("Reality", r"\breality\b"),
    ("Game Shows", r"\bgame show"),
    ("Talk & Variety", r"\btalk\b|\bvariety\b"),
    ("True Crime & Justice", r"\bcrime\b|\blaw\b|\blegal\b|\bcourt\b"),
    ("Documentary & History", r"\bdocumentar|\bhistory\b|\bbiograph"),
    ("Comedy", r"\bcomedy\b|\bsitcom"),
    ("Drama", r"\bdrama\b|\bsoap\b"),
    ("Food & Cooking", r"\bcooking\b|\bfood\b"),
    ("Travel", r"\btravel\b"),
    ("Home & Lifestyle", r"\bhome\b|\bhouse\b|\blifestyle\b|\bfashion\b"),
    ("Nature & Animals", r"\bnature\b|\banimals?\b"),
    ("Science & Tech", r"\bscience\b|\btechnology\b"),
    ("Health & Fitness", r"\bhealth\b|\bfitness\b|\bexercise\b"),
    ("Shopping", r"\bshopping\b|\bconsumer\b"),
    ("Outdoors", r"\boutdoors?\b|\bhunting\b|\bfishing\b"),
    ("Education", r"\beducation|\binstruction"),
    ("Sci-Fi & Fantasy", r"\bscience fiction\b|\bsci-?fi\b|\bfantasy\b"),
    ("Horror", r"\bhorror\b"),
    ("Westerns", r"\bwestern\b"),
    ("Action & Adventure", r"\baction\b|\badventure\b"),
    ("Anime & Animation", r"\banime\b|\banimation\b"),
    ("Entertainment", r"\bentertainment\b"),
    ("TV Series", r"\bseries\b|\bepisodic\b|\bshows?\b"),
]
_GENRE = [(cat, re.compile(rx)) for cat, rx in GENRE_RULES]

# Hosts that only carry public-access / community channels.
HOST_HINTS: dict[str, str] = {
    "livestream.telvue.com": "Government & Public Access",
    "reflect-": "Government & Public Access",
    "granicus.com": "Government & Public Access",
    "swagit.com": "Government & Public Access",
    "boxcast.com": "Government & Public Access",
}

# "ABC 7 Denver", "FOX LOCAL Los Angeles", "NBC 5 Dallas": a network's local station.
AFFILIATE_RE = re.compile(r"^\s*(abc|cbs|nbc|fox|cw|pbs|my ?network|telemundo|univision|unimas)\s*"
                          r"(\d{1,2}\b|local\b|(\(united states\)\s*)?(east|west)?\s*(hd)?\s*$|[a-z ]+\(\w+\)$)", re.I)
# Public, education and government channels named like "CAN TV19", "Cerritos TV3", "BHTV10".
PEG_RE = re.compile(r"(\btv\s?\d{1,3}\b|\b\d{1,3}\s?tv\b|\btelevision\b|\bthe \w+ channel\b|\b\w+ channel\b|[a-z]tv\d{1,3}\b|\bchannel\s?\d{1,3}\b|\bakaku\b|\bcitytv\b|"
                    r"\b(city|county|town|village|borough)\b)", re.I)
# "Pasco TV (Pasco County FL)", "Torrance CitiCABLE (Torrance CA)": community channels.
CITY_STATE_RE = re.compile(r"\([A-Za-z .'-]+,?\s+(A[KLRZ]|C[AOT]|D[CE]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|"
                           r"N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]|W[AIVY])\)|citicable|governmental", re.I)
CALL_SIGN_RE = re.compile(r"(?<![A-Za-z0-9])([KW][A-Z]{2,3})(?:-(?:TV|DT|CD|LD|LP|CA|HD)\d*)?(?![A-Za-z])")
NOT_CALL_SIGNS = {"KIDS", "WWE", "WOW", "WEST", "WILD", "WAR", "WARS", "WEB", "WIN", "WINE", "WIRE",
                  "KING", "KISS", "WAVE", "WAKE", "WALK", "WISE", "WORD", "WORK", "WILL", "WELL", "WIFE",
                  "WEEK", "KEEP", "WHO", "WHY", "KUNG", "KIA", "WAY", "WET", "KEY", "KIT", "WOK", "WIG",
                  "KPOP", "WNBA", "KHL", "WSL", "WRC", "WPT", "WTA", "WBC", "WBA", "WBO", "WSOP", "KTV"}

# Category order in the playlist: A-Z, with Other last.
def sort_key(category: str) -> tuple[int, str]:
    return (2 if category == NOT_WORKING else 1 if category == OTHER else 0, category.lower())


_NAT_RE = re.compile(r"(\d+)")


def name_key(name: str) -> list:
    """Case-insensitive A-Z with numbers in number order (Channel 2 before Channel 10)."""
    return [int(p) if p.isdigit() else p for p in _NAT_RE.split(name.casefold().strip())]


def _first(rules, text: str) -> str:
    for cat, rx in rules:
        if rx.search(text):
            return cat
    return ""


def is_local_station(name: str) -> bool:
    for m in CALL_SIGN_RE.finditer(name):
        if m.group(1) not in NOT_CALL_SIGNS:
            return True
    return False


def legacy_categorize(name: str, source_group: str = "", genres: list[str] | None = None, url: str = "") -> str:
    plain = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", " ", name)  # drop "(720p)", "[Geo-blocked]" for matching only
    if is_local_station(name) or AFFILIATE_RE.search(plain):
        return "Local Stations"
    low = plain.casefold()
    cat = _first(_COMPILED, low)
    if cat:
        return cat
    group = " ".join((source_group or "").casefold().split())
    for part in re.split(r"[;,/]", group):
        mapped = GROUP_MAP.get(part.strip())
        if mapped:
            return mapped
    for g in genres or []:
        cat = _first(_GENRE, g.casefold())
        if cat:
            return cat
    host = (urlsplit(url).hostname or "").lower()
    for hint, cat in HOST_HINTS.items():
        if hint in host:
            return cat
    # Group names that are categories themselves, e.g. iptv-org "Weather".
    if group and group not in GROUP_MAP:
        cat = _first(_COMPILED, group)
        if cat:
            return cat
    if PEG_RE.search(plain) or CITY_STATE_RE.search(name):
        return "Government & Public Access"
    return OTHER


# Keep legacy rules solely for existing exclusion and naming compatibility.
def classify(name, source_group='', genres=None, url='', tvg_id=''):
    import sys
    import taxonomy
    return taxonomy.classify(name, source_group, genres, url, sys.modules[__name__], tvg_id)


def categorize(name, source_group='', genres=None, url='', tvg_id=''):
    return classify(name, source_group, genres, url, tvg_id)['category']
