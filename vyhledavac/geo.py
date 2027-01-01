"""Zeměpis pro mezinárodní travel hacky.

* ``country_of`` – v jaké zemi leží stanice (podle klíčových slov u
  zahraničí, jinak databáze zastávek ČR);
* ``BORDERS`` – hraniční přechody mezi dvěma zahraničními státy: poslední
  stanice v tranzitní zemi a první v cílové (Marchegg / Devínska Nová Ves);
* ``AT_CORRIDOR`` – trať Salzburg – Linz – Wien, kde se vyplatí jízdenka ČD až
  do Horního Dvořiště nebo Břeclavi;
* ``AT_STATES`` / ``state_of`` – rakouské spolkové země stanic (kde platí
  zemské jízdenky), ``holidays`` – státní svátky (jízdenky platí jako o víkendu);
* ``land_of`` – německá spolková země stanice (podle souřadnic);
* ``PASSES`` – regionální síťové jízdenky (Einfach-Raus-Ticket, Bayern-Ticket,
  rakouské zemské Freizeit-Tickety), vstupní stanice z Česka, oblast,
  platnost a kategorie vlaků, ve kterých platí.

Ceny síťových jízdenek. Ověřeno 25. 12. 2026 na webech dopravců:
Einfach-Raus-Ticket 39/43/47/51 € pro 2–5 osob (oebb.at), Bayern-Ticket 35 €
+ 12 € za každou další osobu, Bayern-Ticket Nacht 33 € + 9 €,
Quer-durchs-Land-Ticket 53 € + 14 € (bahn.de), Celodenní jízdenka ČD 799 Kč,
Skupinová víkendová jízdenka ČD 999 Kč (cd.cz), Bilet turystyczny 59 zł / Mini
48 zł, Dolnośląski Bilet Weekendowy 59 zł (polregio.pl), Magyarország24
4 999 Ft (mavcsoport.hu). Ze října 2026 (ověřte u svazů): VOR
Freizeitticket 19,90 € (s Vídní 29,60 €), Freizeit-Ticket OÖ 26,50 €
a Salzburg 25 € (2 dospělí + 4 děti), Steiermark 15 €, Kärnten 14,90 €
(dítě 7,90 €), Tagesticket Tirol 2Plus 42,60 €, VMOBIL MAXIMO 18,40 €.
Německé zemské a přeshraniční jízdenky jsou v ``passes_de``.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from .normalize import normalize

# Klíčová slova (normalizovaná) -> země. Pořadí nevadí, hledá se celé slovo.
_COUNTRY_WORDS: dict[str, tuple[str, ...]] = {
    "AT": ("wien", "vieden", "viden", "linz", "linec", "salzburg", "salcburk", "graz",
           "innsbruck", "st polten", "sankt polten", "amstetten", "wels", "attnang",
           "vocklabruck", "voecklabruck", "marchegg", "kittsee", "gmund", "gmuend", "summerau",
           "freistadt", "hohenau", "bernhardsthal", "retz", "hollabrunn", "stockerau",
           "nickelsdorf", "spielfeld", "villach", "klagenfurt", "bruck an der mur", "leoben",
           "wiener neustadt", "melk", "tullnerfeld", "ybbs", "gansendorf", "ganserndorf",
           "laa an der thaya", "mistelbach", "selzthal", "kufstein", "bregenz", "feldkirch"),
    "SK": ("bratislava", "devinska nova ves", "petrzalka", "kuty", "trnava", "zilina", "kosice",
           "nove zamky", "sturovo", "komarno", "trencin", "poprad", "malacky", "leopoldov",
           "galanta", "banska bystrica", "zvolen", "cadca"),
    "HU": ("budapest", "budapest keleti", "budapest nyugati", "budapest deli", "budapest kelenfold",
           "budapesta", "gyor", "hegyeshalom", "szob", "komarom",
           "miskolc", "debrecen", "szeged", "sopron", "tatabanya", "pecs", "kecskemet",
           "szekesfehervar", "nyiregyhaza", "szolnok", "eger", "vac", "esztergom", "siofok",
           "keszthely", "szombathely", "zalaegerszeg", "veszprem", "mosonmagyarovar", "nagykanizsa",
           "kaposvar", "bekescsaba", "hatvan", "cegled", "szentendre", "godollo", "balatonfured",
           "hajduszoboszlo", "sarospatak", "zahony", "lokoshaza", "kelebia", "rajka",
           "budapest liszt ferenc", "madarsko", "magyarorszag"),
    "DE": ("munchen", "muenchen", "mnichov", "berlin", "berlin hbf", "dresden", "drazdany",
           "nurnberg", "nuernberg", "norimberk", "regensburg", "rezno", "passau", "pasov",
           "plattling", "landshut", "furth im wald", "cham", "schwandorf", "bayerisch eisenstein",
           "schirnding", "marktredwitz", "hof", "weiden", "bad schandau", "leipzig", "lipsko",
           "hamburg", "frankfurt", "stuttgart", "augsburg", "ingolstadt", "freilassing",
           "rosenheim", "bamberg", "bayreuth", "wurzburg", "zittau", "gorlitz", "goerlitz",
           "koln", "koeln", "cologne", "kolin nad rynem", "aachen", "cachy", "dusseldorf", "duisburg",
           "essen", "dortmund"),
    "PL": ("krakow", "krakov", "warszawa", "varsava", "katowice", "katovice", "wroclaw",
           "vratislav", "gdansk", "poznan", "zebrzydowice", "chalupki", "miedzylesie",
           "szczecin", "lodz", "opole", "rybnik", "bielsko biala", "gliwice"),
    "SI": ("ljubljana", "maribor", "sentilj", "celje", "koper", "nova gorica", "kranj",
           "novo mesto", "postojna", "sezana", "divaca", "zidani most", "pragersko", "dobova",
           "lesce bled", "murska sobota", "ptuj", "slovinsko", "slovenija"),
    "HR": ("zagreb", "zahreb", "rijeka", "split", "osijek", "zadar", "pula", "varazdin",
           "koprivnica", "karlovac", "sibenik", "slavonski brod", "vinkovci", "ogulin", "knin",
           "cakovec", "savski marof", "chorvatsko", "hrvatska"),
    "IT": ("venezia", "benatky", "roma", "rim", "milano", "milan", "trieste", "terst",
           "udine", "tarvisio", "verona", "bologna", "firenze", "florencie", "napoli", "neapol",
           "torino", "turin", "genova", "janov", "pisa", "bolzano", "bozen", "trento", "padova",
           "mestre", "bari", "palermo", "rimini", "brennero", "italie", "italia"),
    "CH": ("zurich", "curych", "basel", "bern", "geneve", "zeneva", "geneva", "lausanne", "luzern",
           "lucern", "lugano", "st gallen", "winterthur", "interlaken", "chur", "brig", "visp", "olten",
           "thun", "zermatt", "biel", "sion", "montreux", "schaffhausen", "svycarsko", "schweiz", "suisse"),
    "NL": ("amsterdam", "utrecht", "rotterdam", "den haag", "schiphol", "eindhoven", "arnhem",
           "venlo", "groningen", "maastricht", "leiden", "haarlem", "zwolle", "enschede", "hengelo",
           "breda", "nijmegen", "amersfoort", "oldenzaal", "nizozemsko", "holandsko"),
    "DK": ("kobenhavn", "kodan", "copenhagen", "padborg", "aarhus", "arhus", "odense", "aalborg",
           "esbjerg", "fredericia", "kolding", "vejle", "horsens", "randers", "roskilde", "naestved",
           "helsingor", "kastrup", "nyborg", "slagelse", "herning", "silkeborg", "viborg", "holstebro",
           "frederikshavn", "hjorring", "sonderborg", "tonder", "rodby", "nykobing falster",
           "dansko", "danmark"),
    "BG": ("sofia", "sofie", "plovdiv", "varna", "burgas", "ruse", "stara zagora", "pleven",
           "veliko tarnovo", "gorna oryahovitsa", "gorna orjahovica", "blagoevgrad", "kardzhali", "haskovo",
           "dimitrovgrad", "sliven", "yambol", "shumen", "dobrich", "vidin", "montana", "kulata",
           "svilengrad", "bulharsko", "bulgaria"),
    "PT": ("lisboa", "lisabon", "lisbon", "porto", "coimbra", "faro", "braga", "aveiro", "evora", "guimaraes",
           "entroncamento", "santarem", "leiria", "viana do castelo", "tunes", "lagos", "setubal", "cascais",
           "sintra", "portugalsko", "portugal"),
    "RS": ("beograd", "belehrad", "belgrade", "novi sad", "nis", "subotica", "kragujevac", "kraljevo",
           "uzice", "valjevo", "pancevo", "zrenjanin", "sombor", "vranje", "lapovo", "jagodina",
           "srbsko", "srbija"),
    "NO": ("oslo", "bergen", "trondheim", "stavanger", "drammen", "kristiansand", "fredrikstad",
           "lillehammer", "hamar", "bodo", "narvik", "gardermoen", "myrdal", "flam", "andalsnes",
           "halden", "sarpsborg", "skien", "larvik", "tonsberg", "lillestrom", "kongsberg",
           "voss", "egersund", "dombas", "roros", "mo i rana", "steinkjer", "norsko", "norge"),
    "SE": ("stockholm", "stokholm", "goteborg", "gothenburg", "malmo", "uppsala", "vasteras",
           "orebro", "linkoping", "helsingborg", "norrkoping", "jonkoping", "lund", "umea", "gavle",
           "boras", "sundsvall", "karlstad", "vaxjo", "halmstad", "lulea", "kiruna", "ostersund",
           "kalmar", "karlskrona", "eskilstuna", "sodertalje", "arlanda", "hassleholm", "alvesta",
           "nassjo", "hallsberg", "katrineholm", "falun", "borlange", "mora", "abisko",
           "svedsko", "sverige"),
    "BE": ("bruxelles", "brusel", "brussel", "antwerpen", "liege", "brussels", "gent", "brugge"),
    "GB": ("london", "londyn", "londres", "st pancras", "ashford", "ebbsfleet", "manchester",
           "edinburgh", "glasgow", "birmingham", "liverpool", "leeds", "bristol", "cardiff",
           "oxford", "cambridge", "brighton", "newcastle", "aberdeen", "sheffield", "nottingham",
           "inverness", "york", "belfast", "bath spa", "exeter", "plymouth", "swansea"),
    "IE": ("dublin", "cork", "galway", "limerick", "waterford", "killarney", "sligo", "athlone",
           "kilkenny", "wexford", "drogheda", "dundalk", "irsko", "ireland"),
    "FR": ("paris", "pariz", "strasbourg", "strasburk", "lyon", "marseille", "nice", "bordeaux",
           "lille", "montpellier", "toulouse", "nantes", "rennes", "nimes", "avignon", "perpignan",
           "narbonne", "marne la vallee", "aix en provence", "grenoble", "dijon", "le mans",
           "tours", "angers", "toulon", "mulhouse", "colmar", "francie"),
    "ES": ("madrid", "barcelona", "sevilla", "seville", "valencia", "valencie", "zaragoza",
           "saragossa", "malaga", "alicante", "murcia", "bilbao", "cordoba", "granada",
           "valladolid", "tarragona", "girona", "figueres", "albacete", "cuenca", "segovia", "elche",
           "santander", "san sebastian", "donostia", "salamanca", "oviedo", "gijon", "vigo",
           "a coruna", "santiago de compostela", "pamplona", "burgos", "cadiz", "huelva", "toledo",
           "badajoz", "lleida", "castellon", "ourense", "spanelsko", "espana"),
    "RO": ("bucuresti", "bukurest", "bukuresti", "bucharest", "bucuresti nord", "cluj", "cluj napoca",
           "brasov", "timisoara", "timisoara nord", "iasi", "constanta", "sibiu", "arad", "oradea",
           "curtici", "craiova", "ploiesti", "sinaia", "predeal", "suceava", "galati", "braila",
           "bacau", "deva", "alba iulia", "targu mures", "baia mare", "satu mare", "pitesti",
           "mangalia", "episcopia bihor", "rumunsko", "romania"),
    "GR": ("athens", "athina", "ateny", "thessaloniki", "solun", "larissa", "larisa", "patras",
           "patra", "piraeus", "pireus", "volos", "kalamata", "corinth", "korinthos", "chalkida",
           "recko", "greece", "ellada"),
    "FI": ("helsinki", "helsinky", "tampere", "turku", "oulu", "espoo", "vantaa", "rovaniemi",
           "jyvaskyla", "kuopio", "lahti", "vaasa", "joensuu", "lappeenranta", "pori", "kouvola",
           "finsko", "suomi", "finland"),
    "LU": ("luxembourg", "lucemburk", "luxemburg", "esch sur alzette", "ettelbruck", "differdange",
           "wasserbillig", "bettembourg", "dudelange", "lucembursko"),
    "LI": ("vaduz", "schaan", "balzers", "triesen", "nendeln", "eschen", "lichtenstejnsko",
           "liechtenstein"),
    "EE": ("tallinn", "tartu", "narva", "parnu", "rakvere", "viljandi", "valga", "johvi",
           "estonsko", "estonia", "eesti"),
    "LT": ("vilnius", "kaunas", "klaipeda", "siauliai", "panevezys", "trakai", "marijampole",
           "litva", "lithuania", "lietuva"),
    "BA": ("sarajevo", "mostar", "banja luka", "tuzla", "zenica", "doboj", "bihac", "capljina",
           "bosna", "bosnia"),
    "UA": ("kyiv", "kyjev", "kiev", "lviv", "lvov", "odesa", "odesa holovna", "odessa", "kharkiv",
           "charkov", "dnipro", "chop", "mukachevo", "mukacevo", "uzhhorod", "uzhorod", "vinnytsia",
           "ivano frankivsk", "ukrajina", "ukraine"),
    "MD": ("chisinau", "kisinev", "balti", "ungheni", "moldavsko", "moldova"),
    "ME": ("podgorica", "niksic", "bijelo polje", "kotor", "budva", "sutomore", "cerna hora",
           "montenegro"),
    "MK": ("skopje", "bitola", "veles", "gevgelija", "tetovo", "ohrid", "kumanovo", "prilep",
           "severni makedonie", "makedonie"),
    "TR": ("istanbul", "ankara", "izmir", "konya", "eskisehir", "halkali", "sirkeci", "bursa",
           "antalya", "adana", "turecko", "turkiye", "turkey"),
    "IS": ("reykjavik", "keflavik", "akureyri", "island", "iceland"),
}


#: Značky zemí, které dopravci píší jinak než ISO (ÖBB „Jesenice(SL)“).
_MARKS = {"SL": "SI", "UK": "GB", "CS": "CZ", "SLO": "SI", "AUT": "AT", "DEU": "DE", "GER": "DE", "CZE": "CZ",
          "SVK": "SK", "HUN": "HU", "POL": "PL", "ITA": "IT", "HRV": "HR", "CRO": "HR", "SUI": "CH", "CHE": "CH",
          "SZ": "SI", "HZ": "HR"}       # SZ/HZ = značka drah (Loka(SZ))


_MARKED_RE = re.compile(r"\(([A-Z]{2,3})\)\s*$")
_TRAIN_PREFIX_RE = re.compile(r"^\s*(?:Zug|DPN)\s+(?=[A-Z]{1,3}\s?\d)")
#: „Weißenburg(Bay)“, „Schwandorf (Oberpf)“ – přídomky německých stanic.
_GERMAN_SUFFIX_RE = re.compile(r"\((?:Bay|Oberpf|Oberfr|Mittelfr|Schwab|Württ|Baden|Sachs|Thür|Westf|Rheinl|Hess|"
                               r"Han|Holst|Meckl|Oder|Main|Neckar|Saale|Elbe|Elster|Vogtl|Erzgeb|Pfalz|Saar|Oldb|"
                               r"Altm|Dosse|Opf|Ofr|Obb|Allgäu|Schwarzw|Lahn|Ruhr)\)\s*$")
_TRAIN_CAT_RE = re.compile(r"[A-Za-zäöüÄÖÜ]+")

#: Index slov pro ``country_of``: první slovo fráze -> [(slova fráze, pořadí země, kód)].
_COUNTRY_BY_FIRST: dict[str, list[tuple[tuple[str, ...], int, str]]] = {}
for _rank, (_code, _words) in enumerate(_COUNTRY_WORDS.items()):
    for _w in _words:
        _parts = tuple(_w.split())
        if _parts:
            _COUNTRY_BY_FIRST.setdefault(_parts[0], []).append((_parts, _rank, _code))


def marked_country(name: str) -> str | None:
    """Země výslovně uvedená u jména stanice („Rybnik(PL)“, „Jesenice(SL)“)."""
    if _GERMAN_SUFFIX_RE.search(name or ""):
        return "DE"
    m = _MARKED_RE.search(name or "")
    if not m:
        return None
    code = _MARKS.get(m.group(1), m.group(1))
    return code if len(code) == 2 else None


@lru_cache(maxsize=4096)
def country_of(name: str) -> str | None:
    """Kód země stanice ("CZ", "AT", "SK" …); ``None`` = nevíme."""
    marked = marked_country(name)
    if marked:
        return marked
    words = tuple(normalize(name).split())
    best_rank: int | None = None
    best_code: str | None = None
    n_words = len(words)
    for i, w in enumerate(words):
        candidates = _COUNTRY_BY_FIRST.get(w)
        if not candidates:
            continue
        for phrase, rank, code in candidates:
            if best_rank is not None and rank >= best_rank:
                continue
            plen = len(phrase)
            if plen == 1 or (i + plen <= n_words and words[i:i + plen] == phrase):
                best_rank = rank
                best_code = code
    if best_code is not None:
        return best_code
    if state_of(name):
        return "AT"
    from . import stations

    place = stations.place(name)
    if place is None:
        return None
    if place.country:
        return place.code or None
    return "CZ"


#: Země mimo středoevropský čas. Jízdní řády (IDOS, MÁV, HAFAS) píší čas
#: místní – odjezd z Bukurešti v 16:00 je v Praze 15:00.
_ZONES = {"RO": "Europe/Bucharest", "BG": "Europe/Sofia", "GR": "Europe/Athens", "FI": "Europe/Helsinki",
          "EE": "Europe/Tallinn", "LV": "Europe/Riga", "LT": "Europe/Vilnius", "UA": "Europe/Kyiv",
          "MD": "Europe/Chisinau", "TR": "Europe/Istanbul", "BY": "Europe/Minsk", "RU": "Europe/Moscow",
          "GB": "Europe/London", "IE": "Europe/Dublin", "PT": "Europe/Lisbon"}


@lru_cache(maxsize=4096)
def zone_of(name: str) -> dt.tzinfo:
    """Časové pásmo stanice (výchozí středoevropské)."""
    from .models import DEFAULT_TZ

    zone = _ZONES.get(country_of(name) or "")
    if zone is None:
        return DEFAULT_TZ
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(zone)
    except Exception:  # noqa: BLE001 - Windows bez tzdata: radši středoevropský než pád
        return DEFAULT_TZ


def local_time(moment: dt.datetime, name: str) -> dt.datetime:
    """Čas z jízdního řádu (místní ve stanici ``name``), zapsaný jako středoevropský,
    přepočtený na správné pásmo: 16:00 v Bukurešti → 15:00 SELČ."""
    zone = zone_of(name)
    return moment.replace(tzinfo=zone) if zone is not moment.tzinfo else moment


def country_near(name: str, neighbours: set[str]) -> str | None:
    """Země stanice s ohledem na sousední stanice trasy: „Jesenice“ mezi
    Villachem a Lublaní je slovinská, ne česká obec stejného jména."""
    found = country_of(name)
    neighbours = {c for c in neighbours if c}
    if neighbours and found not in neighbours:
        from . import stations

        candidates = stations.countries_for(name) & neighbours
        if candidates:
            return sorted(candidates)[0]
    return found


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Vzdušná vzdálenost dvou bodů (šířka, délka) v km."""
    import math

    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


