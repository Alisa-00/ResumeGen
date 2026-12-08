"""
ats_online/standins.py
Stand-in words for the anonymizer (data only, Qt-free): real first names,
last names, cities, countries and country codes, and made-up sample company
words. A personal word is replaced by a stand-in of the SAME LENGTH from its
list (anonymize.py ``AnonymizeContext.token(..., pool)``), so "Lisbon, Portugal"
reads as e.g. "Berlin, Malaysia" and "Example Corp" as "Globex Corp".

POOLS: pool name -> length -> stand-ins (lower case, sorted). Words of
another length are made by joining two (``compose``); with nothing left the
word falls back to letter-by-letter replacement.

PHRASES: multi-word stand-ins for multi-word places ("New York" -> "San
Jose", "United Kingdom" -> "Burkina Faso"), by pool and word lengths.

COUNTRIES / MULTI_COUNTRIES: country words and names, to tell a country from
a city.
PLACE_KEEP: location words that say nothing about the person ("Remote").
PLACE_GENERIC: generic location words ("Greater", "Area"), kept when the
place has another word.
ORG_KEEP: generic words of employer and school names, kept so a parser still
sees "University of ..." or "... Labs" (only when the name has another word).
NAME_PARTICLES: "de", "la", "van", "bin"... inside a person's name, kept
("Ana de la Fuente" -> "Rosa de la Moreau"); everything after one is a
last name.
"""

from __future__ import annotations

_FIRST = """
jo bo li yu ty
ana ben eva ian kai leo mia noa raj sam una yan zoe ali eli ivy
anna carl dana emil hana ivan jana liam luca mara nina omar rosa sara theo yuki
zara aiko ines lars nils owen
aaron bruno clara diego elena farah hanna irene jonas karin laila marco nadia
oscar pablo rania sofia tomas yusuf akira chloe felix grace
adrian amelia carmen daniel fatima gloria hassan ingrid javier leonie marcus
nikola olivia pietro rafael simone tobias valery yasmin andrei
antonio beatriz claudia dominik esteban frances gabriel ibrahim jessica katrina
leonard matilda natalia patrick rebecca stefano theresa vanessa wilhelm yolanda
adrienne benedikt caroline fernando florence giovanni isabella johannes
kimberly mariella nathalie patricia victoria veronika theodora augustin
alexandra anastasia christina elisabeth francesca gabriella josephine
sebastian valentina friedrich guillermo
maximilian alessandro antoinette bernadette clementine evangeline kristopher
wilhelmina gwendoline
"""

_LAST = """
li wu ng ho xu
kim lee roy cho lin ito paz ono gul
bach cruz diaz fong gray haas khan lund mora nash park sato vogt yang ruiz
adler bauer costa evans ferro garza jones klein lopez mehta nagel ortiz perez
rossi silva vance weber zhang reyes varga novak
becker castro dubois fisher garcia hansen ibarra jensen larsen moreau okafor
petrov santos tanaka walker yilmaz haddad
andrade bianchi coleman delgado eriksen fischer herrera ivanova jimenez mendoza
nielsen olivier pereira ramirez schmidt tavares vasquez okonkwo
albrecht bergmann calderon dimitrov esposito ferreira gonzalez hartmann
jakobsen kowalski lindgren martinez nakamura oliveira petersen quintero
romanova svensson watanabe
andersson bergstrom fernandez gutierrez hernandez johansson lindqvist
rodriguez takahashi zimmerman abernathy
fitzgerald kowalewski richardson valenzuela montgomery vanderberg hutchinson
kristiansen fairweather livingstone
christiansen featherstone hollingworth vandermeulen
"""

_CITIES = """
ulm gao ufa ely hue
lima oslo rome bern doha baku pisa riga graz lyon faro cork bonn kobe agra suva
apia
paris dubai cairo quito turin milan basel dakar delhi hanoi kyoto lagos minsk
osaka perth seoul tunis vaduz malmo accra
berlin madrid vienna prague warsaw athens dublin bogota ottawa sydney zurich
munich geneva toledo bilbao malaga gdansk krakow manila denver austin boston
dallas lisbon
hamburg nairobi beijing bangkok caracas chicago seattle toronto houston
lucerne glasgow antwerp seville palermo bristol leipzig cologne jakarta
karachi mombasa tallinn vilnius
helsinki florence montreal brussels budapest hannover istanbul valencia
dortmund shanghai brisbane adelaide auckland portland salzburg edmonton
asuncion santiago bordeaux grenoble
barcelona amsterdam stockholm edinburgh frankfurt marseille melbourne
rotterdam vancouver bucharest ljubljana nuremberg hyderabad
copenhagen strasbourg wellington pittsburgh bratislava manchester birmingham
casablanca sacramento valparaiso
montpellier southampton saarbrucken guadalajara ouagadougou
thessaloniki johannesburg philadelphia antananarivo
wolverhampton
"""

_COUNTRIES = """
peru chad cuba fiji iran iraq laos mali oman togo
chile china egypt ghana haiti india italy japan kenya malta nepal niger spain
sudan syria tonga yemen qatar benin gabon
brazil canada france greece israel jordan kuwait mexico norway panama poland
russia serbia sweden turkey uganda bhutan cyprus latvia monaco rwanda zambia
belize guyana malawi
austria belgium bolivia croatia denmark ecuador estonia finland georgia
germany hungary iceland ireland jamaica lebanon morocco namibia nigeria
romania senegal somalia tunisia ukraine uruguay vietnam albania algeria
armenia
portugal malaysia paraguay pakistan botswana cameroon bulgaria colombia
ethiopia honduras thailand zimbabwe mongolia slovakia slovenia djibouti
kiribati barbados cambodia dominica eswatini maldives suriname tanzania
argentina australia indonesia lithuania venezuela singapore guatemala
nicaragua mauritius
kazakhstan mauritania mozambique uzbekistan kyrgyzstan azerbaijan bangladesh
luxembourg montenegro seychelles tajikistan madagascar
switzerland netherlands afghanistan philippines
turkmenistan
liechtenstein
"""

