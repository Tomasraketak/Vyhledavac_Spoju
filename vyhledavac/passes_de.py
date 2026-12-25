"""Německé zemské (Länder-Tickets), relační a přeshraniční jízdenky pro ``geo.PASSES``.

Ceny ve 2. třídě ověřené 25. 12. 2026 na webech dopravců a svazů (bwegt.de, vbb.de,
odeg.de, niedersachsentarif.de, mobil.nrw, nah.sh, laenderbahn.com, vvo-online.de,
egronet.de, bodensee-ticket.com, rvl-online.de, tnw.ch, ortenaulinie.de,
fluo.grandest.fr, brb.de, mobiliteit.lu a DB Regio). Změny ceny od 1. 1. 2027 jsou
zapsané jako dvě jízdenky se ``to`` / ``since``.

Záměrně chybí, co se ověřit nepodařilo: Hessenticket, Rheinland-Pfalz/Saarland-Ticket,
Plus Westharz a Ostharz, Luxemburg-Spezial, Saar-Elsass, Saar-Lor-Lux, Euregio-Ticket,
Werdenfels + Innsbruck a Schleswig-Holstein-Ticket s cenou do konce roku 2026. Stejně tak
1. třída, vícedenní, seniorské, prázdninové a zlevněné jízdenky a příplatky k jiné jízdence.

Oblasti popsané jen mapou jsou zapsané opatrně (jen jisté stanice): jízdenka se radši
nenabídne, než aby neplatila.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal as D

_NEW_YEAR = dt.date(2027, 1, 1)
_WEEKDAY_9 = "ve všední dny od 9:00, o víkendu a svátcích celý den, do 3:00 dalšího dne"
_KIDS = "1–5 osob a až 3 děti 6–14 let zdarma"
_NOT_LONG = "Neplatí v ICE/IC/EC"
#: Dálkové a komerční vlaky tam, kde jízdenka platí i v českých vlacích.
_LONG = ("EC", "ECE", "ICE", "IC", "RJ", "RJX", "NJ", "EN", "SC", "EX", "RX", "RGJ", "LE", "FLX", "TGV", "ES", "WB")
#: Dálkoví dopravci (IDOS někdy píše jen číslo linky, druh vlaku ne).
_FERN = ("db fernverkehr", "flixtrain")
#: Vlaky Die Länderbahn (alex, oberpfalzbahn, waldbahn, vogtlandbahn, trilex).
_DLB = ("dlb", "landerbahn", "laenderbahn", "alex", "oberpfalzbahn", "waldbahn", "vogtlandbahn", "trilex")

_VVO = ("dresden", "drazdany", "meissen", "misen", "pirna", "heidenau", "konigstein", "bad schandau", "schona",
        "krippen", "kurort rathen", "sebnitz", "radebeul", "coswig", "riesa", "grossenhain", "freital", "tharandt",
        "radeberg", "kamenz", "hoyerswerda", "altenberg", "dippoldiswalde", "stolpen", "neustadt sachs",
        "arnsdorf", "weinbohla")
_BODENSEE_OST = ("friedrichshafen", "lindau", "meckenbeuren", "st gallen", "sankt gallen", "romanshorn", "nendeln",
                 "schaan", "vaduz")
_BODENSEE_WEST = ("konstanz", "kostnice", "radolfzell", "gottmadingen", "singen hohentwiel", "uberlingen",
                  "meersburg", "markdorf", "neuhausen rheinfall", "diessenhofen", "frauenfeld", "kreuzlingen")
_BODENSEE_SUED = ("gossau sg", "flawil", "buchs sg", "oberriet", "gais", "munchwilen")
_TRIREGIO_MINI = ("lorrach", "weil am rhein", "haltingen", "grenzach", "wyhlen", "rheinfelden", "basel", "basilej",
                  "saint louis", "st louis", "euroairport", "sierentz", "bartenheim")
_TRIREGIO = (*_TRIREGIO_MINI, "schopfheim", "steinen", "zell wiesental", "efringen kirchen", "liestal", "sissach",
             "frick", "laufen", "pratteln", "mulhouse", "mylhuzy")
_BAS_RHIN = ("strasbourg", "strasburk", "haguenau", "wissembourg", "lauterbourg", "selestat", "saverne", "molsheim",
             "obernai", "niederbronn les bains", "bischwiller")
_HAUT_RHIN = ("colmar", "mulhouse", "mylhuzy", "saint louis", "st louis", "thann", "altkirch", "cernay",
              "ribeauville", "rouffach", "sierentz")
_ORTENAU = ("offenburg", "kehl", "lahr", "achern", "oberkirch", "appenweier", "gengenbach", "hausach", "wolfach",
            "oppenau", "bad griesbach", "renchen", "strasbourg", "strasburk")
_BAYERWALD = ("cham", "furth im wald", "schwandorf", "roding", "bad kotzting", "lam", "waldmunchen", "regen",
              "zwiesel", "bodenmais", "bayerisch eisenstein", "frauenau", "spiegelau", "grafenau", "viechtach",
              "gotteszell", "freyung", "waldkirchen")
_EGRONET = ("aue", "weiden", "schleiz", "bayreuth", "zwickau", "greiz", "gera", "hof", "marktredwitz", "munchberg",
            "neuenmarkt", "pegnitz", "auerbach vogtl", "bad elster", "plauen", "adorf", "klingenthal",
            "bad brambach", "schirnding", "annaberg buchholz", "karlovy vary", "sokolov", "cheb",
            "frantiskovy lazne", "kraslice", "chodov")
_VVV = ("plauen", "reichenbach vogtl", "adorf", "klingenthal", "auerbach vogtl", "falkenstein vogtl", "bad elster",
        "bad brambach", "oelsnitz vogtl", "netzschkau", "lengenfeld")
_SLM_BERLIN = ("berlin", "nauen", "eberswalde", "angermunde", "prenzlau", "bernau", "oranienburg", "gransee",
               "furstenberg havel", "wittenberge", "neustadt dosse")
_SLM_MV = ("schwerin", "wismar", "ludwigslust", "stralsund", "greifswald", "anklam", "pasewalk", "zussow",
           "rostock", "neustrelitz", "waren muritz", "gustrow", "neubrandenburg", "demmin")
_SLM_COAST = ("sassnitz", "ostseebad binz", "binz", "bad doberan", "graal muritz", "swinoujscie", "peenemunde",
              "barth", "ribnitz damgarten", "wolgast", "ahlbeck", "heringsdorf", "zinnowitz")


def _changed(pass_, day: dt.date = _NEW_YEAR, **new) -> list:
    """Jízdenka, které se od ``day`` mění cena: (do dne předtím, od toho dne)."""
    return [replace(pass_, to=day - dt.timedelta(days=1)), replace(pass_, since=day, **new)]


def passes() -> list:
    """Jízdenky v pořadí pro ``geo.PASSES``."""
    return [*_laender(), *_city_and_state(), *_routes(), *_czech_border(), *_other_borders()]


def _land(name: str, laender: tuple[str, ...] = (), first=0, extra=0, url: str = "", **more):
    """Zemská jízdenka: 1–5 osob, regionální vlaky, tři děti 6–14 let zdarma."""
    from .geo import _REGIO_DE, RegionalPass

    fields = {"entries": (), "area": (), "categories": _REGIO_DE, "min_people": 1, "max_people": 5,
              "free_children": 3, "holidays_of": "DE*", "except_": _NOT_LONG, "not_carriers": _FERN,
              "validity": f"{_KIDS}, {_WEEKDAY_9}"} | more
    return RegionalPass(name, "DE", first=D(str(first)), extra=D(str(extra)), laender=laender, url=url, **fields)


def _laender() -> list:
    bahn = "https://www.bahn.de/angebot/regio/laender-tickets/"
    all_day = f"{_KIDS}, každý den 0:00–3:00 dalšího dne; i autobusy a MHD"
    berlin = _land(
        "Brandenburg-Berlin-Ticket", ("BB", "BE"), "36.50", 0, bahn + "brandenburg-berlin-ticket", local=True,
        beyond=("szczecin", "stetin", "kostrzyn", "slubice", "zasieki", "pasewalk", "jatznick", "ueckermunde",
                "neustrelitz", "waren muritz", "neubrandenburg", "lutherstadt wittenberg", "dessau", "hoyerswerda"),
        label="Berlín a Braniborsko, i do Štětína, Kostrzyna a Słubic",
        validity=f"cena za celou skupinu do 5 osob a až 3 děti 6–14 let, {_WEEKDAY_9}; i autobusy a MHD VBB")
    saxony = _land(
        "Niedersachsen-Ticket", ("NI", "HB", "HH"), 31, 9, bahn + "niedersachsen-ticket", weekday_from=None,
        local=True, beyond_trains_only=True,
        beyond=("munster westf", "munster hbf", "rheine", "minden westf", "herford", "bunde westf", "lohne westf",
                "hengelo", "oldenzaal", "coevorden", "eichenberg"),
        label="Dolní Sasko, Brémy a Hamburk, vlakem i do Münsteru a Hengela", validity=all_day)
    mv = {"beyond": ("hamburg", "hamburk", "buchen", "lubeck", "travemunde", "bad wilsnack", "szczecin", "stetin"),
          "label": "Meklenbursko-Přední Pomořansko, i do Hamburku, Lübecku a Štětína"}
    mv_url = "https://www.odeg.de/tarife-tickets/mecklenburg-vorpommern-ticket"
    return [
        _land("Baden-Württemberg-Ticket", ("BW",), 28, 9, bahn + "baden-wuerttemberg-ticket", weekday_from=None,
              local=True, beyond_trains_only=True,
              beyond=("wurzburg", "schnelldorf", "nordlingen", "neu ulm", "senden", "weissenhorn", "memmingen",
                      "lindau", "ludwigshafen", "germersheim", "schaffhausen", "kreuzlingen", "basel", "basilej",
                      # švýcarské zastávky německé trati Basel – Schaffhausen – Singen
                      "beringen bad bf", "beringerfeld", "neunkirch", "wilchingen hallau", "trasadingen",
                      "neuhausen bad bf", "herblingen", "thayngen"),
              label="Bádensko-Württembersko, i do Würzburgu, Lindau a Basileje", validity=all_day),
        *_changed(berlin, first=D("37.90")),
        *_changed(replace(berlin, name="Brandenburg-Berlin-Ticket Nacht", first=D(27), weekday_from=18,
                          weekend_from=18, until=7,
                          validity="cena za celou skupinu do 5 osob a až 3 děti 6–14 let, od 18:00 do 7:00; "
                                   "i autobusy a MHD VBB"), first=D(28)),
        _land("Mecklenburg-Vorpommern-Ticket (po–čt)", ("MV",), 26, 6, mv_url, days=(0, 1, 2, 3), **mv,
              validity=f"{_KIDS}, pondělí až čtvrtek od 9:00 do 3:00 dalšího dne; jen vlaky"),
        _land("Mecklenburg-Vorpommern-Ticket (pá–ne)", ("MV",), 28, 7, mv_url, days=(4, 5, 6), **mv,
              validity=f"{_KIDS}, v pátek od 9:00, v sobotu a neděli celý den, do 3:00 dalšího dne; jen vlaky"),
        saxony,
        replace(saxony, name="Niedersachsen-Ticket plus Groningen", group=(
                    (1, D(38)), (2, D("49.50")), (3, D(61)), (4, D("72.50")), (5, D(84))), first=D(38),
                extra=D("11.50"), beyond=(*saxony.beyond, "groningen", "bad nieuweschans", "winschoten"),
                transit=("NL",), label="Dolní Sasko, Brémy, Hamburk a vlakem do Groningenu",
                url="https://www.niedersachsentarif.de/fahrkarten/niedersachsen-ticket/"
                    "niedersachsen-ticket-plus-groningen/"),
        _land("Sachsen- / Sachsen-Anhalt- / Thüringen-Ticket", ("SN", "ST", "TH"), 37, 9, bahn + "sachsen-ticket",
              entries=("Bad Schandau",), label="Sasko, Sasko-Anhaltsko a Durynsko"),
        _land("Schleswig-Holstein-Ticket", ("SH", "HH", "MV"), 36, 6, bahn + "schleswig-holstein-ticket",
              since=_NEW_YEAR, label="Šlesvicko-Holštýnsko, Hamburk a Meklenbursko-Přední Pomořansko"),
    ]


def _city_and_state() -> list:
    """Denní jízdenky zemských tarifů NRW a Šlesvicka-Holštýnska (i autobusy a MHD)."""
    nrw_url = "https://infoportal.mobil.nrw/nrw-tarif/ticketinfos-im-detail.html"
    nrw = {"local": True, "weekday_from": None, "free_children": 0, "label": "celé Severní Porýní-Vestfálsko"}
    sh_url = "https://www.nah.sh/de/fahrkarten/sh-tarif/"
    sh = {"local": True, "free_children": 0, "until": 6, "label": "Šlesvicko-Holštýnsko a Hamburk"}
    single = _land("24hTicket NRW", ("NW",), "39.80", "39.80", nrw_url, hours=24, **nrw,
                   validity="za osobu, 24 hodin; regionální vlaky, autobusy a MHD")
    group = _land("24hTicket NRW 5 Personen", ("NW",), "59.80", 0, nrw_url, hours=24, **nrw,
                  validity="cena za skupinu do 5 osob jakéhokoli věku, 24 hodin; regionální vlaky, autobusy a MHD")
    one_way = _land("EinzelTicket NRW", ("NW",), "25.80", "25.80", nrw_url, hours=7, child=D("10.30"), max_people=9,
                    single=True, **nrw,
                    validity="za osobu (dítě 6–14 let levněji), jedna cesta; regionální vlaky, autobusy a MHD")
    eezy = _land("eezy.nrw – denní strop", ("NW",), "35.20", "35.20", "https://www.mobil.nrw/fahren/eezynrw.html",
                 hours=24, child=D("17.60"), **nrw,
                 validity="nejvyšší možná cena za osobu a 24 hodin při odbavení mobilem (check-in), kratší cesta "
                          "vyjde levněji; regionální vlaky, autobusy a MHD")
    return [
        *_changed(single, first=D("41.80"), extra=D("41.80")), *_changed(group, first=D("62.80")),
        *_changed(one_way, first=D("27.00"), extra=D("27.00"), child=D("12.20")),
        *_changed(eezy, first=D("36.70"), extra=D("36.70"), child=D("18.35")),
        _land("SH-Tarif Tageskarte Netz", ("SH", "HH"), "40.90", "40.90", sh_url, weekday_from=None, **sh,
              validity="za osobu, celý den do 6:00 dalšího dne; regionální vlaky, autobusy (ne na Syltu) a MHD"),
        _land("SH-Tarif Kleingruppenkarte Netz", ("SH", "HH"), "49.90", 0, sh_url, **sh,
              validity="cena za skupinu do 5 osob, ve všední dny od 9:00, do 6:00 dalšího dne; regionální vlaky, "
                       "autobusy (ne na Syltu) a MHD"),
    ]


def _routes() -> list:
    """Jízdenky na jednu cestu (a zpět) za pevnou cenu."""
    bahn = "https://www.bahn.de/angebot/regio/"
    per_person = f"za osobu (až 3 děti 6–14 let zdarma), {_WEEKDAY_9}"
    regio = {"not_carriers": (*_FERN, "odeg", "ostdeutsche eisenbahn"), "single": True, "max_people": 9,
             "label": "Sasko, Sasko-Anhaltsko a Durynsko", "except_": "Neplatí v ICE/IC/EC ani u ODEG",
             "url": bahn + "sachsen/regio120-ticket"}
    slm = {"laender": (), "between": (_SLM_BERLIN, _SLM_MV), "max_people": 9, "weekday_from": None, "hours": 48,
           "label": "Berlín a Braniborsko ↔ Meklenbursko-Přední Pomořansko",
           "url": bahn + "berlin-brandenburg/stadt-land-meer-ticket"}
    plus = slm | {"between": (_SLM_BERLIN, (*_SLM_MV, *_SLM_COAST)), "transit": ("PL",),
                  "url": bahn + "berlin-brandenburg/stadt-land-meer-ticket-plus"}
    one = "za osobu (až 3 děti 6–14 let zdarma), jedna cesta mezi oběma zeměmi do konce druhého dne"
    both = "za osobu (až 3 děti 6–14 let zdarma), cesta tam a do měsíce zpět"
    found = [
        _land("Regio120-Ticket", ("SN", "ST", "TH"), "24.50", "24.50", max_km=120, **regio,
              validity=f"{per_person}; jedna cesta do 120 km"),
        _land("Regio120plus-Ticket", ("SN", "ST", "TH"), "32.50", "32.50", **regio,
              validity=f"{per_person}; jedna cesta nad 120 km"),
        _land("Stadt-Land-Meer-Ticket", first=31, extra=31, **slm, single=True, validity=one),
        _land("Stadt-Land-Meer-Ticket (zpáteční)", first=47, extra=47, **slm, round_trip=True, validity=both),
        _land("Stadt-Land-Meer-Ticket PLUS", first=40, extra=40, **plus, single=True, validity=one),
        _land("Stadt-Land-Meer-Ticket PLUS (zpáteční)", first=61, extra=61, **plus, round_trip=True, validity=both),
        _land("Bayern-Hopper", ("BY",), "20.20", "20.20", "https://www.laenderbahn.com/alex/", max_km=50,
              single=True, max_people=9, holidays_of="DE", carriers=_DLB, label="Bavorsko",
              except_="Neplatí v ICE/IC/EC; ověřeno jen pro vlaky alex, oberpfalzbahn a vogtlandbahn",
              validity=f"{per_person}; jedna cesta do 50 km"),
    ]
    for land, name, page in (("ST", "Sachsen-Anhalt", "sachsen-anhalt"), ("TH", "Thüringen", "thueringen")):
        hopper = {"max_km": 50, "max_people": 9, "label": "Sasko-Anhaltsko" if land == "ST" else "Durynsko",
                  "url": f"{bahn}{page}/hopper-ticket-{page}"}
        found += [_land(f"Hopper-Ticket {name}", (land,), "8.80", "8.80", single=True, **hopper,
                        validity=f"{per_person}; jedna cesta do 50 km"),
                  _land(f"Hopper-Ticket {name} (zpáteční)", (land,), "13.80", "13.80", round_trip=True, **hopper,
                        validity=f"{per_person}; tam a zpět tentýž den, každým směrem do 50 km")]
    return found


def _czech_border() -> list:
    tdz = "https://www.laenderbahn.com/trilex/tickets/"
    bahn = "https://www.bahn.de/angebot/regio/bayern/"
    elbe = {"area": _VVO, "kraje": ("Ústecký kraj",), "laender": (), "categories": (), "not_categories": _LONG,
            "local": True, "weekday_from": None, "until": 4, "free_children": 0, "transit": ("CZ",),
            "label": "svaz VVO (Drážďany, Míšeň, Saské Švýcarsko) a celý Ústecký kraj",
            "except_": "Neplatí v EC a dalších dálkových vlacích"}
    found = []
    for name, eur, czk, czk27, extra, who in (
            ("Elbe-Labe-Ticket", "28.50", 420, 430, {"max_adults": 1, "max_children": 2, "max_people": 3},
             "1 dospělý a až 2 školáci do 15 let"),
            ("Elbe-Labe-Ticket rodinný", "40.50", 590, 610, {"max_adults": 2, "max_children": 4, "max_people": 6},
             "až 2 dospělí a 4 školáci do 15 let"),
            ("Elbe-Labe-Ticket skupinový", "59.50", 880, 920, {"max_people": 5}, "až 5 osob")):
        valid = f"{who}, celý den do 4:00 dalšího dne; regionální vlaky, autobusy a MHD"
        found.append(_land(name, first=eur, extra=0, start=("DE",), validity=valid + " (cena v Německu)",
                           url="https://www.vvo-online.de/doc/VVO-Broschuere-Boehmen-Elbe-Labe-Ticket.pdf",
                           **(elbe | extra)))
        found += _changed(_land(name.replace("Elbe-Labe-Ticket", "Jízdenka Labe-Elbe"), first=czk, extra=0,
                                start=("CZ",), currency="CZK", validity=valid + " (cena v Česku)",
                                url="https://www.vvo-online.de/cs/tarify-a-jizdenky/jizdenky/elbe-labe-129.cshtml",
                                **(elbe | extra)), first=D(czk27))
    egro = {"area": _EGRONET, "laender": (), "categories": (), "not_categories": (*_LONG, "R"), "local": True,
            "weekday_from": None, "transit": ("CZ",), "label": "Vogtland, Horní Franky, Krušnohoří a Karlovarsko",
            "url": "https://egronet.de/egronet-ticket/",
            "except_": "Neplatí v dálkových vlacích; v rychlících ČD ověřte"}
    prague = {"laender": (), "categories": (), "not_categories": tuple(c for c in _LONG if c != "EX"),
              "carriers": (*_DLB, "db regio", "cd", "ceske drahy"), "weekday_from": None, "max_people": 9,
              "transit": ("CZ",), "url": bahn + "prag-spezial",
              "except_": "Neplatí v ICE/IC/EC v Německu ani u RegioJetu"}
    for city, words, one, both in (("Mnichov", ("munchen", "muenchen", "mnichov"), 68, "121.50"),
                                   ("Řezno", ("regensburg", "rezno"), 52, 97)):
        rail = prague | {"between": (words, ("praha", "prag")), "label": f"{city} ↔ Praha přes Furth im Wald"}
        found += [_land(f"Prag-Spezial {city}", first=one, extra=one, single=True, **rail,
                        validity="za osobu (až 3 děti 6–14 let zdarma), jedna cesta 0:00–3:00 dalšího dne"),
                  _land(f"Prag-Spezial {city} (zpáteční)", first=both, extra=both, round_trip=True, hours=48, **rail,
                        validity="za osobu (až 3 děti 6–14 let zdarma), cesta tam a do 15 dnů zpět")]
    return [
        *found,
        _land("EgroNet-Ticket", first=33, extra=9, start=("DE",), **egro,
              validity=f"{_KIDS}, celý den do 3:00 dalšího dne; regionální vlaky, autobusy a MHD (cena v Německu)"),
        _land("EgroNet", first=200, extra=100, start=("CZ",), currency="CZK", **egro,
              validity=f"{_KIDS}, celý den do 3:00 dalšího dne; regionální vlaky, autobusy a MHD (cena v Česku)"),
        _land("Bayern-Böhmen-Ticket", ("BY",), 47, 16, bahn + "bayern-boehmen-ticket", holidays_of="DE",
              entries=("Plzeň hl.n.",), carriers=(*_DLB, "leo express"),
              categories=(), not_categories=tuple(c for c in _LONG if c != "LE"),
              beyond=("plzen", "domazlice", "holysov", "stod", "ceska kubice"), transit=("CZ",),
              label="Bavorsko a trať Furth im Wald – Plzeň",
              except_="Platí jen ve vlacích Die Länderbahn a v Česku Leo Express Bohemia"),
        _land("trilex-Tagesticket", first=35, extra=9, url=tdz, laender=(), entries=("Liberec",),
              carriers=("trilex", "dlb", "landerbahn", "laenderbahn"), transit=("CZ", "PL"),
              categories=(), not_categories=tuple(c for c in _LONG if c != "LE"),
              area=("dresden", "drazdany", "bischofswerda", "bautzen", "budysin", "lobau", "gorlitz", "zhorelec",
                    "zgorzelec", "zittau", "zitava", "liberec", "chrastava", "hradek nad nisou", "ebersbach",
                    "neugersdorf", "seifhennersdorf", "varnsdorf", "grossschonau", "radeberg", "wilthen"),
              label="tratě trilexu Drážďany – Görlitz / Zgorzelec a Drážďany – Žitava – Liberec",
              except_="Platí jen ve vlacích trilex"),
        _land("Touren-Ticket (vogtlandbahn)", first="14.50", extra=10, laender=(), weekday_from=8,
              url="https://www.laenderbahn.com/vogtlandbahn/tickets/",
              between=(_VVV, ("zwickau", "werdau", "greiz", "gera", "cheb", "kraslice", "sokolov")),
              carriers=(*_DLB, "gw train"), transit=("CZ",),
              categories=(), not_categories=tuple(c for c in _LONG if c != "LE"),
              label="tratě vogtlandbahn přes hranici svazu Vogtland",
              except_="Neplatí jen uvnitř svazu VVV nebo VMS ani mezi Mehltheuerem a Hofem",
              validity=f"{_KIDS}, ve všední dny od 8:00, o víkendu a svátcích celý den, do 3:00 dalšího dne"),
        _land("Bayerwald-Tagesticket", first=16, extra=16, laender=(), area=_BAYERWALD, local=True, weekday_from=8,
              until=0, holidays_of="DE", max_people=9, label="okresy Cham, Regen a Freyung-Grafenau",
              url="https://www.bayerwald-ticket.com/",
              except_="Neplatí mezi Gotteszellem a Plattlingem",
              validity="za osobu (až 3 děti do 14 let zdarma), ve všední dny od 8:00, o víkendu celý den; "
                       "regionální vlaky a autobusy"),
        _land("Bayerwald-Tagesticket +CZ", first=21, extra=21, laender=(), local=True, weekday_from=8,
              area=(*_BAYERWALD, "ceska kubice", "domazlice", "holysov", "kdyne", "svihov", "klatovy",
                    "janovice nad uhlavou", "nyrsko", "zelezna ruda", "volary", "cesky krumlov"),
              until=0, holidays_of="DE", max_people=9, transit=("CZ",),
              categories=(), not_categories=(*_LONG, "R"),
              label="Bavorský les a Pošumaví po Holýšov, Švihov a Český Krumlov",
              url="https://www.bayerwald-ticket.com/",
              except_="Neplatí mezi Gotteszellem a Plattlingem ani v dálkových vlacích",
              validity="za osobu (až 3 děti do 14 let zdarma), ve všední dny od 8:00, o víkendu celý den; "
                       "regionální vlaky a autobusy"),
    ]


def _other_borders() -> list:
    usedom = _land("Usedom-Ticket", first=24, extra=5, laender=(), local=True, weekday_from=None, until=0,
                   area=("swinoujscie", "ahlbeck", "heringsdorf", "bansin", "uckeritz", "koserow", "zempin",
                         "zinnowitz", "trassenheide", "karlshagen", "peenemunde", "wolgast", "zussow", "lubmin"),
                   transit=("PL",), label="ostrov Usedom, Świnoujście, Wolgast a Züssow",
                   url="https://www.dbregio-mecklenburg-vorpommern.de/db-regio-mv/tickets-und-tarife/usedom-ticket",
                   validity=f"{_KIDS}, celý den do půlnoci; vlaky RB23 a RB24 a autobusy UBB")
    wroclaw = _land("Dresden-Wrocław-Spezial (zpáteční)", first=54, extra=0, laender=(), round_trip=True,
                    group=((1, D(54)), (2, D(101)), (3, D(129)), (4, D(138)), (5, D(146))), free_children=2,
                    between=(("dresden", "drazdany"), ("wroclaw", "vratislav")), start=("DE",), transit=("PL",),
                    categories=(), not_categories=_LONG, weekday_from=None,
                    carriers=("trilex", "dlb", "landerbahn", "laenderbahn", "kd", "koleje dolnoslaskie"),
                    label="Drážďany ↔ Vratislav", except_="Platí jen ve vlacích trilex a Koleje Dolnośląskie",
                    url="https://www.laenderbahn.com/trilex/tickets/",
                    validity="cesta tam i zpět, 1–5 osob a až 2 děti 6–14 let zdarma, začátek v Německu")
    brb = _land("Guten Tag Ticket (BRB)", ("BY",), 32, 12, "https://www.brb.de/de/tickets/guten-tag-ticket",
                carriers=("brb", "bayerische regiobahn"), holidays_of="DE", beyond=("salzburg", "kufstein"),
                transit=("AT",), label="všechny tratě Bayerische Regiobahn", except_="Platí jen ve vlacích BRB")
    return [*_changed(usedom, first=D(25)), wroclaw, brb, *_bodensee(), *_upper_rhine(), _luxembourg()]


def _bodensee() -> list:
    base = {"laender": (), "local": True, "weekday_from": None, "until": 0, "free_children": 0,
            "transit": ("AT", "CH", "LI"), "since": dt.date(2026, 12, 13), "url": "https://www.bodensee-ticket.com/preise/",
            "except_": "V Německu neplatí v ICE/IC/EC"}
    from .geo import _REGIO_AT, _REGIO_DE

    base["categories"] = tuple(sorted({*_REGIO_AT, *_REGIO_DE, "IR", "RE", "SN"}))
    vorarlberg = {"country": "AT", "states": ("V",), "transit": ("DE", "CH", "LI")}
    found = []
    for zone, words, east, price, group in (
            ("Ost", _BODENSEE_OST, True, 29, 58), ("West", _BODENSEE_WEST, False, 29, 58),
            ("Ost + West", (*_BODENSEE_OST, *_BODENSEE_WEST), True, 34, 58),
            ("Ost + West + Süd", (*_BODENSEE_OST, *_BODENSEE_WEST, *_BODENSEE_SUED), True, 48, 90)):
        # Vorarlbersko určí spolková země, ostatní stanice slova
        where = {"beyond": words} if east else {"area": words}
        label = f"Bodamské jezero, zóna {zone}" + (" (i celé Vorarlbersko a Lichtenštejnsko)" if east else "")
        for name, first, extra, more, who in (
                (f"Bodensee Ticket {zone}", price, price, {"child": D(price) / 2, "max_people": 9},
                 "za osobu, děti 6–15 let polovinu"),
                (f"Bodensee Ticket {zone} Kleingruppe", group, 0,
                 {"max_adults": 2, "max_children": 4, "max_people": 6}, "1–2 dospělí a až 4 děti")):
            ticket = _land(name, first=first, extra=extra, label=label, **(base | where | more),
                           validity=f"{who}, celý den; vlaky, autobusy a lodě v zakoupených zónách")
            found.append(replace(ticket, **vorarlberg) if east else ticket)
    return found


def _upper_rhine() -> list:
    """Trojmezí u Basileje, Ortenau se Štrasburkem a Alsasko."""
    from .geo import _REGIO_DE

    trains = (*_REGIO_DE, "TER", "FLUO", "SWE")
    base = {"laender": (), "categories": trains, "local": True, "weekday_from": None, "hours": 24, "max_people": 9}
    rhine = base | {"transit": ("CH", "FR"), "free_children": 2, "except_": "Neplatí v ICE/IC/EC/TGV"}
    found = []
    for name, words, label, eur, eur27, chf in (
            ("Ticket triregio", _TRIREGIO, "okres Lörrach, Basilej a okolí, Saint-Louis a Mylhúzy",
             "22.30", "27.90", "26.50"),
            ("Ticket triregio mini", _TRIREGIO_MINI, "Lörrach, Weil, Rheinfelden, Basilej, Saint-Louis a Sierentz",
             "10.70", "13.40", "12.70")):
        valid = "za osobu (až 2 děti do 14 let zdarma), 24 hodin; regionální vlaky, tramvaje a autobusy"
        found += _changed(_land(name, first=eur, extra=eur, start=("DE",), label=label, area=words, **rhine,
                                validity=valid + " (cena v Německu)", url="https://rvl-online.de/tickets/ticket-triregio/"),
                          first=D(eur27), extra=D(eur27))
        found.append(_land(name, first=chf, extra=chf, start=("CH", "FR"), currency="CHF", label=label, area=words,
                           **rhine, validity=valid + " (cena ve Švýcarsku)",
                           url="https://www.tnw.ch/tickets-preise/grenzueberschreitende-angebote/angebote-ch-d-f"))
    ortenau = base | {"transit": ("FR",), "free_children": 0, "max_people": 2, "except_": "Neplatí v ICE/IC/EC/TGV",
                      "url": "https://www.ortenaulinie.de/"}
    valid = "1 nebo 2 osoby, 24 hodin; regionální vlaky, autobusy a tramvaje (ceník 2026)"
    found += [
        _land("Europass", first=11, extra="5.60", area=_ORTENAU, label="Ortenau a Štrasburk", validity=valid, **ortenau),
        _land("Europass Mini", first="7.80", extra=5, area=("kehl", "strasbourg", "strasburk"),
              label="Kehl a Štrasburk", validity=valid, **ortenau)]
    for area, label, solo, group in (((*_BAS_RHIN, *_HAUT_RHIN), "celé Alsasko", 43, 45),
                                     (_BAS_RHIN, "Bas-Rhin (severní Alsasko)", "26.50", 28),
                                     (_HAUT_RHIN, "Haut-Rhin (jižní Alsasko)", "26.50", 28)):
        france = base | {"free_children": 0, "holidays_of": "FR", "area": area, "label": label,
                         "except_": "Neplatí v TGV/ICE", "url": "https://www.fluo.grandest.fr/tarifs"}
        found += [
            replace(_land("Alsa+ 24h", first=solo, extra=solo, **france,
                          validity="za osobu, 24 hodin; vlaky TER, autobusy a MHD"), country="FR"),
            replace(_land("Alsa+ Groupe Journée", first=group, extra=0,
                          **(france | {"hours": None, "until": 0, "min_people": 2, "max_people": 5,
                                       "weekend_only": True}),
                          validity="cena za skupinu 2–5 osob, jen o víkendu a svátcích celý den; vlaky TER, "
                                   "autobusy a MHD"), country="FR")]
    return found


def _luxembourg():
    return replace(
        _land("Veřejná doprava v Lucembursku", first=0, extra=0, laender=(), categories=(), local=True,
              not_categories=("TGV", "ICE", "EC"), weekday_from=None, free_children=0, max_people=99,
              label="celé Lucembursko", except_="Neplatí v 1. třídě a za hranicí",
              url="https://www.mobiliteit.lu/de/fahrpreise-und-praktische-infos/grenzgaenger/",
              validity="zdarma pro každého – vlaky ve 2. třídě, autobusy a tramvaje"), country="LU")