#: Střed Česka – česká místa v databázi souřadnice nemají (pro odhad délky cesty stačí).
CZ_CENTER = (49.8, 15.5)


def trip_km(origin: str, destination: str) -> float | None:
    """Vzdušná vzdálenost začátku a konce cesty (česká místa ≈ střed Česka)."""
    from . import stations

    points = []
    for name in (origin, destination):
        place = stations.place(name)
        if place is not None and place.lat is not None and place.lon is not None:
            points.append((place.lat, place.lon))
        elif country_of(name) == "CZ":
            points.append(CZ_CENTER)
        else:
            return None
    return km(points[0], points[1])


def leaves_czechia(*names: str) -> bool:
    """Leží některé z míst prokazatelně mimo Česko? (Neznámé místo se nepočítá.)"""
    return any(country_of(n) not in (None, "CZ") for n in names)


# ---- hraniční přechody: (tranzitní země, cílová země) -> [(poslední v tranzitu, první v cíli)]
BORDERS: dict[tuple[str, str], list[tuple[str, str]]] = {
    ("AT", "SK"): [("Marchegg", "Devínska Nová Ves"), ("Kittsee", "Bratislava-Petržalka")],
    ("AT", "HU"): [("Nickelsdorf", "Hegyeshalom")],
    ("AT", "SI"): [("Spielfeld-Straß", "Šentilj")],
    ("AT", "IT"): [("Brennero/Brenner", "Brennero/Brenner")],
    ("SK", "HU"): [("Štúrovo", "Szob"), ("Komárno", "Komárom")],
    ("DE", "NL"): [("Bad Bentheim", "Oldenzaal")],
    ("DE", "DK"): [("Flensburg", "Padborg")],
    ("DE", "CH"): [("Basel Bad Bf", "Basel SBB")],
    ("DE", "BE"): [("Aachen Hbf", "Welkenraedt")],
    ("DE", "FR"): [("Kehl", "Strasbourg")],
}