_CODES = """
br de fr es nl se ch pl cz gr hu ro bg hr sk si lt lv ee fi dk ie jp kr cn au
nz mx ar cl co pe za eg ke ng tr il ae sg th vn ph my ca ua rs pt uk us gb
usa gbr deu fra esp ita bra mex jpn aus nzl che aut bel nld swe nor dnk fin
pol prt irl arg chl col zaf ind chn kor uae
"""

# Made-up sample company words in the spirit of "NoNameCorp".
_ORGS = """
nul zed yon qua vel oxa
acme nona zeno vexa ixor quil brix doma
nomia zenta vexor plexo torva kalba
globex nonamo fictro zentra exemco plexar vandel
initech contoso nonamex fictiva zentrix placero dummyco litware
fabrikam tailspin nonameco fictiona sampleco exemplex
northwind woodgrove blankcorp fictivity proseware
nonamecorp sampleware dummyworks mockupcorp
nonameworks placeholdco fakeholding
fourthcoffee nonameglobal
"""

# Local names of countries: an original "Brasil" must not get "Brazil".
ALIASES = {
    "brasil": "brazil", "deutschland": "germany", "españa": "spain", "espana": "spain",
    "italia": "italy", "nederland": "netherlands", "holland": "netherlands",
    "schweiz": "switzerland", "suisse": "switzerland", "svizzera": "switzerland",
    "österreich": "austria", "osterreich": "austria", "polska": "poland",
    "sverige": "sweden", "norge": "norway", "danmark": "denmark", "suomi": "finland",
    "éire": "ireland", "eire": "ireland", "hellas": "greece", "türkiye": "turkey",
    "turkiye": "turkey", "nippon": "japan", "méxico": "mexico", "perú": "peru",
}

# Folded words that look like a country (a stand-in of the country list is
# chosen for them). Multi-word country names are handled word by word.
COUNTRIES = frozenset(_COUNTRIES.split()) | frozenset("""
usa states kingdom england scotland wales america emirates korea zealand
arabia republic lanka rica africa
holland méxico perú
""".split()) | frozenset(ALIASES)

PLACE_KEEP = frozenset({"remote", "hybrid", "onsite", "worldwide", "anywhere"})
PLACE_GENERIC = frozenset({"greater", "area", "region", "metro", "metropolitan", "city"})


NAME_PARTICLES = frozenset("""
de da do das dos del della der den di du la le les van von ten ter y e bin ibn al el
""".split())

_CITY_PHRASES = """
san jose|tel aviv|den haag|hong kong|cape town|abu dhabi|las vegas|san diego|sao paulo
la paz|el paso|le havre|santa cruz|fort worth|palo alto|port louis|addis ababa
los angeles|new orleans|las palmas|san sebastian|buenos aires|mexico city|panama city
quebec city|kuala lumpur|santa monica|porto alegre|santo domingo|belo horizonte
rio de janeiro|dar es salaam|ho chi minh|salt lake city
"""

_COUNTRY_PHRASES = """
united states|united kingdom|new zealand|south africa|saudi arabia|south korea
north macedonia|el salvador|burkina faso|sierra leone|czech republic|costa rica
sri lanka|san marino|cape verde|east timor|puerto rico|ivory coast|south sudan
united arab emirates|dominican republic|papua new guinea|trinidad and tobago
"""


def _phrases(text: str) -> dict[tuple[int, ...], tuple[tuple[str, ...], ...]]:
    out: dict[tuple[int, ...], list[tuple[str, ...]]] = {}
    for line in text.strip().splitlines():
        for phrase in line.split("|"):
            words = tuple(phrase.split())
            out.setdefault(tuple(map(len, words)), []).append(words)
    return {k: tuple(sorted(v)) for k, v in out.items()}


PHRASES: dict[str, dict[tuple[int, ...], tuple[tuple[str, ...], ...]]] = {
    "city": _phrases(_CITY_PHRASES),
    "country": _phrases(_COUNTRY_PHRASES),
}
MULTI_COUNTRIES = frozenset(" ".join(w) for ws in PHRASES["country"].values() for w in ws)

ORG_KEEP = frozenset("""
university college institute school academy polytechnic technical technology
technologies science sciences state national international global of the and
for at de du la le des der die das und y e corp corporation inc incorporated
llc ltd limited gmbh ag sa plc co company group holding holdings labs lab
systems solutions software consulting partners services studio studios media
bank capital ventures foundation agency center centre hospital research
digital analytics networks industries enterprises associates
instituto universidad universidade università universita universität universitat
université universite escuela escola école ecole hochschule technische politecnico
politécnico polytechnique superior nacional federal colegio faculdade facultad
del da do dos das di della von van grupo banco
se nv bv spa sarl srl kg oy ab as pty sl lda sas bhd
""".split())


def _by_length(words: str) -> dict[int, tuple[str, ...]]:
    out: dict[int, list[str]] = {}
    for word in dict.fromkeys(words.split()):
        out.setdefault(len(word), []).append(word)
    return {n: tuple(sorted(ws)) for n, ws in out.items()}


POOLS: dict[str, dict[int, tuple[str, ...]]] = {
    "first": _by_length(_FIRST),
    "last": _by_length(_LAST),
    "city": _by_length(_CITIES),
    "country": _by_length(_COUNTRIES),
    "code": _by_length(_CODES),
    "org": _by_length(_ORGS),
}