# ---- trať Salzburg – Linz – Wien (od západu); jízdenka ČD do Česka ----------------
AT_CORRIDOR = ["salzburg", "vocklabruck", "attnang", "wels", "linz", "amstetten", "st polten",
               "wien"]
LINZ, WIEN = AT_CORRIDOR.index("linz"), AT_CORRIDOR.index("wien")
#: Stanice v Česku, kam vede jízdenka ČD: přes Linz do Horního Dvořiště,
#: přes Vídeň do Břeclavi.
VIA_LINZ, VIA_WIEN = "Horní Dvořiště", "Břeclav"


def corridor_index(name: str) -> int | None:
    n = " " + normalize(name).replace("sankt", "st") + " "
    aliases = {"linec": "linz", "vieden": "wien", "viden": "wien", "salcburk": "salzburg",
               "voecklabruck": "vocklabruck"}
    for alias, real in aliases.items():
        n = n.replace(f" {alias} ", f" {real} ")
    for i, word in enumerate(AT_CORRIDOR):
        if f" {word} " in n:
            return i
    return None


def corridor_targets(origin: str, destination: str) -> list[str]:
    """Stanice v Česku, do kterých jízdenka z ``origin`` vede přes ``destination``."""
    a, b = corridor_index(origin), corridor_index(destination)
    if a is None or b is None or a == b:
        return []
    out = []
    # do Horního Dvořiště přes Linz: cíl leží mezi výchozí stanicí a Lincem (včetně)
    if (a < LINZ and a < b <= LINZ) or (a > LINZ and LINZ <= b < a):
        out.append(VIA_LINZ)
    # do Břeclavi přes Vídeň: jen směrem na východ, cíl nejdál ve Vídni
    if a < b <= WIEN:
        out.append(VIA_WIEN)
    return out


# ---- rakouské spolkové země (kde platí zemské jízdenky) ----------------------------
#: Klíčová slova (normalizovaná) stanic po spolkových zemích: W Vídeň, N Dolní
#: Rakousko, B Burgenland, O Horní Rakousko, S Salcbursko, ST Štýrsko,
#: K Korutany, T Tyrolsko, V Vorarlbersko. Rozhoduje nejdelší shoda
#: („flughafen wien“ je v Dolním Rakousku, „gmund in karnten“ v Korutanech).
AT_STATES: dict[str, tuple[str, ...]] = {
    "W": ("wien", "vienna", "viden", "vieden", "wien hbf", "wien meidling", "wien floridsdorf",
          "wien praterstern", "wien mitte", "wien westbahnhof", "wien hutteldorf", "wien handelskai",
          "wien simmering", "wien liesing", "wien heiligenstadt", "wien stadlau", "wien aspern nord"),
    "N": ("flughafen wien", "st polten", "sankt polten", "amstetten", "melk", "ybbs", "ybbs an der donau",
          "pochlarn", "tullnerfeld", "tulln", "krems", "krems an der donau", "gmund", "gmund no",
          "schwarzenau", "zwettl", "retz", "hollabrunn", "stockerau", "korneuburg", "mistelbach",
          "laa an der thaya", "hohenau", "hohenau an der march", "bernhardsthal", "gansendorf",
          "ganserndorf", "marchegg", "wiener neustadt", "modling", "neunkirchen", "neunkirchen no",
          "gloggnitz", "semmering", "payerbach reichenau", "bruck an der leitha", "bruck leitha",
          "schwechat", "st valentin", "scheibbs", "wolkersdorf", "poysdorf", "wieselburg",
          "waidhofen an der ybbs", "waidhofen ybbs", "leobersdorf", "deutsch wagram", "herzogenburg",
          "traismauer", "neulengbach", "lilienfeld", "traisen", "hainfeld", "absdorf hippersdorf",
          "sigmundsherberg", "ebenfurth", "bad voslau", "baden bei wien", "wiener neudorf",
          "purkersdorf", "pressbaum", "klosterneuburg", "laxenburg", "himberg", "gramatneusiedl",
          "felixdorf", "ternitz", "puchberg am schneeberg", "kirchberg an der pielach",
          "mariazell"),        # Mariazellerbahn (NÖVOG) končí ve Štýrsku, nádraží patří k NÖ síti
    "B": ("eisenstadt", "neusiedl am see", "parndorf", "kittsee", "nickelsdorf", "pamhagen",
          "deutschkreutz", "mattersburg", "oberwart", "gussing", "frauenkirchen", "jennersdorf",
          "pinkafeld", "wulkaprodersdorf", "gols", "zurndorf", "bruckneudorf", "neusiedl",
          "wallern im burgenland", "st andra am zicksee", "purbach", "schutzen am gebirge",
          "siegendorf", "mullendorf"),
    "O": ("linz", "linec", "linz donau", "linz hbf", "linz donau hbf", "linz urfahr", "wels", "attnang",
          "attnang puchheim", "vocklabruck", "voecklabruck", "steyr", "enns", "freistadt", "summerau",
          "gaisbach wartberg", "kefermarkt", "pregarten", "gmunden", "bad ischl", "ebensee", "hallstatt",
          "obertraun", "bad goisern", "traunkirchen", "braunau", "braunau am inn", "ried im innkreis",
          "scharding", "grieskirchen", "eferding", "kirchdorf an der krems", "windischgarsten",
          "spital am pyhrn", "marchtrenk", "horsching", "traun", "ansfelden", "leonding",
          "st georgen an der gusen", "mauthausen", "perg", "grein", "kremsmunster", "lambach",
          "schwanenstadt", "timelkam", "frankenmarkt", "aigen schlagl", "rohrbach berg", "bad hall",
          "garsten", "losenstein", "weyer", "kleinreifling", "neumarkt kallham", "wels hbf",
          "st valentin landesgrenze", "hinterstoder", "mattighofen", "altheim"),
    "S": ("salzburg", "salcburk", "salzburg hbf", "hallein", "golling abtenau", "golling",
          "bischofshofen", "schwarzach st veit", "zell am see", "saalfelden", "st johann im pongau",
          "bad gastein", "bad hofgastein", "radstadt", "mittersill", "krimml", "seekirchen",
          "seekirchen am wallersee", "neumarkt am wallersee", "strasswalchen", "steindorf bei strasswalchen",
          "oberndorf bei salzburg", "lamprechtshausen", "burmoos", "tamsweg", "werfen", "kaprun",
          "bruck fusch", "eben im pongau", "altenmarkt im pongau", "pinzgauer lokalbahn",
          "salzburg liefering", "salzburg gnigl", "salzburg aigen", "kuchl", "puch bei hallein",
          "elsbethen"),
    "ST": ("graz", "graz hbf", "styrsky hradec", "bruck an der mur", "bruck mur", "leoben", "leoben hbf",
           "kapfenberg", "murzzuschlag", "kindberg", "knittelfeld", "judenburg", "zeltweg", "unzmarkt",
           "selzthal", "liezen", "schladming", "stainach irdning", "bad aussee", "admont", "gleisdorf",
           "weiz", "feldbach", "fehring", "leibnitz", "spielfeld", "spielfeld strass", "wildon",
           "koflach", "voitsberg", "deutschlandsberg", "frohnleiten", "peggau deutschfeistritz",
           "eisenerz", "trofaiach", "hartberg", "furstenfeld", "bad radkersburg", "gratkorn", "mixnitz",
           "murau", "murau stolzalpe", "lieboch", "kalsdorf", "graz flughafen", "graz ostbahnhof",
           "graz don bosco", "puntigam", "st michael in obersteiermark", "mitterdorf veitsch", "krieglach",
           "langenwang", "spital am semmering", "grobming", "trieben", "rottenmann",
           "fohnsdorf", "fridlbach", "stubenberg", "wies eibiswald", "gross st florian"),
    "K": ("klagenfurt", "klagenfurt hbf", "villach", "villach hbf", "spittal millstattersee",
          "spittal an der drau", "st veit an der glan", "wolfsberg", "feldkirchen in karnten",
          "velden am worthersee", "velden", "portschach am worthersee", "portschach", "krumpendorf",
          "bleiburg", "volkermarkt", "hermagor", "mallnitz obervellach", "mallnitz", "obervellach",
          "arnoldstein", "rosenbach", "friesach", "treibach althofen", "launsdorf hochosterwitz",
          "oberdrauburg", "greifenburg", "paternion", "ferndorf", "gmund in karnten", "radenthein",
          "ossiach", "st paul im lavanttal", "lavamund", "villach westbahnhof", "klagenfurt ost",
          "lendorf", "sachsenburg", "kuhnsdorf", "grafenstein", "faak am see",
          "st andra im lavanttal", "kotschach mauthen"),
    "T": ("innsbruck", "innsbruck hbf", "kufstein", "worgl", "worgl hbf", "jenbach", "schwaz",
          "hall in tirol", "telfs", "telfs pfaffenhofen", "landeck", "landeck zams", "imst", "imst pitztal",
          "otztal", "kitzbuhel", "st johann in tirol", "fieberbrunn", "hochfilzen", "kirchberg in tirol",
          "brixlegg", "rattenberg", "matrei", "matrei am brenner", "steinach am brenner", "seefeld",
          "seefeld in tirol", "scharnitz", "reutte", "reutte in tirol", "lienz", "ehrwald",
          "ehrwald zugspitzbahn", "mayrhofen", "zell am ziller", "fugen", "st anton am arlberg",
          "langkampfen", "kundl", "radfeld", "volders", "fritzens", "terfens", "zirl",
          "kematen in tirol", "volders baumkirchen", "innsbruck west", "pians", "strengen", "kirchbichl", "schaftenau", "wattens", "absam",
          "hopfgarten", "westendorf", "oberndorf in tirol", "kitzbuhel hahnenkamm"),
    "V": ("bregenz", "bregenz hafen", "dornbirn", "feldkirch", "bludenz", "hohenems", "gotzis",
          "rankweil", "lustenau", "lochau", "lochau horbranz", "wolfurt", "schruns", "langen am arlberg",
          "nenzing", "frastanz", "lauterach", "altach", "hard fussach", "bregenz riedenburg",
          "dornbirn schoren", "dornbirn haselstauden", "klaus in vorarlberg", "sulz rothis",
          "dalaas", "klosterle", "schlins beschling", "ludesch", "nuziders", "tschagguns",
          "vandans", "st anton im montafon", "lingenau"),
}
_STATE_NAMES = {"W": "Vídeň", "N": "Dolní Rakousko", "B": "Burgenland", "O": "Horní Rakousko",
                "S": "Salcbursko", "ST": "Štýrsko", "K": "Korutany", "T": "Tyrolsko", "V": "Vorarlbersko"}
_STATE_INDEX: list[tuple[str, str]] = sorted(
    ((word, code) for code, words in AT_STATES.items() for word in words),
    key=lambda item: -len(item[0]))
_STATE_BY_FIRST: dict[str, list[tuple[tuple[str, ...], int, str]]] = {}
for _srank, (_sword, _scode) in enumerate(_STATE_INDEX):
    _sparts = tuple(_sword.split())
    if _sparts:
        _STATE_BY_FIRST.setdefault(_sparts[0], []).append((_sparts, _srank, _scode))


@lru_cache(maxsize=4096)
def state_of(name: str) -> str | None:
    """Rakouská spolková země stanice ("W", "N", "O" …); ``None`` = nevíme.
    Rozhoduje nejdelší klíčové slovo, takže „Flughafen Wien“ je N, ne W."""
    if marked_country(name) not in (None, "AT"):
        return None
    words = tuple(normalize(name).split())
    best_rank: int | None = None
    best_code: str | None = None
    n_words = len(words)
    for i, w in enumerate(words):
        candidates = _STATE_BY_FIRST.get(w)
        if not candidates:
            continue
        for phrase, rank, code in candidates:
            if best_rank is not None and rank >= best_rank:
                continue
            plen = len(phrase)
            if plen == 1 or (i + plen <= n_words and words[i:i + plen] == phrase):
                best_rank = rank
                best_code = code
    return best_code


def state_name(code: str) -> str:
    return _STATE_NAMES.get(code, code)


# ---- německé spolkové země ---------------------------------------------------------
#: Přídomek v závorce za jménem německé stanice -> spolková země („Neustadt(Sachs)“);
#: řeky a pohoří, které jdou víc zeměmi (Lahn, Harz, Elster, Saale), tu záměrně nejsou.
_LAND_BY_SUFFIX = {
    "BW": ("Württ", "Wuertt", "Baden", "Württemberg", "Schwarzw", "Schwarzwald"),
    "BY": ("Bay", "Bayern", "Oberpf", "Opf", "Oberfr", "Ofr", "Mittelfr", "Unterfr", "Schwab", "Schwaben",
           "Obb", "Oberbay", "Niederbay", "Allgäu"),
    "HE": ("Hess", "Hessen"), "NI": ("Han", "Hann", "Oldb", "Oldenburg"),
    "NW": ("Westf", "Rheinl", "Westfalen", "Rheinland", "Ruhr"), "RP": ("Pfalz", "Rheinhess"),
    "SL": ("Saar",), "SH": ("Holst", "Holstein", "Schleswig"), "BB": ("Mark", "Oder", "Dosse"),
    "MV": ("Meckl", "Vorpommern"), "SN": ("Sachs", "Vogtl", "Erzgeb", "Sachsen", "Oberlausitz"),
    "ST": ("Altm", "Anhalt"), "TH": ("Thür", "Thüringen", "Thuer")}
_LAND_OF_SUFFIX = {word: land for land, words in _LAND_BY_SUFFIX.items() for word in words}
#: Stanice, které databáze míst nezná nebo leží těsně u hranice země.
_LAND_BY_NAME = {"bitterfeld": "ST", "flughafen ber": "BB", "berlin brandenburg airport": "BB",
                 "brandenburg hbf": "BB", "ludwigshafen rhein hbf": "RP"}
_SUFFIX_RE = re.compile(r"\(([^()]+)\)")


@lru_cache(maxsize=1)
def _land_points() -> list[tuple[float, float, str]]:
    """Německá sídla (šířka, délka, spolková země) – ``tools/build_laender.py``."""
    path = Path(__file__).with_name("data") / "de_laender.json.gz"
    try:
        points = json.loads(gzip.decompress(path.read_bytes()))["points"]
    except (OSError, ValueError, KeyError):       # bez dat se zemské jízdenky jen nenabídnou
        return []
    return sorted((flat[i] / 100, flat[i + 1] / 100, land) for land, flat in points.items()
                  for i in range(0, len(flat), 2))


def land_at(lat: float, lon: float) -> str | None:
    """Spolková země bodu: nejbližší sídlo do 1,5 km, jinak shoda tří nejbližších do 15 km."""
    from bisect import bisect_left

    points = _land_points()
    near = sorted((km((lat, lon), p[:2]), p[2])
                  for p in points[bisect_left(points, (lat - 0.14,)):bisect_left(points, (lat + 0.14,))]
                  if abs(p[1] - lon) < 0.25)[:3]
    if not near or near[0][0] > 15:
        return None
    if near[0][0] <= 1.5 or len({land for _, land in near}) == 1:
        return near[0][1]
    return None


@lru_cache(maxsize=4096)
def land_of(name: str) -> str | None:
    """Německá spolková země stanice („SN“, „BY“ …); ``None`` = mimo Německo nebo nevíme."""
    for suffix in _SUFFIX_RE.findall(name or ""):
        if suffix.strip(" .") in _LAND_OF_SUFFIX:
            return _LAND_OF_SUFFIX[suffix.strip(" .")]
    known = _LAND_BY_NAME.get(normalize(name))
    if known:
        return known
    from . import stations

    place = stations.place(name)
    if place is None or place.code != "DE" or place.lat is None or place.lon is None:
        return None
    return land_at(place.lat, place.lon)


# ---- státní svátky (síťové jízdenky platí jako o víkendu) -----------------------
@lru_cache(maxsize=1)
def _region_points() -> dict[str, list[tuple[float, float, str]]]:
    """Sídla (šířka, délka, kraj) podle zemí – ``tools/build_regions.py``."""
    path = Path(__file__).with_name("data") / "eu_regions.json.gz"
    try:
        points = json.loads(gzip.decompress(path.read_bytes()))["points"]
    except (OSError, ValueError, KeyError):
        return {}
    out: dict[str, list[tuple[float, float, str]]] = {}
    for code, flat in points.items():
        out.setdefault(code[:2], []).extend((flat[i] / 100, flat[i + 1] / 100, code)
                                            for i in range(0, len(flat), 2))
    return {country: sorted(found) for country, found in out.items()}


def region_at(lat: float, lon: float, country: str) -> str | None:
    """Kraj (ISO 3166-2) bodu: nejbližší sídlo do 3 km, jinak shoda tří nejbližších do 25 km."""
    from bisect import bisect_left

    points = _region_points().get(country, [])
    near = sorted((km((lat, lon), p[:2]), p[2])
                  for p in points[bisect_left(points, (lat - 0.25,)):bisect_left(points, (lat + 0.25,))]
                  if abs(p[1] - lon) < 0.6)[:3]
    if not near or near[0][0] > 25:
        return None
    if near[0][0] <= 3 or len({code for _, code in near}) == 1:
        return near[0][1]
    return None


@lru_cache(maxsize=8192)
def region_of(name: str) -> str | None:
    """Kraj stanice mimo CZ/DE/AT („HU-BA“, „PL-12“, „CH-ZH“); ``None`` = nevíme."""
    from . import stations

    country = country_of(name)
    if country is None or country not in _region_points():
        return None
    place = stations.place(name)
    if place is None or place.code != country or place.lat is None or place.lon is None:
        return None
    return region_at(place.lat, place.lon, country)


def _easter(year: int) -> dt.date:
    """Velikonoční neděle (gregoriánský výpočet, anonymní algoritmus)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7          # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


@lru_cache(maxsize=64)
def holidays(year: int, country: str) -> frozenset[dt.date]:
    """Státní svátky: Rakousko ("AT"), Bavorsko ("DE"), celé Německo ("DE*"), Česko,
    Polsko. V Německu i 24. a 31. 12. – zemské jízdenky tehdy platí jako o víkendu."""
    easter = _easter(year)
    moving = {"AT": (1, 39, 50, 60), "DE": (-2, 1, 39, 50, 60), "DE*": (-2, 1, 39, 50),
              "CZ": (-2, 1), "PL": (1, 60)}.get(country, ())
    fixed = {"AT": ((1, 1), (1, 6), (5, 1), (8, 15), (10, 26), (11, 1), (12, 8), (12, 25), (12, 26)),
             "DE": ((1, 1), (1, 6), (5, 1), (8, 15), (10, 3), (11, 1), (12, 24), (12, 25), (12, 26),
                    (12, 31)),
             "DE*": ((1, 1), (5, 1), (10, 3), (12, 24), (12, 25), (12, 26), (12, 31)),
             "CZ": ((1, 1), (5, 1), (5, 8), (7, 5), (7, 6), (9, 28), (10, 28), (11, 17), (12, 24),
                    (12, 25), (12, 26)),
             "PL": ((1, 1), (1, 6), (5, 1), (5, 3), (8, 15), (11, 1), (11, 11), (12, 24), (12, 25),
                    (12, 26))}.get(country, ())
    return frozenset([*(easter + dt.timedelta(days=d) for d in moving),
                      *(dt.date(year, m, d) for m, d in fixed)])


def is_day_off(day: dt.date, country: str) -> bool:
    """Sobota, neděle nebo státní svátek."""
    return day.weekday() >= 5 or day in holidays(day.year, country)


# ---- regionální vlaky v Německu a Rakousku -------------------------------------------
#: Druhy vlaků, ve kterých platí regionální jízdenky (Deutschlandticket, Einfach-Raus,
#: zemské jízdenky): Rakousko, Německo (i soukromí dopravci) a české Os/Sp/R přes hranici.
REGIONAL_TRAINS = frozenset({
    "R", "REX", "S", "CJX", "IR",
    "RB", "RE", "ALX", "AG", "BRB", "MEX", "OPB", "ERB", "IRE", "M", "FEX", "RS", "BOB", "ERX",
    "EB", "HLB", "NWB", "VIA", "STB", "WFB", "ME", "EVB", "NBE", "SWE", "TLX", "TL", "ABR", "RT",
    "BLB", "OS", "SP"})
#: Dálkové vlaky – v Německu a Rakousku je volba „jen regionální vlaky“ vyřadí.
LONG_DISTANCE_TRAINS = frozenset({
    "ICE", "IC", "EC", "ECE", "RJ", "RJX", "NJ", "EN", "D", "TGV", "FLX", "WB", "ES", "EST",
    "IRX", "ICN", "EX", "RX", "SC", "LE", "RGJ", "NIGHTJET", "WESTBAHN"})
_REGIONAL_COUNTRIES = frozenset({"DE", "AT"})


def train_category(line: str) -> str:
    """Druh vlaku z označení linky: „REX 7“ → „REX“, „ICE123“ → „ICE“,
    „Zug RE1“ a „DPN RB27“ (tak je píše ÖBB) → „RE“, „RB“."""
    m = _TRAIN_CAT_RE.match(_TRAIN_PREFIX_RE.sub("", line or ""))
    return m.group(0).upper() if m else ""


def is_regional_leg(leg) -> bool:
    """Projde úsek volbou „jen regionální vlaky“? Autobusy, MHD a pěší přesuny ano,
    vlak v Německu/Rakousku jen regionální; mimo DE/AT se nehlídá."""
    if leg.mode.value != "train":
        return True
    countries = {country_of(leg.origin), country_of(leg.destination)}
    if not countries & set(_REGIONAL_COUNTRIES):
        return True
    category = train_category(leg.line)
    if category in REGIONAL_TRAINS:
        return True
    return category not in LONG_DISTANCE_TRAINS and category not in ("", "VLAK", "ZUG")


# ---- regionální síťové jízdenky --------------------------------------------------
#: Dálkové a komerční autobusy – síťová jízdenka v nich neplatí ani tam, kde platí v autobusech.
_COACHES = re.compile(r"flix|regiojet|student agency|leo express|blablacar|eurolines|citylink|megabus|national express coach", re.I)


#: Země, kde jízdenky platí v regionálních vlacích všech dopravců (MÁV i GYSEV…), takže
#: u vlaku s neznámým dopravcem stačí jistý druh vlaku.
_KNOWN_RAIL = frozenset({"HU", "AT", "DE", "CH"})
_SURELY_REGIONAL = frozenset({"R", "RE", "RB", "S", "REX", "CJX", "SZ", "REGIO"})
#: Vyhledávače, které u cizích vlaků píšou jako dopravce sebe.
_SELLER_HOME = {"cd": "CZ", "mav": "HU", "obb": "AT"}


def real_carrier(leg) -> str:
    """Dopravce úseku; prázdné, když ho zdroj nezná nebo místo něj píše sebe
    (ČD u vlaku Saarbrücken – Mannheim, MÁV u railjetu Wien – Graz)."""
    name = normalize(leg.carrier or "")
    if name == "daten nicht vorhanden":
        return ""
    home = _SELLER_HOME.get(name)
    if home is not None:
        ends = {country_of(leg.origin), country_of(leg.destination)}
        if None not in ends and home not in ends:
            return ""
    return leg.carrier or ""


def local_train(leg, country: str) -> bool:
    """Jistý regionální vlak v zemi ``country``, u kterého dopravce neznáme
    (GYSEV v datech ÖBB) – nebo jede přes hranici a uvedený je ten zahraniční."""
    if country not in _KNOWN_RAIL or train_category(leg.line) not in _SURELY_REGIONAL:
        return False
    name = real_carrier(leg)
    return not name or _SELLER_HOME.get(normalize(name), country) != country


@dataclass(frozen=True)
class RegionalPass:
    """Síťová jízdenka na den (Einfach-Raus-Ticket, Bayern-Ticket, zemské
    Freizeit-Tickety). Cena podle cestujících, platnost podle dne a hodiny,
    oblast podle země, spolkových zemí nebo klíčových slov stanic."""

    name: str
    country: str
    entries: tuple[str, ...]          # první stanice za hranicí z Česka (prázdné = jen cesty uvnitř oblasti)
    area: tuple[str, ...]             # klíčová slova cílů, kde jízdenka platí ("" = celá země / spolkové země)
    categories: tuple[str, ...]       # druhy vlaků, kde platí
    first: Decimal                    # cena za prvního (u rodinné jízdenky za skupinu) v ``currency``
    extra: Decimal                    # za každého dalšího
    min_people: int
    max_people: int
    url: str
    states: tuple[str, ...] = ()      # rakouské spolkové země (``AT_STATES``)
    group: tuple[tuple[int, Decimal], ...] = ()   # cena podle počtu osob (Einfach-Raus-Ticket)
    child: Decimal | None = None      # EUR za dítě 6–14 let (jinak jako dospělý)
    max_adults: int | None = None     # rodinná jízdenka: nejvýš tolik dospělých …
    max_children: int = 0             # … a dětí do 15 let, cena ``first`` za všechny
    weekend_only: bool = False        # jen soboty, neděle a svátky
    weekday_from: int | None = 9      # ve všední dny až od (hodina); ``None`` = celý den
    until: int = 3                    # platí do této hodiny následujícího dne (0 = do půlnoci)
    hours: int | None = None          # místo kalendářního dne platí N hodin od začátku
    local: bool = False               # i autobusy, tramvaje a metro v oblasti
    card: str | None = None           # předplatné (``DiscountCard``): kdo ho má, jede zdarma
    beyond: tuple[str, ...] = ()      # klíčová slova stanic za hranicí, kam jízdenka ještě platí
    validity: str = "ve všední dny od 9:00, o víkendu celý den"
    currency: str = "EUR"
    free_children: int = 0            # tolik dětí 6–14 let jede s platícím zdarma (Länder-Tickets)
    carriers: tuple[str, ...] = ()    # jen vlaky (a autobusy) těchto dopravců – slova z ``Leg.carrier``
    not_categories: tuple[str, ...] = ()   # druhy vlaků, kde neplatí (``categories`` prázdné = jinak všechny)
    not_within: tuple[str, ...] = ()  # neplatí na cesty celé uvnitř této spolkové země
    weekend_from: int = 0             # o víkendu a svátku až od (hodina; noční jízdenka 18)
    weekend_until: int | None = None  # v pátek, sobotu a před svátkem platí déle než ``until``
    span: tuple[int, int] | None = None    # celý víkend: (od hodiny před volnem, do hodiny po něm)
    holidays_of: str | None = None    # podle kterých svátků (jinak ``country``)
    label: str | None = None          # oblast slovy
    laender: tuple[str, ...] = ()     # německé spolkové země (``land_of``)
    kraje: tuple[str, ...] = ()       # české kraje („Ústecký kraj“)
    transit: tuple[str, ...] = ()     # země, jejichž zastávky cestou nevadí (jízdenka přes hranici)
    start: tuple[str, ...] = ()       # jen pro cesty začínající v těchto zemích (cena v místní měně)
    between: tuple[tuple[str, ...], ...] = ()   # jen mezi těmito dvěma skupinami stanic (klíčová slova)
    max_km: int | None = None         # nejdelší cesta v tarifních km
    since: dt.date | None = None      # platí (za tuto cenu) od …
    to: dt.date | None = None         # … do včetně
    days: tuple[int, ...] = ()        # jen v tyto dny v týdnu (0 = pondělí)
    single: bool = False              # jednosměrná jízdenka – ne na cestu tam i zpět
    round_trip: bool = False          # zpáteční jízdenka – jen na cestu tam i zpět
    not_carriers: tuple[str, ...] = ()     # dopravci, u kterých neplatí
    beyond_trains_only: bool = False  # za hranicí oblasti (``beyond``) jen vlaky, ne autobusy a MHD
    except_: str = "Neplatí v RJ/RJX/IC/EC/ICE/NJ ani u WESTbahn"

    @property
    def paying(self) -> str:
        """„s vaším Deutschlandticketem“ – jen předplatné."""
        return {"In Karta IN 100": "s vaší In Kartou IN 100", "KlimaTicket Ö": "s vaším KlimaTicketem Ö"}.get(
            self.name, f"s vaším {self.name}em")

    def _off(self, day: dt.date) -> bool:
        return is_day_off(day, self.holidays_of or self.country)

    def price(self, passengers) -> Decimal | None:
        """Cena v ``currency`` za skupinu; ``passengers`` = počet dospělých nebo ``Passenger``-y.
        Děti do 6 let jezdí zdarma a nepočítají se. ``None`` = skupina se nevejde."""
        if self.card is not None:                             # předplatné (Deutschlandticket)
            if isinstance(passengers, int):
                return None
            payers = [p for p in passengers if p.age >= 6]
            if not payers or not all(self.card in {c.value for c in p.cards} for p in payers):
                return None
            return Decimal(0)
        ages = [26] * passengers if isinstance(passengers, int) else [p.age for p in passengers]
        ages = [a for a in ages if a >= 6]
        children = sum(1 for a in ages if a < 15)
        adults = len(ages) - children
        if self.max_adults is not None:                       # rodinná jízdenka
            if not 1 <= adults <= self.max_adults or children > self.max_children \
                    or len(ages) > self.max_people:
                return None
            return self.first
        if self.free_children and ages:                       # děti zdarma, aspoň jeden platí
            free = min(children, self.free_children, len(ages) - 1)
            ages = ages[free:]
        if not self.min_people <= len(ages) <= self.max_people:
            return None
        if self.group:
            return dict(self.group).get(len(ages))
        if self.child is not None:
            if adults == 0:
                return self.child * children
            return self.first + self.extra * (adults - 1) + self.child * children
        if self.extra == 0:
            return self.first
        return self.first + self.extra * (len(ages) - 1)

    def valid_at(self, when: dt.datetime) -> bool:
        """Dá se s jízdenkou v tuto chvíli vyrazit? (Víkendy a svátky celý den.)"""
        day = when.date()
        if (self.since and day < self.since) or (self.to and day > self.to) \
                or (self.days and day.weekday() not in self.days):
            return False
        day_off = self._off(when.date())
        if self.span is not None:
            start, end = self.span
            day = dt.timedelta(days=1)
            return (day_off or (when.hour >= start and self._off(when.date() + day))
                    or (when.hour < end and self._off(when.date() - day)))
        if self.weekend_only:
            return day_off
        if day_off:
            return when.hour >= self.weekend_from
        return self.weekday_from is None or when.hour >= self.weekday_from

    def valid_until(self, start: dt.datetime, end: dt.datetime) -> bool:
        """Stihne se cesta, než jízdenka propadne?"""
        if self.card is not None:
            return True                                       # měsíční předplatné
        if self.hours is not None:
            return end - start <= dt.timedelta(hours=self.hours)
        last, until = start.date() + dt.timedelta(days=1), self.until
        if self.span is not None:                             # do rána prvního pracovního dne
            until = self.span[1]
            if not self._off(start.date()) and start.hour < until:
                last = start.date()
            while self._off(last):
                last += dt.timedelta(days=1)
        elif self.weekend_until is not None and (start.weekday() in (4, 5) or self._off(last)
                                                 and last.weekday() < 5):
            until = self.weekend_until
        return end <= dt.datetime.combine(last, dt.time(until), tzinfo=start.tzinfo)

    def train_ok(self, line: str) -> bool:
        category = train_category(line)
        # druh může být až v závorce: „27 (ICE 178)“ (linka U 27 v IDOSu)
        if {category, *(w.upper() for w in _TRAIN_CAT_RE.findall(line or ""))} & set(self.not_categories):
            return False
        return not self.categories or category in self.categories

    def carrier_ok(self, carrier: str | None) -> bool:
        """Jede úsek dopravce, u kterého jízdenka platí? (Bez omezení vždy.)"""
        words = f" {normalize(carrier or '')} "
        if any(f" {c} " in words for c in self.not_carriers):
            return False
        return not self.carriers or any(f" {c} " in words for c in self.carriers)

    def covers(self, destination: str) -> bool:
        """Leží stanice v oblasti jízdenky?"""
        if self.beyond:
            n = " " + normalize(destination) + " "
            if any(f" {w} " in n for w in self.beyond):
                return True
        if self.between:
            return self._side(destination) is not None
        if self.kraje and _kraj_of(destination) in self.kraje:
            return True
        if self.laender:
            return land_of(destination) in self.laender
        if self.states:
            return state_of(destination) in self.states
        if not self.area:
            country = country_of(destination)
            if country != "CZ" and self.country == "CZ" and marked_country(destination) is None:
                from . import stations         # Zliv, Břest … podle seznamu českých stanic

                place = stations.rail_place(destination)
                return place is not None and bool(place.kraj)
            return country == self.country
        n = " " + normalize(destination) + " "
        return any(f" {w} " in n for w in self.area)

    def _side(self, name: str) -> int | None:
        """Do které ze dvou skupin (``between``) stanice patří?"""
        n = " " + normalize(name) + " "
        return next((i for i, words in enumerate(self.between) if any(f" {w} " in n for w in words)), None)

    def outside(self, name: str) -> bool:
        """Leží stanice prokazatelně mimo oblast? (Neznámá stanice ne.)"""
        if self.covers(name):
            return False
        if self.states:
            state = state_of(name)
            if state is not None:
                return True
        if self.laender and land_of(name) is not None:
            return True
        country = country_of(name)
        return country is not None and country != self.country and country not in self.transit

    def vehicle_ok(self, leg) -> bool:
        """Platí jízdenka v tomto vlaku (autobusu, tramvaji)? Oblast se tu nehlídá."""
        if leg.mode.value == "train":
            return self.train_ok(leg.line) and (self.carrier_ok(real_carrier(leg))
                                                or local_train(leg, self.country))
        if not self.carrier_ok(leg.carrier):
            return False
        if not self.local or _COACHES.search(f"{leg.carrier} {leg.line}"):
            return False
        return not self.beyond_trains_only or {land_of(leg.origin), land_of(leg.destination)} <= set(self.laender)

    def covers_legs(self, legs) -> bool:
        """Dá se celý úsek ``legs`` projet s touto jízdenkou? Druhy vlaků (a autobusů,
        tramvají), začátek a konec v oblasti, žádná zastávka prokazatelně mimo ni."""
        rides = [leg for leg in legs if leg.mode.value != "walk"]
        if not rides:
            return False
        for leg in rides:
            if not self.vehicle_ok(leg):
                return False
            names = [leg.origin, leg.destination, *(s.name for s in leg.stops)]
            if any(self.outside(name) for name in names):
                return False
        first, last = rides[0].origin, rides[-1].destination
        if self.not_within and state_of(first) in self.not_within and state_of(last) in self.not_within:
            return False
        if self.start and country_of(first) not in self.start:
            return False
        if self.between and {self._side(first), self._side(last)} != {0, 1}:
            return False
        if self.max_km is not None and not _tariff_km(rides) <= self.max_km:
            return False
        return self.covers(first) and self.covers(last)

    @property
    def area_label(self) -> str:
        if self.label:
            return self.label
        if self.states:
            return ", ".join(state_name(s) for s in self.states)
        return {"AT": "celé Rakousko", "DE": "Bavorsko"}.get(self.country, self.country)


def _kraj_of(name: str) -> str | None:
    """Český kraj stanice; cizí místa stejného jména („Benešov (AT)“) ne."""
    from . import stations

    if country_of(name) != "CZ":
        return None
    place = stations.rail_place(name)
    return (place.kraj or None) if place is not None else None


#: Trať je delší než vzdušná čára – opatrný odhad pro jízdenky s omezením v km.
_DETOUR = 1.4


def _tariff_km(rides) -> float:
    """Horní odhad délky cesty v km (součet úseků vzdušnou čarou × přirážka na zákruty);
    neznámá poloha = nekonečno, jízdenka s omezením délky se nenabídne."""
    total = 0.0
    for leg in rides:
        distance = trip_km(leg.origin, leg.destination)
        if distance is None:
            return float("inf")
        total += distance
    return total * _DETOUR


_REGIO_AT = ("R", "REX", "S", "CJX")
#: Rakouské vstupní stanice z Česka do Dolního Rakouska (Gmünd, Břeclav, Znojmo, Mikulov)
#: a Horního Rakouska (Horní Dvořiště → Summerau).
_ENTRIES_NO = ("Gmünd NÖ", "Hohenau", "Bernhardsthal", "Retz", "Laa an der Thaya")

#: Vlaky ČD (jízdní řády píší „ČD“, „České dráhy“ i „Ceske Drahy“).
_CD = ("cd", "ceske drahy")
#: Regionální vlaky v Německu (bez rakouských a českých kategorií; „R“ = tak píše
#: německé regionální vlaky ČD: „R 4008“ je RE1 München – Nürnberg).
_REGIO_DE = tuple(sorted(REGIONAL_TRAINS - {"REX", "CJX", "IR", "OS", "SP"}))
#: První polské stanice za hranicí na tratích z Česka.
_ENTRIES_PL = ("Międzylesie", "Chałupki", "Cieszyn")

_BAYERN = RegionalPass(
    "Bayern-Ticket", "DE",
    entries=("Furth im Wald", "Bayerisch Eisenstein", "Schirnding", "Marktredwitz"),
    area=("munchen", "muenchen", "mnichov", "regensburg", "rezno", "nurnberg", "nuernberg",
          "norimberk", "passau", "pasov", "plattling", "landshut", "furth im wald", "cham",
          "schwandorf", "weiden", "marktredwitz", "hof", "bayreuth", "bamberg", "wurzburg",
          "augsburg", "ingolstadt", "rosenheim", "freilassing", "salzburg", "deggendorf",
          "straubing", "zwiesel", "bayerisch eisenstein", "schirnding", "lindau",
          "kufstein", "ulm", "sonneberg", "memmingen", "crailsheim", "reutte", "ehrwald"),
    categories=_REGIO_DE,
    first=Decimal(35), extra=Decimal(12), min_people=1, max_people=5, free_children=3, local=True,
    except_="Neplatí v ICE/IC/EC", label="Bavorsko, Salzburg, Kufstein a Ulm",
    url="https://www.bahn.de/angebot/regio/laender-tickets/bayern-ticket",
    validity="1–5 osob a až 3 děti 6–14 let zdarma, ve všední dny od 9:00, o víkendu a svátcích "
             "celý den, do 3:00 dalšího dne; i MHD a většina autobusů")

PASSES = [
    RegionalPass(
        "Einfach-Raus-Ticket", "AT",
        entries=(*_ENTRIES_NO[:1], "Summerau", *_ENTRIES_NO[1:]),
        area=(), categories=_REGIO_AT,
        first=Decimal(39), extra=Decimal(0), min_people=2, max_people=5,
        group=((2, Decimal(39)), (3, Decimal(43)), (4, Decimal(47)), (5, Decimal(51))),
        not_within=("V",),
        url="https://www.oebb.at/de/tickets-kundenkarten/freizeit-urlaub/einfach-raus-ticket",
        validity="2–5 osob, ve všední dny od 9:00, o víkendu a svátcích celý den, do 3:00 dalšího dne; "
                 "jen regionální vlaky ÖBB a Raaberbahn, ne autobusy a tramvaje; ne na cesty jen po Vorarlbersku"),
    _BAYERN,
    RegionalPass(
        "Deutschlandticket", "DE",
        entries=("Furth im Wald", "Bayerisch Eisenstein", "Schirnding", "Marktredwitz", "Bad Schandau"),
        area=(), categories=_REGIO_DE,
        first=Decimal(0), extra=Decimal(0), min_people=1, max_people=9, weekday_from=None,
        local=True, card="de_deutschlandticket", beyond=("salzburg",),
        url="https://www.bahn.de/angebot/regio/deutschland-ticket",
        validity="vaše předplatné – regionální vlaky (RB, RE, S, ALX …), autobusy a MHD v celém "
                 "Německu kdykoli, za hranici jen na vybrané úseky (Freilassing – Salzburg Hbf)"),
    # ---- rakouské zemské jízdenky na den (ceny 2026, ověřte u dopravce) -----------
    RegionalPass(
        "VOR Freizeitticket", "AT", entries=_ENTRIES_NO, area=(), states=("N", "B"),
        categories=_REGIO_AT, first=Decimal("19.90"), extra=Decimal("19.90"),
        min_people=1, max_people=9, weekend_only=True, until=0, local=True,
        url="https://shop.vor.at/index.php/vor/moderation/selectStandardProducts",
        validity="za osobu, jen v soboty, neděle a svátky celý den; regionální vlaky a autobusy VOR "
                 "v Dolním Rakousku a Burgenlandu, ne ve Vídni"),
    RegionalPass(
        "VOR Freizeitticket Plus", "AT", entries=_ENTRIES_NO, area=(), states=("W", "N", "B"),
        categories=_REGIO_AT, first=Decimal("29.60"), extra=Decimal("29.60"),
        min_people=1, max_people=9, weekend_only=True, until=0, local=True,
        url="https://shop.vor.at/index.php/vor/moderation/selectStandardProducts",
        validity="za osobu, jen v soboty, neděle a svátky celý den; regionální vlaky a autobusy VOR "
                 "v Dolním Rakousku, Burgenlandu i MHD ve Vídni"),
    RegionalPass(
        "Freizeit-Ticket OÖ", "AT", entries=("Summerau",), area=(), states=("O",),
        categories=_REGIO_AT, first=Decimal("26.50"), extra=Decimal(0), min_people=1, max_people=6,
        max_adults=2, max_children=4, until=3, local=True,
        url="https://www.ooevv.at/de/tickets-preise/freizeit-ticket-ooe.html",
        validity="až 2 dospělí a 4 děti do 15 let, ve všední dny od 9:00, o víkendu a svátcích celý den, "
                 "do 3:00 dalšího dne; regionální vlaky, autobusy a MHD OÖVV"),
    RegionalPass(
        "Freizeit-Ticket Salzburg", "AT", entries=(), area=(), states=("S",),
        categories=_REGIO_AT, first=Decimal(25), extra=Decimal(0), min_people=1, max_people=6,
        max_adults=2, max_children=4, weekday_from=None, until=3, local=True,
        url="https://salzburg-verkehr.at/tickets-preise/einzelfahrkarten/freizeit-ticket-salzburg/",
        validity="až 2 dospělí a 4 děti do 15 let, celý den do 3:00 dalšího dne; regionální vlaky, "
                 "autobusy a MHD v Salcbursku, ne dálkové vlaky"),
    RegionalPass(
        "Freizeit-Ticket Steiermark", "AT", entries=(), area=(), states=("ST",),
        categories=("S", "R", "REX", "IR"), first=Decimal(15), extra=Decimal(15),
        min_people=1, max_people=9, weekend_only=True, until=0, local=True,
        url="https://www.oebb.at/de/regionale-angebote/steiermark/freizeit-ticket-steiermark",
        validity="za osobu, jen v soboty, neděle a svátky 0–24 h; S-Bahn, R, REX, IR, autobusy "
                 "a MHD ve Štýrsku, ne dálkové vlaky"),
    RegionalPass(
        "Freizeit-Ticket Kärnten", "AT", entries=(), area=(), states=("K",),
        categories=("S", "R", "REX", "IR"), first=Decimal("14.90"), extra=Decimal("14.90"),
        child=Decimal("7.90"), min_people=1, max_people=9, weekend_only=True, until=3, local=True,
        url="https://www.oebb.at/de/regionale-angebote/kaernten/freizeit-ticket.html",
        validity="14,90 € dospělý, 7,90 € dítě, jen v soboty, neděle a svátky do 3:00 dalšího dne; "
                 "S-Bahn, REX, regionální vlaky, IR v Korutanech a autobusy Kärntner Linien, "
                 "ne Railjet/EC/IC/Nightjet"),
    RegionalPass(
        "Tagesticket Tirol 2Plus", "AT", entries=(), area=(), states=("T",),
        categories=_REGIO_AT, first=Decimal("42.60"), extra=Decimal(0), min_people=1, max_people=5,
        max_adults=2, max_children=3, weekday_from=None, until=0, local=True,
        url="https://www.vvt.at/tickets/zeitkarten",
        validity="až 2 dospělí a 3 děti, celý den; regionální vlaky, autobusy a MHD VVT v Tyrolsku, "
                 "ne dálkové vlaky"),
    RegionalPass(
        "VMOBIL Tageskarte MAXIMO", "AT", entries=(), area=(), states=("V",),
        categories=_REGIO_AT, first=Decimal("18.40"), extra=Decimal("18.40"),
        min_people=1, max_people=9, weekday_from=None, hours=24, local=True,
        url="https://www.vmobil.at/de/tickets",
        validity="za osobu, 24 hodin od začátku platnosti; vlaky a autobusy v celém Vorarlbersku "
                 "(levnější LOKAL 4,60 € / REGIO 9,20 € jen pro menší oblast)"),
    # ---- ověřeno 25. 12. 2026 na webech dopravců -----------------------------------
    replace(_BAYERN, name="Bayern-Ticket Nacht", first=Decimal(33), extra=Decimal(9),
            weekday_from=18, weekend_from=18, until=6, weekend_until=7,
            validity="1–5 osob a až 3 děti 6–14 let zdarma, od 18:00 do 6:00 (v pátek, sobotu a před "
                     "svátkem do 7:00); i MHD a většina autobusů"),
    RegionalPass(
        "Quer-durchs-Land-Ticket", "DE",
        entries=("Furth im Wald", "Bayerisch Eisenstein", "Schirnding", "Marktredwitz", "Bad Schandau"),
        area=(), categories=_REGIO_DE, first=Decimal(53), extra=Decimal(14), min_people=1, max_people=5,
        free_children=3, holidays_of="DE*", label="celé Německo", except_="Neplatí v ICE/IC/EC",
        url="https://www.bahn.de/angebot/regio/quer-durchs-land-ticket",
        validity="1–5 osob a až 3 děti 6–14 let zdarma, ve všední dny od 9:00, o víkendu a svátcích "
                 "celý den, do 3:00 dalšího dne; jen regionální vlaky a S-Bahn, ne autobusy a MHD"),
    RegionalPass(
        "Celodenní jízdenka ČD", "CZ", entries=(), area=(), categories=(), carriers=_CD,
        first=Decimal(799), extra=Decimal(799), min_people=1, max_people=9, currency="CZK",
        weekday_from=None, until=0, label="celá ČR", except_="Neplatí u RegioJetu, Leo Expressu a Arrivy",
        url="https://www.cd.cz/typy-jizdenek/vnitrostatni-jizdenky/-25903/",
        validity="za osobu, kterýkoli den do půlnoci; všechny vlaky ČD ve 2. třídě, do povinně "
                 "místenkových (SC) ještě místenka"),
    RegionalPass(
        "Skupinová víkendová jízdenka ČD", "CZ", entries=(), area=(), categories=(), carriers=_CD,
        first=Decimal(999), extra=Decimal(0), min_people=1, max_people=5, max_adults=2, max_children=4,
        currency="CZK", weekend_only=True, until=0, label="celá ČR",
        except_="Neplatí u RegioJetu, Leo Expressu a Arrivy",
        url="https://www.cd.cz/typy-jizdenek/vnitrostatni-jizdenky/-25923/",
        validity="až 5 osob, z toho nejvýš 2 starší 15 let, jen v soboty, neděle a svátky do půlnoci; "
                 "všechny vlaky ČD ve 2. třídě, do povinně místenkových (SC) ještě místenky"),
    RegionalPass(
        "Mini bilet turystyczny", "PL", entries=_ENTRIES_PL, area=(), categories=(),
        carriers=("reg", "polregio", "przewozy regionalne"), not_categories=("IR", "SR"),
        first=Decimal(48), extra=Decimal(48), min_people=1, max_people=9, currency="PLN", span=(18, 6),
        label="celé Polsko", except_="Neplatí v IC/TLK/EIC/EIP, interREGIO ani superREGIO",
        url="https://polregio.pl/pl/oferty-i-promocje/oferty-krajowe/bilet-turystyczny/",
        validity="za osobu (na jméno), od 18:00 před víkendem nebo svátkem do 6:00 prvního pracovního "
                 "dne; jen vlaky REGIO"),
    RegionalPass(
        "Bilet turystyczny", "PL", entries=_ENTRIES_PL, area=(), categories=(),
        carriers=("reg", "polregio", "przewozy regionalne", "arriva rp", "kw", "koleje wielkopolskie",
                  "kml", "koleje malopolskie", "lka", "lodzka kolej aglomeracyjna"),
        not_categories=("IR", "SR"),
        first=Decimal(59), extra=Decimal(59), min_people=1, max_people=9, currency="PLN", span=(18, 6),
        label="celé Polsko", except_="Neplatí v IC/TLK/EIC/EIP, interREGIO, ŁKA Sprinter ani na trati na "
                                     "letiště Kraków",
        url="https://polregio.pl/pl/oferty-i-promocje/oferty-krajowe/bilet-turystyczny/",
        validity="za osobu (na jméno), od 18:00 před víkendem nebo svátkem do 6:00 prvního pracovního "
                 "dne; REGIO, Arriva RP, Koleje Wielkopolskie, Małopolskie a ŁKA"),
    RegionalPass(
        "Dolnośląski Bilet Weekendowy", "PL", entries=("Międzylesie",),
        area=("wroclaw", "vratislav", "legnica", "jelenia gora", "walbrzych", "klodzko", "swidnica", "lubin",
              "glogow", "boleslawiec", "zgorzelec", "kudowa zdroj", "polanica zdroj", "duszniki zdroj",
              "szklarska poreba", "karpacz", "trzebnica", "olesnica", "milicz", "wolow", "sobotka",
              "zabkowice slaskie", "dzierzoniow", "bielawa", "strzelin", "ziebice", "kamieniec zabkowicki",
              "bystrzyca klodzka", "miedzylesie", "lubawka", "kamienna gora", "chojnow", "wegliniec",
              "luban slaski", "jaworzyna slaska", "piechowice", "swieradow zdroj", "sroda slaska"),
        categories=(), carriers=("reg", "polregio", "przewozy regionalne", "kd", "koleje dolnoslaskie"),
        not_categories=("IR", "SR"),
        first=Decimal(59), extra=Decimal(59), min_people=1, max_people=9, currency="PLN", span=(18, 6),
        label="Dolní Slezsko", except_="Neplatí v IC/TLK/EIC/EIP, KD Premium ani zvláštních vlacích",
        url="https://polregio.pl/pl/oferty-i-promocje/oferty-regionalne/dolnoslaski-bilet-weekendowy/",
        validity="za osobu, od 18:00 před víkendem nebo svátkem do 6:00 prvního pracovního dne; vlaky "
                 "REGIO a Koleje Dolnośląskie"),
    RegionalPass(
        "Magyarország24", "HU", entries=(), area=(), categories=(),
        carriers=("mav", "gysev", "volanbusz", "volan"),
        not_categories=("IC", "EC", "EX", "EXP", "RJ", "RJX", "EN", "NJ", "ICE", "SC"),
        first=Decimal(4999), extra=Decimal(4999), min_people=1, max_people=9, currency="HUF",
        weekday_from=None, hours=24, local=True, label="celé Maďarsko",
        except_="V IC/EC a dalších příplatkových vlacích jen s příplatkem nebo místenkou, neplatí v MHD "
                "Budapešti",
        url="https://jegy.mav.hu/",
        validity="za osobu, 24 hodin od začátku platnosti; vlaky MÁV a GYSEV a meziměstské autobusy "
                 "Volánbusz ve 2. třídě"),
    # ---- předplatné: kdo ho má, jede zdarma ------------------------------------------
    RegionalPass(
        "KlimaTicket Ö", "AT", entries=(*_ENTRIES_NO[:1], "Summerau", *_ENTRIES_NO[1:]), area=(),
        categories=(), not_categories=("CAT",), first=Decimal(0), extra=Decimal(0), min_people=1,
        max_people=9, weekday_from=None, local=True, card="at_klimaticket", label="celé Rakousko",
        except_="Neplatí v City Airport Train (CAT) a turistických drahách",
        url="https://www.klimaticket.at/",
        validity="vaše předplatné – všechny vlaky včetně railjetu a WESTbahn, autobusy a MHD v Rakousku"),
    RegionalPass(
        "In Karta IN 100", "CZ", entries=(), area=(), categories=(), carriers=_CD, first=Decimal(0),
        extra=Decimal(0), min_people=1, max_people=9, weekday_from=None, card="cz_in_100",
        currency="CZK", label="celá ČR", except_="Neplatí u RegioJetu, Leo Expressu a Arrivy",
        url="https://www.cd.cz/jizdne/in-karta/default.htm",
        validity="vaše předplatné – všechny vlaky ČD ve 2. třídě, do povinně místenkových (SC) místenka"),
]

# Německé zemské a přeshraniční jízdenky (hned za Bayern-Ticket).
from .passes_de import passes as _passes_de  # noqa: E402 - potřebuje RegionalPass

PASSES[2:2] = _passes_de()
