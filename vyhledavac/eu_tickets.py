"""Evropský katalog slev, síťových jízdenek, slevových karet a bezplatné dopravy.

Načítá strukturovanou databázi ``data/eu_tickets.json.gz`` (602 jízdenek a slev
z 31 evropských zemí) a plní dvě role:

1. **Přímé levnější varianty spojů** (``priced_alternatives`` a ``best_round_trip``):
   jednodenní, 24h, víkendové, skupinové, rodinné, přeshraniční, cenově stropované
   a bezplatné jízdenky, které lze použít přímo na nalezené spoje bez placené
   slevové karty — zapojené do ``RegionalPassHack`` a ``round_trip``.
2. **Kontextové tipy a katalog slev** (``match_offers`` a ``search_catalog``):
   všechny relevantní slevy na trase včetně procentuálních skupinových/akčních
   slev, slevových karet (s výpočtem návratnosti oproti ceně spoje), vícedenních
   jízdenek, cenových stropů a předplatných — pro Web UI, CLI i MCP.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import geo
from .models import ACCESS_MODES, DiscountCard, Journey, Leg, Mode, Passenger, SearchQuery
from .money import get_converter
from .normalize import normalize

log = logging.getLogger(__name__)

_DATA_FILE = Path(__file__).resolve().parent / "data" / "eu_tickets.json.gz"

#: Převod ISO 3166-2 kódů na české kraje používané v ``stations.rail_place``.
_CZ_ISO_TO_KRAJ: dict[str, str] = {
    "CZ-10": "Hlavní město Praha",
    "CZ-20": "Středočeský kraj",
    "CZ-31": "Jihočeský kraj",
    "CZ-32": "Plzeňský kraj",
    "CZ-41": "Karlovarský kraj",
    "CZ-42": "Ústecký kraj",
    "CZ-51": "Liberecký kraj",
    "CZ-52": "Královéhradecký kraj",
    "CZ-53": "Pardubický kraj",
    "CZ-63": "Kraj Vysočina",
    "CZ-64": "Jihomoravský kraj",
    "CZ-71": "Olomoucký kraj",
    "CZ-72": "Zlínský kraj",
    "CZ-80": "Moravskoslezský kraj",
}

#: Převod ISO 3166-2 kódů na rakouské spolkové země v ``geo.AT_STATES``.
_AT_ISO_TO_STATE: dict[str, str] = {
    "AT-1": "B",
    "AT-2": "K",
    "AT-3": "N",
    "AT-4": "O",
    "AT-5": "S",
    "AT-6": "ST",
    "AT-7": "T",
    "AT-8": "V",
    "AT-9": "W",
}

#: Kolik regionů v ``regions_iso`` už prakticky znamená celostátní platnost.
_NATIONAL_REGION_MIN: dict[str, int] = {
    "CZ": 12,
    "DE": 14,
    "AT": 8,
    "SK": 7,
    "PL": 12,
    "HU": 16,
    "CH": 20,
    "GB": 3,
    "SE": 15,
    "NO": 9,
    "ES": 12,
    "PT": 14,
    "GR": 10,
    "FI": 12,
    "DK": 4,
    "IE": 3,
    "RO": 20,
    "FR": 10,
}

_WEEKDAY_MAP = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}

#: České názvy typů jízdenek pro UI, CLI a MCP.
TYPE_LABELS: dict[str, str] = {
    "free_travel": "Zdarma",
    "day_network": "Denní síťová",
    "hours_network": "24h / hodinová",
    "cross_border": "Přeshraniční",
    "group": "Skupinová",
    "family": "Rodinná",
    "weekend": "Víkendová",
    "fixed_fare": "Akční / pevná cena",
    "price_cap": "Cenový strop",
    "discount_card": "Slevová karta",
    "multi_day": "Vícedenní",
    "week": "Týdenní",
    "subscription": "Předplatné",
}

#: České názvy zemí pro přehled katalogu.
COUNTRY_NAMES: dict[str, str] = {
    "AT": "Rakousko",
    "BA": "Bosna a Hercegovina",
    "BE": "Belgie",
    "BG": "Bulharsko",
    "CH": "Švýcarsko",
    "CZ": "Česko",
    "DE": "Německo",
    "DK": "Dánsko",
    "EE": "Estonsko",
    "ES": "Španělsko",
    "FI": "Finsko",
    "FR": "Francie",
    "GB": "Velká Británie",
    "GR": "Řecko",
    "HR": "Chorvatsko",
    "HU": "Maďarsko",
    "IE": "Irsko",
    "IS": "Island",
    "IT": "Itálie",
    "LI": "Lichtenštejnsko",
    "LT": "Litva",
    "LU": "Lucembursko",
    "MD": "Moldavsko",
    "ME": "Černá Hora",
    "MK": "Severní Makedonie",
    "NL": "Nizozemsko",
    "NO": "Norsko",
    "PL": "Polsko",
    "PT": "Portugalsko",
    "RO": "Rumunsko",
    "RS": "Srbsko",
    "SE": "Švédsko",
    "SI": "Slovinsko",
    "SK": "Slovensko",
    "TR": "Turecko",
    "UA": "Ukrajina",
}

#: Jednotky měn pro čitelný výpis.
CURRENCY_UNITS: dict[str, str] = {
    "CZK": "Kč",
    "EUR": "€",
    "GBP": "£",
    "PLN": "zł",
    "HUF": "Ft",
    "CHF": "CHF",
    "SEK": "kr",
    "NOK": "kr",
    "DKK": "kr",
    "RON": "lei",
    "RSD": "RSD",
    "BAM": "KM",
    "UAH": "₴",
    "MDL": "MDL",
    "MKD": "MKD",
    "TRY": "₺",
    "ISK": "ISK",
}

#: Přípony stanic, které odstraňujeme při hledání názvu města z ``area.places``.
_STATION_SUFFIX_RE = re.compile(
    r"\b(?:hl n|hl st|hbf|hb|hauptbahnhof|glowny|glowna|centralna|centralny|central|"
    r"centraal|stazione|keleti|nyugati|deli|kelenfold|aut nadr|busbahnhof|bahnhof|bf|"
    r"airport|letiste|flughafen|lotnisko|sbb|station|st|c|nord|sud|ost|west|ob bf|mesto)\b"
)

#: Druhy požadovaného dokladu/aplikace, které nevyžadují placenou slevovou kartu.
_FREE_REQUIREMENT_RE = re.compile(
    r"(?:prukaz totoznosti|obcansky|op/pas|pas\b|doklad totoznosti|aplikac|app\b|appen|"
    r"fairtiq|imka|mka|litacka|bezkontaktn|contactless|oyster|platebni kart|bezplatn|"
    r"dsb plus|mobil|check in|eezy|sl kort|resekort|rejsekort|hsl|ruter|entur|vy app|"
    r"muj vlak|idzk|ids jmk|pid|leap card|ilink|barik|karta tsc)",
    re.IGNORECASE,
)

#: Klíčová slova placených slevových karet / předplatných v ``card_required``.
_PAID_CARD_RE = re.compile(
    r"(?:bahncard|vorteilscard|halbtax|ga\b|generalabonnement|in karta|railcard|"
    r"carte avantage|tarjeta dorada|klimaticket|deutschlandticket|zssk vlakova karta|"
    r"zssk konto|regiokarta|trenplus|srb plus|bildungsabo|abonnem|predplatn|juniorkarte|"
    r"seniorenkarte|studentenkarte|isic|eyca)",
    re.IGNORECASE,
)

#: Karty z ``card_required``, které si uživatel umí v programu zaškrtnout – s nimi
#: se zvýhodněná jízdenka (Bodensee Ticket pro držitele Vorteilscard) nabídne rovnou.
_CARD_WORDS: tuple[tuple[str, tuple[DiscountCard, ...]], ...] = (
    ("klimaticket", (DiscountCard.AT_KLIMATICKET,)),
    ("deutschlandticket", (DiscountCard.DE_DEUTSCHLANDTICKET,)),
    ("vorteilscard", (DiscountCard.AT_VORTEILSCARD,)),
    ("bahncard", (DiscountCard.DE_BAHNCARD_25, DiscountCard.DE_BAHNCARD_50)),
    ("isic", (DiscountCard.ISIC,)),
)

#: Jízdenky, které platí v celých krajích (mimo CZ/DE/AT, kde to pozná
#: ``_build_ticket``): začátek ``id`` -> kraje, ``None`` = všechny z ``regions_iso``.
#: U ostatních je kraj jen obal oblasti (West Yorkshire ≠ Anglie) a platí výčet míst.
_WHOLE_REGIONS: dict[str, tuple[str, ...] | None] = {
    "hu-varmegye24-": None, "hu-bkk-": None, "sk-idsbk-24h-sietovy": ("SK-BL",), "sk-idsvychod-": None,
    "pl-wbs-24h": None, "pl-kml-mbz-": None, "pl-pomorskie-": None,
    "ch-zvv-24h-alle": None, "ch-zvv-9uhr": None, "ch-tnw-": ("CH-BS", "CH-BL"), "ch-ostwind-": None,
    "ch-unireso-": None, "ch-mobilis-": None, "ch-awelle-": ("CH-AG",), "ch-tvzg-": None,
    "gb-eng-national-bus-fare-cap": None, "gb-nir-translink-family-friends": None,
    "gb-nir-translink-sunday-day-tracker": None, "gb-nir-translink-ilink-z4": None,
    "dk-midttrafik-dagsbillet-midtjylland": None, "dk-dot-city-pass-xlarge": None,
    "se-skanetrafiken-turistbiljett": None, "se-ab-sl-": None, "se-c-ul-": None, "se-d-sormland-": None,
    "se-e-ostgota-": None, "se-f-jlt-24h": None, "se-h-kalmar-": None, "se-i-gotland-": None,
    "se-k-blekinge-24h": None, "se-o-vasttrafik-": None, "se-s-varmland-": None, "se-t-orebro-": None,
    "se-u-vl-24h": None, "se-x-xtrafik-": None, "se-y-dintur-": None,
    "no-ostfold-24h": None, "no-akt-24h-agder": None, "no-kolumbus-24h-rogaland": None,
    "no-skyss-24h-vestland": None, "no-fram-24h-3plus": None,
}

#: Samy o sobě cestu za uvedenou cenu nezaplatí: příplatky k jiné jízdence, výhody
#: k předplatnému či registraci a kontingentní jízdenky, u kterých známe jen cenu „od“.
_NOT_ALONE = frozenset({
    "gb-nr-plusbus", "de-fr-ticketplus-alsace-single", "de-fr-ticketplus-alsace-gruppe",
    "se-o-vasttrafik-res-4-betala-for-1", "es-renfe-cercanias-asturias-cantabria-gratis",
    "ch-sbb-spartageskarte-voll", "ch-sbb-spartageskarte-halbtax",
})

#: Zdarma jen v těchto věkových skupinách (v katalogu je to jen slovy).
_FREE_AGES = {
    "cz-idsjmk-free-brno-70plus": lambda age: age >= 70 or age < 10,
    "ee-maakonnaliinid-tasuta": lambda age: age >= 63 or age <= 19,
}

#: Nejdelší cesta v tarifních km.
_MAX_KM = {"de-st-th-hopper-ow": 50, "de-st-th-hopper-rt": 50, "de-sn-st-th-regio120": 120}

#: Platí jen v jedné (zvolené) zóně – cesta mezi dvěma jmenovanými městy v ní není.
_SINGLE_ZONE_RE = re.compile(r"\b1 (?:zvolena|zona)\b|\bzvolena zona\b|\bmala zona\b")

#: Obecně popsaní autobusoví dopravci („Regionální autobusy IDS JMK“) – stačí autobus v oblasti.
_ANY_BUS_RE = re.compile(r"autobus|dopravc|dopravci|volan")

#: Aliasy dopravců pro sjednocení ``operators_ok`` / ``operators_not`` s ``Leg.carrier``.
_OPERATOR_ALIASES: dict[str, tuple[str, ...]] = {
    "ceske drahy": ("cd", "ceske drahy"),
    "cd": ("cd", "ceske drahy"),
    "obb": ("obb", "oebb", "osterreichische bundesbahnen"),
    "oebb": ("obb", "oebb"),
    "db regio": ("db", "db regio", "deutsche bahn", "s bahn"),
    "db fernverkehr": ("db fernverkehr",),
    "mav": ("mav", "mav start", "mav szemelyszallitasi"),
    "volan": ("volan", "volanbusz", "helykozi busz"),
    "gysev": ("gysev", "raaberbahn"),
    "zssk": ("zssk", "zeleznicna spolocnost slovensko"),
    "polregio": ("polregio", "reg", "przewozy regionalne"),
    "pkp intercity": ("pkp", "pkp ic", "pkp intercity"),
    "koleje dolnoslaskie": ("kd", "koleje dolnoslaskie"),
    "koleje malopolskie": ("kml", "koleje malopolskie"),
    "koleje slaskie": ("ks", "koleje slaskie"),
    "koleje wielkopolskie": ("kw", "koleje wielkopolskie"),
    "koleje mazowieckie": ("km", "koleje mazowieckie"),
    "sbb": ("sbb", "cff", "ffs"),
    "bls": ("bls",),
    "sob": ("sob",),
    "thurbo": ("thurbo",),
    "renfe": ("renfe",),
    "sncf": ("sncf", "ter", "ouigo", "tgv"),
    "dsb": ("dsb",),
    "sj": ("sj",),
    "vy": ("vy", "nsb"),
    "vr": ("vr",),
    "cp": ("cp", "comboios"),
    "cfr": ("cfr", "cfr calatori"),
    "bdz": ("bdz",),
    "srbijavoz": ("srbijavoz", "sv"),
    "westbahn": ("westbahn", "wb"),
    "die landerbahn": ("dlb", "landerbahn", "laenderbahn", "alex", "trilex", "vogtlandbahn", "waldbahn", "oberpfalzbahn"),
    "odeg": ("odeg", "ostdeutsche eisenbahn"),
    "gw train": ("gw", "gw train", "gwtr"),
    "arriva": ("arriva",),
    "regiojet": ("regiojet", "rgj", "rj"),
    "leo express": ("leo express", "le"),
    "national rail": ("national rail", "scotrail", "lner", "gwr", "avanti", "northern", "transpennine", "crosscountry", "southeastern", "southern", "thameslink", "greater anglia", "east midlands", "south western", "tfw", "chiltern", "c2c"),
    "irish rail": ("irish rail", "iarnrod eireann", "dart"),
    # Regionální dopravní svazy (Verbünde / IDS) – v jejich tarifu jezdí regionální vlaky národního dopravce
    "rmv": ("rmv", "db", "db regio", "deutsche bahn", "hlb", "vias"),
    "nvv": ("nvv", "db", "db regio", "deutsche bahn", "cantus", "hlb"),
    "vrn": ("vrn", "db", "db regio", "deutsche bahn"),
    "vbb": ("vbb", "db", "db regio", "deutsche bahn", "odeg", "neb"),
    "mvv": ("mvv", "db", "db regio", "deutsche bahn", "brb"),
    "hvv": ("hvv", "db", "db regio", "deutsche bahn", "metronom", "erixx", "akn"),
    "vrr": ("vrr", "db", "db regio", "deutsche bahn", "national express", "eurobahn", "vias"),
    "vrs": ("vrs", "db", "db regio", "deutsche bahn", "national express"),
    "vgn": ("vgn", "db", "db regio", "deutsche bahn", "agilis"),
    "vvs": ("vvs", "db", "db regio", "deutsche bahn", "arverio", "swe"),
    "kvv": ("kvv", "db", "db regio", "deutsche bahn", "avg"),
    "vvo": ("vvo", "db", "db regio", "deutsche bahn", "trilex", "mrb"),
    "mdv": ("mdv", "db", "db regio", "deutsche bahn", "abellio", "mrb"),
    "vmt": ("vmt", "db", "db regio", "deutsche bahn", "abellio", "erb"),
    "vbn": ("vbn", "db", "db regio", "deutsche bahn", "nordwestbahn", "metronom"),
    "gvh": ("gvh", "db", "db regio", "deutsche bahn", "metronom", "erixx", "transdev"),
    "bwegt": ("bwegt", "db", "db regio", "deutsche bahn", "arverio", "swe"),
    "nah sh": ("nah sh", "db", "db regio", "deutsche bahn", "erixx", "nordbahn", "akn"),
    "vor": ("vor", "obb", "oebb", "raaberbahn", "gysev"),
    "ooevv": ("ooevv", "obb", "oebb"),
    "vvt": ("vvt", "obb", "oebb"),
    "vvv": ("vvv", "obb", "oebb"),
    "svv": ("svv", "obb", "oebb"),
    "verbund linie": ("verbund linie", "obb", "oebb", "gkb"),
    "karntner linien": ("karntner linien", "obb", "oebb"),
    "pid": ("pid", "cd", "ceske drahy", "arriva", "kzc"),
    "ids jmk": ("ids jmk", "cd", "ceske drahy", "arriva"),
    "idpk": ("idpk", "cd", "ceske drahy", "arriva", "gw train"),
    "idol": ("idol", "cd", "ceske drahy", "arriva", "trilex", "dlb"),
    "iredo": ("iredo", "cd", "ceske drahy", "arriva", "leo express tenders"),
    "odis": ("odis", "cd", "ceske drahy", "regiojet"),
    "duk": ("duk", "cd", "ceske drahy", "arriva", "regiojet uk", "dlb"),
    "idzk": ("idzk", "cd", "ceske drahy", "arriva"),
    "idok": ("idok", "cd", "ceske drahy"),
    "zvv": ("zvv", "sbb", "cff", "ffs", "thurbo", "sob"),
}

#: Typy jízdenek způsobilé pro přímé nahrazení jednotlivého spoje v ``RegionalPassHack``.
_DIRECT_TYPES = frozenset({
    "day_network", "hours_network", "weekend", "group", "family",
    "cross_border", "free_travel", "price_cap", "fixed_fare",
})


def _dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


def _parse_date(val: str | None) -> dt.date | None:
    if not val:
        return None
    try:
        return dt.date.fromisoformat(val[:10])
    except ValueError:
        return None


def _parse_hhmm(val: str | None) -> tuple[int, int] | None:
    if not val:
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})", val)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _place_tokens(places: Sequence[str]) -> tuple[str, ...]:
    """Vytáhne normalizované tvary stanic a jejich městských jader bez ztráty rozlišovačů."""
    tokens: set[str] = set()
    for raw in places:
        n = normalize(raw)
        if len(n) >= 3:
            tokens.add(n)
        # Odstraníme jen obecné přípony nádraží, NE rozlišovače v závorce jako (Oder) / (Main) / (Saale)
        base = _STATION_SUFFIX_RE.sub(" ", n)
        base = re.sub(r"\s+", " ", base).strip()
        if len(base) >= 4:
            tokens.add(base)
        # Část před čárkou („Telč, náměstí“ -> „telc“)
        if "," in raw:
            head = normalize(raw.split(",", 1)[0])
            if len(head) >= 4:
                tokens.add(head)
    return tuple(sorted(tokens, key=len, reverse=True))


def _operator_tokens(names: Sequence[str]) -> tuple[str, ...]:
    out: set[str] = set()
    for raw in names:
        n = normalize(raw)
        if not n:
            continue
        out.add(n)
        padded = f" {n} "
        for key, aliases in _OPERATOR_ALIASES.items():
            if f" {key} " in padded:
                out.update(aliases)
    return tuple(sorted(out))


def _category_tokens(cats: Sequence[str]) -> tuple[str, ...]:
    out: set[str] = set()
    for raw in cats:
        # Vyčistíme poznámky v závorce „EC (v DE)“, „ICE/IC/EC/RJ v DE“
        cleaned = re.sub(r"\([^)]*\)", " ", raw or "")
        for part in re.split(r"[/,;|\s]+", cleaned):
            p = part.strip().upper()
            if not p or p in ("V", "DE", "AT", "CH", "CZ", "PL", "LI", "A", "PRO", "VLAKY", "JEN"):
                continue
            if len(p) <= 10:
                out.add(p)
    return tuple(sorted(out))


def _fmt_price(amount: Decimal, currency: str) -> str:
    unit = CURRENCY_UNITS.get(currency, currency)
    if amount == 0:
        return "Zdarma"
    if currency in ("CZK", "HUF", "RSD", "ISK", "MKD"):
        return f"{int(amount.quantize(Decimal('1'))):,} {unit}".replace(",", " ")
    s = f"{amount:.2f}".replace(".", ",")
    if s.endswith(",00"):
        s = s[:-3]
    if unit in ("£",):
        return f"{unit}{s}"
    return f"{s} {unit}"


@dataclass(frozen=True)
class EuTicket:
    """Jedna položka evropského katalogu jízdenek a slev."""

    id: str
    name: str
    country: str
    issuer: str
    type: str
    currency: str
    price_model: str
    first: Decimal | None
    extra_person: Decimal | None
    by_people: tuple[tuple[int, Decimal], ...]
    child: Decimal | None
    price_note: str
    price_changes: tuple[dict[str, Any], ...]
    min_people: int
    max_people: int
    max_adults: int | None
    adult_from_age: int | None
    free_children: int
    free_children_age_to: int | None
    free_under_age: int | None
    people_note: str
    foreigners: bool | None
    age_from: int | None
    age_to: int | None
    card_required: str | None
    eligibility_note: str
    validity_kind: str | None
    hours: float | None
    days_of_week: tuple[int, ...]
    weekday_from: tuple[int, int] | None
    weekend_from: tuple[int, int] | None
    ends: tuple[int, int] | None
    ends_next_day: bool
    ends_before_day_off: tuple[int, int] | None
    holidays_as_weekend: bool
    season_from: dt.date | None
    season_to: dt.date | None
    validity_note: str
    regions_iso: tuple[str, ...]
    area_description: str
    places: tuple[str, ...]
    place_tokens: tuple[str, ...]
    outside_place_tokens: tuple[str, ...]
    excluded_text: tuple[str, ...]
    cz_kraje: frozenset[str]
    de_laender: frozenset[str]
    at_states: frozenset[str]
    countries_covered: frozenset[str]
    is_national: bool
    operators_ok: tuple[str, ...]
    operators_not: tuple[str, ...]
    categories_ok: tuple[str, ...]
    categories_not: tuple[str, ...]
    all_trains_ok: bool
    regional_bus: bool
    city_transport: bool
    any_bus: bool
    iso_regions: frozenset[str]
    single_zone: bool
    cards: frozenset[DiscountCard]
    surcharges: str
    discount_percent: Decimal | None
    discount_applies_to: str
    is_subscription: bool
    min_months: int | None
    cancel_rule: str
    url: str
    confidence: str
    needs_paid_card: bool
    search_blob: str

    # ---- ceny ----------------------------------------------------------------
    def _effective_prices(self, day: dt.date | None) -> tuple[Decimal | None, Decimal | None, Decimal | None, tuple[tuple[int, Decimal], ...]]:
        """Aplikuje plánované změny cen (``price_changes``) k datu ``day``."""
        first, extra, child, by_p = self.first, self.extra_person, self.child, self.by_people
        if day is None or not self.price_changes:
            return first, extra, child, by_p
        for ch in sorted(self.price_changes, key=lambda c: c.get("from") or ""):
            start = _parse_date(ch.get("from"))
            if start is not None and day >= start:
                if ch.get("first") is not None:
                    first = _dec(ch["first"])
                if ch.get("extra_person") is not None:
                    extra = _dec(ch["extra_person"])
                if ch.get("child") is not None:
                    child = _dec(ch["child"])
                if isinstance(ch.get("by_people"), dict):
                    by_p = tuple(sorted((int(k), _dec(v)) for k, v in ch["by_people"].items() if _dec(v) is not None))
        return first, extra, child, by_p

    def eligible_passengers(self, passengers: Sequence[Passenger]) -> bool:
        """Sedí skupina věkem a pravidly pro cizince?"""
        if self.foreigners is False:
            return False
        if not passengers:
            return False
        if self.id in _FREE_AGES and not all(_FREE_AGES[self.id](p.age) for p in passengers):
            return False
        if self.age_from is not None or self.age_to is not None:
            for p in passengers:
                if self.age_from is not None and p.age < self.age_from:
                    return False
                if self.age_to is not None and p.age > self.age_to:
                    return False
        elif self.type == "discount_card":
            # U karet pro mladé bez vyplněného age_to v JSONu (např. Renfe Joven)
            # nenabízet cestujícím 30+.
            n = normalize(self.name)
            if any(w in n.split() for w in ("joven", "jugend", "junior", "youth", "mladez")):
                if any(p.age >= 30 for p in passengers):
                    return False
        return True

    def price_for(self, passengers: Sequence[Passenger], when: dt.datetime | None = None) -> Decimal | None:
        """Cena v ``self.currency`` za skupinu; ``None`` = nejde spočítat nebo nesedí."""
        if not self.eligible_passengers(passengers):
            return None
        day = when.date() if when is not None else None
        first, extra, child_price, by_p = self._effective_prices(day)
        if self.price_model == "free":
            return Decimal(0)
        if self.price_model == "discount" or (first is None and not by_p):
            return None

        free_age = self.free_under_age if self.free_under_age is not None else 6
        adult_age = self.adult_from_age if self.adult_from_age is not None else 15
        child_age_max = self.free_children_age_to if self.free_children_age_to is not None else (adult_age - 1)

        # Děti pod prahem jedou zdarma (u jízdenky určené přímo dětem se nevylučují)
        if self.age_to is not None and self.age_to < free_age:
            paying_ages = [p.age for p in passengers]
        else:
            paying_ages = [p.age for p in passengers if p.age >= free_age]
        if not paying_ages:
            return Decimal(0) if passengers else None

        children = sum(1 for a in paying_ages if a <= child_age_max)
        adults = len(paying_ages) - children

        if self.price_model == "by_group_size" or by_p:
            eff = list(paying_ages)
            if self.free_children and children and len(eff) > 1:
                free_n = min(children, self.free_children, len(eff) - 1)
                eff = eff[free_n:]
            if not (self.min_people <= len(eff) <= max(self.max_people, len(by_p))):
                return None
            return dict(by_p).get(len(eff))

        if first is None:
            return None

        if self.price_model == "flat_group":
            if self.max_adults is not None and adults > self.max_adults:
                return None
            if self.type == "family" and self.max_adults is not None and adults == 0:
                return None
            if not (self.min_people <= len(paying_ages) <= max(self.max_people, 1)):
                return None
            return first

        # per_person (buď jednotná za osobu, nebo first + extra_person*(n-1))
        if extra is not None and extra != first:
            eff_n = len(paying_ages)
            if self.free_children and children and eff_n > 1:
                eff_n -= min(children, self.free_children, eff_n - 1)
            if not (self.min_people <= eff_n <= max(self.max_people, 1)):
                return None
            return first + extra * (eff_n - 1)

        # Standardní cena za osobu (koupí se 1 jízdenka pro každého cestujícího)
        if self.min_people > 1 and len(paying_ages) < self.min_people:
            return None
        if self.free_children and children and adults >= 1:
            free_n = min(children, self.free_children * adults)
            children -= free_n
        if child_price is not None:
            return first * adults + child_price * children
        return first * (adults + children)

    # ---- časová platnost -----------------------------------------------------
    def _is_day_off(self, day: dt.date) -> bool:
        if day.weekday() >= 5:
            return True
        if self.holidays_as_weekend:
            return geo.is_day_off(day, self.country)
        return False

    def valid_at(self, when: dt.datetime) -> bool:
        """Lze s jízdenkou vyrazit v čase ``when``?"""
        day = when.date()
        if self.season_from is not None and day < self.season_from:
            return False
        if self.season_to is not None and day > self.season_to:
            return False
        if self.days_of_week and day.weekday() not in self.days_of_week:
            if not (self.holidays_as_weekend and self._is_day_off(day) and 6 in self.days_of_week):
                return False
        day_off = self._is_day_off(day)
        start_hm = self.weekend_from if day_off else self.weekday_from
        if start_hm is not None:
            if (when.hour, when.minute) < start_hm:
                # U víkendových jízdenek začínajících večer (např. pátek 18:00) platí v sobotu/neděli od 0:00
                if not (self.validity_kind == "weekend" and day.weekday() in (5, 6)):
                    return False
        return True

    def valid_until(self, start: dt.datetime, end: dt.datetime) -> bool:
        """Pokryje jízdenka cestu od ``start`` do ``end``?"""
        if end < start:
            return False
        if self.validity_kind in ("month", "year", "single_journey", None):
            return True
        if self.hours is not None and self.hours > 0:
            return (end - start) <= dt.timedelta(hours=self.hours)
        if self.validity_kind == "weekend":
            # Víkendová jízdenka pokrývá celý víkend do pondělního rána
            return (end - start) <= dt.timedelta(hours=60)
        if self.ends is not None:
            eh, em = self.ends
            if eh >= 24:
                limit = dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time(0, 0), tzinfo=start.tzinfo)
            else:
                target_day = start.date() + dt.timedelta(days=1 if self.ends_next_day else 0)
                if not self.ends_next_day and (eh, em) < (start.hour, start.minute):
                    target_day = start.date() + dt.timedelta(days=1)
                limit = dt.datetime.combine(target_day, dt.time(eh, em), tzinfo=start.tzinfo)
            return end <= limit
        if self.validity_kind == "calendar_day":
            midnight = dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time(0, 0), tzinfo=start.tzinfo)
            return end <= midnight
        return (end - start) <= dt.timedelta(hours=24)

    # ---- zeměpisné pokrytí ---------------------------------------------------
    def covers_place(self, name: str) -> bool:
        """Leží stanice/místo ``name`` v oblasti platnosti jízdenky?"""
        if not name:
            return False
        n = " " + normalize(name) + " "
        if self.place_tokens and any(f" {tok} " in n for tok in self.place_tokens):
            return True
        local = f" {_local_name(name)} "
        if local != n and any(f" {tok} " in local for tok in self.place_tokens):
            return True
        if self.outside_place_tokens and any(f" {tok} " in n for tok in self.outside_place_tokens):
            return True
        if self.cz_kraje:
            kraj = geo._kraj_of(name)
            if kraj and kraj in self.cz_kraje:
                return True
        if self.de_laender:
            land = geo.land_of(name)
            if land and land in self.de_laender:
                return True
        if self.at_states:
            st = geo.state_of(name)
            if st and st in self.at_states:
                return True
        if self.iso_regions and geo.region_of(name) in self.iso_regions:
            return True
        if self.is_national:
            c = geo.country_of(name)
            if c == self.country:
                return True
        return False

    def outside_place(self, name: str) -> bool:
        """Leží stanice prokazatelně mimo oblast platnosti?"""
        if not name or self.covers_place(name):
            return False
        if self.cz_kraje and geo.country_of(name) == "CZ":
            kraj = geo._kraj_of(name)
            if kraj and kraj not in self.cz_kraje:
                return True
        if self.de_laender and geo.country_of(name) == "DE":
            land = geo.land_of(name)
            if land and land not in self.de_laender:
                return True
        if self.at_states and geo.country_of(name) == "AT":
            st = geo.state_of(name)
            if st and st not in self.at_states:
                return True
        c = geo.country_of(name)
        if c is not None and c not in self.countries_covered:
            return True
        # stanice v jiném kraji téže země, než jaké jízdenka vůbec zmiňuje
        region = geo.region_of(name)
        return (region is not None and not self.is_national and region not in self.regions_iso
                and any(r.startswith(f"{c}-") for r in self.regions_iso))

    # ---- dopravci a kategorie vlaků ------------------------------------------
    def carrier_ok(self, carrier: str | None) -> bool:
        words = f" {normalize(carrier or '')} "
        if self.operators_not and any(f" {op} " in words for op in self.operators_not):
            return False
        if not self.operators_ok:
            return True
        if not carrier:
            return False
        return any(f" {op} " in words for op in self.operators_ok)

    def train_ok(self, line: str) -> bool:
        cat = geo.train_category(line)
        words = {cat, *(w.upper() for w in re.findall(r"[A-Za-z]+", line or ""))} - {""}
        ok_set = set(self.categories_ok)
        if words & set(self.categories_not):
            return False
        if self.all_trains_ok or not ok_set:
            return True
        if words & ok_set:
            return True
        # druh bývá i až v závorce („12 (ICE 279)“) – dálkový vlak bez výslovného svolení ne
        if words & geo.LONG_DISTANCE_TRAINS:
            return False
        if self.country in ("ES", "PT", "GB", "IE"):
            return False                 # příměstské sítě – jen výslovně jmenované vlaky
        if not cat:
            return True
        # Katalog píše druhy místně (Sz, KŚ, Pågatågen), jízdní řády ÖBB a IDOS obecně (R, Os).
        # V Česku a na Slovensku je „R“ rychlík – tam jen přesná shoda.
        if cat in ("OS", "SP", "R", "RE", "RB", "S", "REX", "REGIO") and ok_set & {
                "REGIONAL", "REGIO", "NATIONAL", "LOCAL"}:
            return True
        if self.country == "HU":
            return cat in ("R", "OS", "SZ", "S", "RE", "REX") and bool(ok_set & {"SZ", "S"})
        if self.country == "AT":
            return cat in ("CJX", "R", "REX") and "REX" in ok_set
        return self.country not in ("CZ", "SK", "DE", "CH", "LI")

    def vehicle_ok(self, leg: Leg) -> bool:
        """Platí jízdenka v tomto vlaku, autobusu či tramvaji? Oblast se tu nehlídá."""
        carrier = geo.real_carrier(leg)
        if leg.mode is Mode.TRAIN:
            return self.train_ok(leg.line) and (self.carrier_ok(carrier) or geo.local_train(leg, self.country))
        if leg.mode is Mode.BUS:
            if not (self.regional_bus or self.city_transport):
                return False
            if geo._COACHES.search(f"{leg.carrier or ''} {leg.line or ''}"):
                return False
            return self.carrier_ok(carrier) or (self.regional_bus and self.any_bus)
        if leg.mode in (Mode.TRAM, Mode.METRO, Mode.FERRY):
            return self.city_transport and self.carrier_ok(carrier)
        return False

    def covers_legs(self, legs: Sequence[Leg]) -> bool:
        """Pokryje tato jízdenka celý zadaný seznam úseků ``legs``?"""
        rides = [leg for leg in legs if leg.mode not in ACCESS_MODES]
        if not rides:
            return False
        for leg in rides:
            if not self.vehicle_ok(leg):
                return False
            names = [leg.origin, leg.destination, *(s.name for s in leg.stops)]
            if any(self.outside_place(n) for n in names):
                return False
        if self.type == "price_cap" and self.validity_kind == "single_journey" and len(rides) > 1:
            return False                 # strop ceny jedné jízdy (£3 za autobus), přestup = další jízda
        if self.id in _MAX_KM and not geo._tariff_km(rides) <= _MAX_KM[self.id]:
            return False
        first, last = rides[0].origin, rides[-1].destination
        if self.single_zone and not self._same_zone(first, last):
            return False
        return self.covers_place(first) and self.covers_place(last)

    def _same_zone(self, a: str, b: str) -> bool:
        """Jednozónová jízdenka: obě stanice ve stejném jmenovaném městě."""
        na, nb = f" {normalize(a)} ", f" {normalize(b)} "
        return any(f" {tok} " in na and f" {tok} " in nb for tok in self.place_tokens)

    def holds_card(self, passengers: Sequence[Passenger]) -> bool:
        """Mají všichni cestující některou z karet, kterou jízdenka chce?"""
        return bool(self.cards) and all(any(p.has(card) for card in self.cards) for p in passengers)

    def can_auto_price(self, passengers: Sequence[Passenger]) -> bool:
        """Smí se tato jízdenka automaticky nabízet jako přímá cena spoje?"""
        if self.type not in _DIRECT_TYPES or self.id in _NOT_ALONE:
            return False
        if self.price_model == "discount":
            return False
        if self.foreigners is False:
            return False
        if self.needs_paid_card:
            # Výjimka: uživatel si výslovně zaškrtl SK zdarma
            if self.id == "sk-zssk-free-100pct":
                return all(p.has(DiscountCard.SK_FREE) for p in passengers)
            return self.holds_card(passengers)
        return True

    def summary_note(self, price_amount: Decimal | None = None, czk: Decimal | None = None) -> str:
        """Stručný srozumitelný popis podmínek jízdenky v češtině."""
        parts: list[str] = []
        if self.area_description:
            parts.append(self.area_description)
        if self.validity_note:
            parts.append(self.validity_note)
        elif self.hours:
            parts.append(f"platí {int(self.hours) if float(self.hours).is_integer() else self.hours} h")
        if self.eligibility_note:
            parts.append(self.eligibility_note)
        elif self.age_from is not None and self.age_to is not None:
            parts.append(f"věk {self.age_from}–{self.age_to} let")
        elif self.age_from is not None:
            parts.append(f"od {self.age_from} let")
        elif self.age_to is not None:
            parts.append(f"do {self.age_to} let")
        if self.price_note:
            parts.append(self.price_note)
        if self.card_required:
            parts.append(f"vyžaduje: {self.card_required}")
        return " · ".join(p.strip().rstrip(".") for p in parts if p and p.strip())


#: Města, která dopravci píšou anglicky, ale katalog místně.
_ENDONYMS = {"athens": "athina", "kyiv": "kiyiv", "kiev": "kiyiv", "kyjev": "kiyiv", "lisbon": "lisboa",
             "bucharest": "bucuresti", "belgrade": "beograd", "copenhagen": "kobenhavn", "gothenburg": "goteborg"}


@lru_cache(maxsize=8192)
def _local_name(name: str) -> str:
    """Místní jméno zadaného města („Atény“ -> „athens“, „Kodaň“ -> „kobenhavn“)."""
    from . import stations

    local = normalize(stations.provider_name(name))
    return _ENDONYMS.get(local, local)


def _card_choices(card_required: str | None) -> frozenset[DiscountCard]:
    norm = normalize(card_required or "")
    return frozenset(card for word, cards in _CARD_WORDS if word in norm for card in cards)


def _whole_regions(ticket_id: str, regions: Sequence[str]) -> frozenset[str]:
    for prefix, only in _WHOLE_REGIONS.items():
        if ticket_id.startswith(prefix):
            return frozenset(regions if only is None else only)
    return frozenset()


def _needs_paid_card(card_required: str | None, ticket_type: str) -> bool:
    if ticket_type in ("discount_card", "subscription"):
        return True
    if not card_required:
        return False
    norm = normalize(card_required)
    if _PAID_CARD_RE.search(norm):
        return True
    if _FREE_REQUIREMENT_RE.search(norm):
        return False
    # Neznámý požadavek na kartu bereme opatrně jako placený/speciální (nezobrazíme falešnou cenu 0 Kč)
    return "kart" in norm or "card" in norm or "pass" in norm or "abo" in norm


def _build_ticket(raw: dict[str, Any]) -> EuTicket:
    price = raw.get("price") or {}
    people = raw.get("people") or {}
    elig = raw.get("eligibility") or {}
    val = raw.get("validity") or {}
    area = raw.get("area") or {}
    tr = raw.get("transport") or {}
    disc = raw.get("discount") or {}
    sub = raw.get("subscription") or {}

    country = str(raw.get("country") or "").upper()
    regions_iso = tuple(str(r) for r in (area.get("regions_iso") or []) if r)
    name_low = normalize(raw.get("name") or "")
    desc_low = normalize(area.get("description") or "")
    ticket_type_raw = str(raw.get("type") or "day_network")

    # Městské, zónové, částečné a přeshraniční jízdenky nesmí z bounding regions_iso
    # automaticky nárokovat celý kraj / spolkovou zemi (např. Zone 101 Graz != celé Štýrsko,
    # EgroNet != celé Durynsko). Pro ně platí přesný výčet stanic ``area.places``.
    _narrow_area = (
        ticket_type_raw == "cross_border"
        or bool(area.get("line_limits"))
        or any(w in name_low for w in ("zone ", "zona ", "pasma ", "strefa", "kernzone", "mhd", "stadt", "v praze", "v brne", "wien", "graz", "innsbruck", "salzburg stadt"))
        or any(w in desc_low for w in ("casti ", "cast ", "okres", "zona ", "zony ", "zone ", "kernzone", "strefa", "pasma ", "pouze mesto", "jen mesto", "aglomerac", "mhd ", "vybrane trati", "vybranych zonach"))
    )
    cz_kraje = frozenset() if _narrow_area else frozenset(_CZ_ISO_TO_KRAJ[r] for r in regions_iso if r in _CZ_ISO_TO_KRAJ)
    de_laender = frozenset() if _narrow_area else frozenset(r.split("-", 1)[1] for r in regions_iso if r.startswith("DE-") and len(r) == 5)
    at_states = frozenset() if _narrow_area else frozenset(_AT_ISO_TO_STATE[r] for r in regions_iso if r in _AT_ISO_TO_STATE)

    countries_covered: set[str] = {country} if country else set()
    for r in regions_iso:
        prefix = r.split("-", 1)[0].upper()
        if len(prefix) == 2:
            countries_covered.add(prefix)

    # Celostátní platnost: žádné regionální ISO (a nejde jen o jedno město), nebo ISO == samotný kód státu,
    # nebo pokrývá většinu regionů země.
    own_regs = [r for r in regions_iso if r.upper() == country or r.upper().startswith(f"{country}-")]
    national_min = _NATIONAL_REGION_MIN.get(country, 99)
    is_national = False
    if country in ("LU", "LI", "IS", "ME", "MK", "MD", "EE", "LT") and (not own_regs or country in own_regs or len(own_regs) >= 1):
        # Malé státy, pokud nejde o čistě městskou MHD (např. jen Tallinn/Vilnius)
        if not any(w in desc_low for w in ("mhd", "gradski", "mestsk", "city", "zone 1", "zóny 100", "tallinn", "vilnius", "beograd", "skopje")):
            is_national = True
    if not regions_iso and not any(w in desc_low for w in ("mhd", "gradski", "metro", "aglomerac", "city")):
        is_national = True
    elif country in own_regs:
        is_national = True
    elif len(own_regs) >= national_min:
        is_national = True
    elif any(phrase in desc_low for phrase in (
        "cela sit cd", "cela cr", "cele nemecko", "cele rakousko", "cele polsko",
        "cele madarsko", "cela siet zssk", "cele slovensko", "cele svycarsko",
        "cela velka britanie", "national rail", "celostatni", "cela zeme",
    )):
        is_national = True

    places = tuple(str(p) for p in (area.get("places") or []) if p)
    outside_places = tuple(str(p) for p in (area.get("places_outside_region") or []) if p)
    place_tokens = _place_tokens(places)
    outside_tokens = _place_tokens(outside_places)

    by_people_raw = price.get("by_people")
    by_people: tuple[tuple[int, Decimal], ...] = ()
    if isinstance(by_people_raw, dict):
        pairs = [(int(k), _dec(v)) for k, v in by_people_raw.items() if str(k).isdigit()]
        by_people = tuple(sorted((k, v) for k, v in pairs if v is not None))

    cats_ok_raw = tr.get("train_categories_ok") or []
    all_trains_ok = any(
        w in normalize(str(c))
        for c in cats_ok_raw
        for w in ("vsechny", "all", "vsetky", "national rail")
    )

    days_raw = val.get("days_of_week") or []
    days_of_week = tuple(sorted({_WEEKDAY_MAP[d.lower()] for d in days_raw if str(d).lower() in _WEEKDAY_MAP}))

    search_blob = normalize(" ".join([
        str(raw.get("id") or ""),
        str(raw.get("name") or ""),
        country,
        COUNTRY_NAMES.get(country, ""),
        str(raw.get("issuer") or ""),
        str(raw.get("type") or ""),
        TYPE_LABELS.get(str(raw.get("type") or ""), ""),
        str(area.get("description") or ""),
        " ".join(places[:20]),
        " ".join(outside_places[:10]),
        str(price.get("price_note") or ""),
        str(elig.get("note") or ""),
        str(disc.get("applies_to") or ""),
    ]))

    ticket_type = str(raw.get("type") or "day_network")
    card_req = elig.get("card_required") or None

    return EuTicket(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or ""),
        country=country,
        issuer=str(raw.get("issuer") or ""),
        type=ticket_type,
        currency=str(raw.get("currency") or "EUR").upper(),
        price_model=str(price.get("model") or "per_person"),
        first=_dec(price.get("first")),
        extra_person=_dec(price.get("extra_person")),
        by_people=by_people,
        child=_dec(price.get("child")),
        price_note=str(price.get("price_note") or ""),
        price_changes=tuple(raw.get("price_changes") or ()),
        min_people=int(people.get("min") or 1),
        max_people=int(people.get("max") or 9),
        max_adults=int(people["max_adults"]) if people.get("max_adults") is not None else None,
        adult_from_age=int(people["adult_from_age"]) if people.get("adult_from_age") is not None else None,
        free_children=int(people.get("free_children") or 0),
        free_children_age_to=int(people["free_children_age_to"]) if people.get("free_children_age_to") is not None else None,
        free_under_age=int(people["free_under_age"]) if people.get("free_under_age") is not None else None,
        people_note=str(people.get("note") or ""),
        foreigners=elig.get("foreigners"),
        age_from=int(elig["age_from"]) if elig.get("age_from") is not None else None,
        age_to=int(elig["age_to"]) if elig.get("age_to") is not None else None,
        card_required=card_req,
        eligibility_note=str(elig.get("note") or ""),
        validity_kind=val.get("kind"),
        hours=float(val["hours"]) if val.get("hours") is not None else None,
        days_of_week=days_of_week,
        weekday_from=_parse_hhmm(val.get("weekday_from")),
        weekend_from=_parse_hhmm(val.get("weekend_from")),
        ends=_parse_hhmm(val.get("ends")),
        ends_next_day=bool(val.get("ends_next_day")),
        ends_before_day_off=_parse_hhmm(val.get("ends_before_day_off")),
        holidays_as_weekend=bool(val.get("holidays_as_weekend")),
        season_from=_parse_date(val.get("season_from")),
        season_to=_parse_date(val.get("season_to")),
        validity_note=str(val.get("note") or ""),
        regions_iso=regions_iso,
        area_description=str(area.get("description") or ""),
        places=places,
        place_tokens=place_tokens,
        outside_place_tokens=outside_tokens,
        excluded_text=tuple(str(e) for e in (area.get("excluded") or []) if e),
        cz_kraje=cz_kraje,
        de_laender=de_laender,
        at_states=at_states,
        countries_covered=frozenset(countries_covered),
        is_national=is_national,
        operators_ok=_operator_tokens(tr.get("operators_ok") or ()),
        operators_not=_operator_tokens(tr.get("operators_not") or ()),
        categories_ok=_category_tokens(cats_ok_raw),
        categories_not=_category_tokens(tr.get("train_categories_not") or ()),
        all_trains_ok=all_trains_ok,
        regional_bus=bool(tr.get("regional_bus")),
        city_transport=bool(tr.get("city_transport")),
        any_bus=any(_ANY_BUS_RE.search(normalize(str(o))) for o in tr.get("operators_ok") or ()),
        iso_regions=_whole_regions(str(raw.get("id") or ""), regions_iso),
        single_zone=bool(_SINGLE_ZONE_RE.search(desc_low)),
        cards=_card_choices(card_req),
        surcharges=str(tr.get("surcharges") or ""),
        discount_percent=_dec(disc.get("percent")),
        discount_applies_to=str(disc.get("applies_to") or ""),
        is_subscription=bool(sub.get("is_subscription")),
        min_months=int(sub["min_months"]) if sub.get("min_months") is not None else None,
        cancel_rule=str(sub.get("cancel_rule") or ""),
        url=str(raw.get("url") or ""),
        confidence=str(raw.get("confidence") or "medium"),
        needs_paid_card=_needs_paid_card(card_req, ticket_type),
        search_blob=search_blob,
    )


@lru_cache(maxsize=1)
def load_tickets() -> tuple[EuTicket, ...]:
    """Načte a nacachuje celý evropský katalog jízdenek (602 záznamů)."""
    if not _DATA_FILE.exists():
        log.warning("Chybí katalog evropských jízdenek %s", _DATA_FILE)
        return ()
    with gzip.open(_DATA_FILE, "rt", encoding="utf-8") as fh:
        raw_list = json.load(fh)
    return tuple(_build_ticket(item) for item in raw_list if isinstance(item, dict))


@lru_cache(maxsize=1)
def _tickets_by_country() -> dict[str, tuple[EuTicket, ...]]:
    groups: dict[str, list[EuTicket]] = {}
    for t in load_tickets():
        for cc in t.countries_covered:
            groups.setdefault(cc, []).append(t)
    return {cc: tuple(lst) for cc, lst in groups.items()}


@lru_cache(maxsize=1)
def _existing_pass_keys() -> frozenset[str]:
    """Normalizované názvy ručně ověřených jízdenek v ``geo.PASSES`` pro deduplikaci."""
    keys: set[str] = set()
    for p in geo.PASSES:
        n = normalize(p.name)
        keys.add(n)
        # Krátký klíč bez závorky „(po-ct)“ / „(zpatecni)“
        short = re.sub(r"\([^)]*\)", "", p.name)
        keys.add(normalize(short))
    return frozenset(keys)


def _is_duplicate_of_hand_pass(ticket: EuTicket) -> bool:
    """Nepřidávat přesný duplikát jízdenky, kterou už má ručně laděný ``geo.PASSES``."""
    existing = _existing_pass_keys()
    n = normalize(ticket.name)
    # Rozšířené varianty, které v ručním seznamu schválně nejsou
    if any(w in n for w in ("plus westharz", "plus ostharz")):
        return False
    if n in existing:
        return True
    short = normalize(re.sub(r"\([^)]*\)", "", ticket.name))
    if short in existing:
        return True
    # Pár specifických aliasů mezi ručním seznamem a katalogem
    for alias in (
        "brandenburg berlin ticket", "bayern ticket", "quer durchs land ticket",
        "einfach raus ticket", "niedersachsen ticket", "baden wuerttemberg ticket",
        "baden wurttemberg ticket", "sachsen ticket", "schleswig holstein ticket",
        "mecklenburg vorpommern ticket", "24hticket nrw", "einzelticket nrw",
        "eezy nrw", "vor freizeitticket", "freizeit ticket oo", "freizeit ticket salzburg",
        "freizeit ticket steiermark", "freizeit ticket karnten", "tagesticket tirol 2plus",
        "vmobil tageskarte maximo", "celodenni jizdenka cd", "skupinova vikendova jizdenka cd",
        "bilet turystyczny", "dolnoslaski bilet weekendowy", "magyarorszag24",
        "bayern bohmen ticket", "bayern boehmen ticket", "elbe labe", "labe elbe",
        "egronet", "euro nisa", "euro nysa", "bodensee ticket", "regio120",
        "hopper ticket thuringen", "stadt land meer", "deutschlandticket", "klimaticket",
    ):
        if alias in n and any(alias in e for e in existing):
            return True
    return False


# ---- integrace s RegionalPassHack & round_trip -------------------------------
def priced_alternatives(
    query: SearchQuery,
    journeys: Sequence[Journey],
    baseline: Decimal | None,
    *,
    is_worth_it,
    reference=None,
) -> list[Journey]:
    """Najde v evropském katalogu přímo použitelné levnější jízdenky pro spoje v ``journeys``."""
    from .hacks.base import combine
    from .models import Fare, FareStatus

    if not journeys:
        return []
    conv = get_converter()
    countries = {c for c in (geo.country_of(query.origin), geo.country_of(query.destination)) if c}
    for j in journeys:
        for leg in j.legs:
            if leg.mode in ACCESS_MODES:
                continue
            for place in (leg.origin, leg.destination):
                c = geo.country_of(place)
                if c:
                    countries.add(c)
    if not countries:
        return []

    by_cc = _tickets_by_country()
    seen_ids: set[str] = set()
    candidates: list[EuTicket] = []
    for cc in countries:
        for t in by_cc.get(cc, ()):
            if t.id in seen_ids:
                continue
            seen_ids.add(t.id)
            if not t.can_auto_price(query.passengers):
                continue
            if _is_duplicate_of_hand_pass(t):
                continue
            if t.covers_place(query.origin) and t.covers_place(query.destination):
                candidates.append(t)

    found: list[Journey] = []
    for t in candidates:
        amount = t.price_for(query.passengers, query.departure)
        if amount is None:
            continue
        czk = Decimal(0) if amount == 0 else conv.to_czk(amount, t.currency)
        if czk is None:
            continue
        for journey in journeys:
            if journey.is_hack or not journey.legs:
                continue
            legs = journey.legs
            if not (t.covers_legs(legs) and t.valid_at(legs[0].departure)
                    and t.valid_until(legs[0].departure, legs[-1].arrival)):
                continue
            ref = reference(journey) if reference else baseline if journey.price is None else journey.price
            if czk > 0 and not is_worth_it(czk, ref):
                continue
            if czk == 0 and ref is not None and ref <= 0:
                continue
            was = ref
            price_str = _fmt_price(amount, t.currency)
            if amount == 0:
                pay_txt = f"{t.name} (zdarma)"
            elif t.currency == "CZK":
                pay_txt = f"{t.name} za {price_str}"
            else:
                pay_txt = f"{t.name} za {price_str} (≈ {czk:.0f} Kč)"
            note = (
                f"🎟️ {pay_txt}"
                + (f" místo {was:.0f} Kč" if was is not None and was > 0 else "")
                + f" – {t.area_description or COUNTRY_NAMES.get(t.country, t.country)}."
            )
            warn_parts = [f"ℹ️ {t.name} ({t.issuer}): {t.summary_note()}."]
            if t.url:
                warn_parts.append(f"Ověřte na {t.url}.")
            ticket_j = Journey(
                provider=t.name,
                legs=list(legs),
                fare_status=FareStatus.PRICED,
                fares=[Fare(
                    amount=amount,
                    currency=t.currency,
                    amount_czk=czk,
                    label=t.name,
                    tariff=f"{len(query.passengers)} os.",
                )],
                deep_link=t.url,
            )
            merged = combine(t.name, [ticket_j], notes=[note, " ".join(warn_parts)])
            if merged is not None:
                found.append(merged)
    return found


def best_round_trip_ticket(
    query: SearchQuery,
    rides: Sequence[Leg],
    minutes: float,
) -> Journey | None:
    """Nejlevnější jízdenka z evropského katalogu platná tam i zpět (``round_trip``)."""
    from .models import Fare, FareStatus

    if not rides:
        return None
    start = rides[0].departure
    end = start + dt.timedelta(minutes=minutes)
    c1, c2 = geo.country_of(rides[0].origin), geo.country_of(rides[-1].destination)
    countries = {c for c in (c1, c2) if c}
    if not countries:
        return None

    conv = get_converter()
    by_cc = _tickets_by_country()
    seen: set[str] = set()
    best: Journey | None = None
    for cc in countries:
        for t in by_cc.get(cc, ()):
            if t.id in seen:
                continue
            seen.add(t.id)
            if t.validity_kind == "single_journey" or not t.can_auto_price(query.passengers):
                continue
            if _is_duplicate_of_hand_pass(t):
                continue
            if not (t.valid_at(start) and t.valid_until(start, end) and t.covers_legs(rides)):
                continue
            amount = t.price_for(query.passengers, start)
            if amount is None:
                continue
            czk = Decimal(0) if amount == 0 else conv.to_czk(amount, t.currency)
            if czk is None:
                continue
            if best is None or czk < best.price:
                best = Journey(
                    provider=t.name,
                    legs=list(rides),
                    fare_status=FareStatus.PRICED,
                    fares=[Fare(amount=amount, currency=t.currency, amount_czk=czk, label=t.name)],
                    deep_link=t.url,
                )
    return best


# ---- kontextové nabídky a tipy pro trasu -------------------------------------
def _offer_dict(
    t: EuTicket,
    passengers: Sequence[Passenger],
    when: dt.datetime | None,
    baseline_czk: Decimal | None,
    *,
    route_match: str = "country",
) -> dict[str, Any]:
    conv = get_converter()
    amount = t.price_for(passengers, when)
    if amount is None:
        # Pro informační zobrazení např. slevové karty s věkovým omezením / 1 osoba
        first, _, _, by_p = t._effective_prices(when.date() if when else None)
        amount = first if first is not None else (by_p[0][1] if by_p else None)
    czk = (Decimal(0) if amount == 0 else conv.to_czk(amount, t.currency)) if amount is not None else None

    disc_pct = float(t.discount_percent) if t.discount_percent is not None else None
    est_saving_czk: float | None = None
    pays_back_now = False
    if baseline_czk is not None and baseline_czk > 0:
        if t.price_model == "free" and t.eligible_passengers(passengers):
            est_saving_czk = round(float(baseline_czk), 0)
        elif t.price_model == "discount" and disc_pct and disc_pct > 0:
            est_saving_czk = round(float(baseline_czk) * disc_pct / 100.0, 0)
        elif t.type == "discount_card" and disc_pct and czk is not None:
            raw_save = float(baseline_czk) * disc_pct / 100.0
            net_save = raw_save - float(czk)
            est_saving_czk = round(raw_save, 0)
            pays_back_now = net_save > 0
        elif czk is not None and t.type in _DIRECT_TYPES and float(czk) < float(baseline_czk):
            est_saving_czk = round(float(baseline_czk - czk), 0)

    return {
        "id": t.id,
        "name": t.name,
        "country": t.country,
        "countryName": COUNTRY_NAMES.get(t.country, t.country),
        "issuer": t.issuer,
        "type": t.type,
        "typeLabel": TYPE_LABELS.get(t.type, t.type),
        "currency": t.currency,
        "price": float(amount) if amount is not None else None,
        "priceLabel": _fmt_price(amount, t.currency) if amount is not None else (
            f"−{int(disc_pct) if disc_pct and disc_pct.is_integer() else disc_pct} %" if disc_pct else "sleva"
        ),
        "priceCzk": round(float(czk), 0) if czk is not None else None,
        "discountPercent": disc_pct,
        "discountAppliesTo": t.discount_applies_to,
        "estimatedSavingCzk": est_saving_czk,
        "paysBackNow": pays_back_now,
        "area": t.area_description,
        "note": t.summary_note(amount, czk),
        "cardRequired": t.card_required,
        "url": t.url,
        "confidence": t.confidence,
        "routeMatch": route_match,
    }


def _rides(journey: Journey) -> list[Leg]:
    return [leg for leg in journey.legs if leg.mode not in ACCESS_MODES]


def _useful_on(t: EuTicket, leg: Leg) -> bool:
    """Dá se sleva či jízdenka využít v tomto úseku? (Jede ho dopravce, u kterého platí?)"""
    if {geo.country_of(leg.origin), geo.country_of(leg.destination)}.isdisjoint({*t.countries_covered, None}):
        return False
    if t.type in _DIRECT_TYPES and t.price_model != "discount":
        return t.vehicle_ok(leg)
    return t.carrier_ok(leg.carrier)


def _covered_price(t: EuTicket, journeys: Sequence[Journey]) -> Decimal | None:
    """Nejnižší cena spoje, na který jízdenka (sleva) opravdu platí celá."""
    if t.type in _DIRECT_TYPES and t.price_model != "discount":
        prices = [j.price for j in journeys if t.covers_legs(j.legs)]
    else:
        prices = [j.price for j in journeys if all(_useful_on(t, leg) for leg in _rides(j))]
    return min(prices, default=None)


def _family(t: EuTicket) -> str:
    """Skupina variant téže jízdenky („Ticket triregio mini (CHF)“ -> „ticket triregio“)."""
    return " ".join(normalize(re.sub(r"\([^)]*\)", "", t.name)).split()[:2])


#: Kolik variant téže jízdenky v přehledu slev.
_PER_FAMILY = 2


def match_offers(
    query: SearchQuery,
    journeys: Sequence[Journey] = (),
    *,
    limit: int = 16,
) -> list[dict[str, Any]]:
    """Vybere nejrelevantnější evropské slevy, síťovky a slevové karty pro dané hledání."""
    places: list[str] = [query.origin, query.destination]
    countries = {c for p in places if (c := geo.country_of(p))}
    for j in journeys:                   # tranzit – jen země, kterou některý úsek projede
        for leg in _rides(j):
            c = geo.country_of(leg.origin)
            if c and c == geo.country_of(leg.destination):
                countries.add(c)
    if not countries:
        return []

    plain = [j for j in journeys if not j.is_hack and _rides(j)]
    priced = [j for j in plain if j.price is not None and j.price > 0]
    rides = list({(leg.origin, leg.destination, leg.carrier, leg.line): leg
                  for j in plain for leg in _rides(j)}.values())

    by_cc = _tickets_by_country()
    seen: set[str] = set()
    scored: list[tuple[tuple[int, float, float, str], dict[str, Any]]] = []
    families: dict[str, str] = {}
    cross_border_trip = len(countries) > 1
    when = query.departure
    pax = query.passengers

    for cc in countries:
        for t in by_cc.get(cc, ()):
            if t.id in seen:
                continue
            seen.add(t.id)
            if not t.eligible_passengers(pax):
                continue
            # Mimo sezónu nenabízíme (např. letní jízdenka v zimě)
            if when is not None:
                day = when.date()
                if (t.season_from and day < t.season_from) or (t.season_to and day > t.season_to):
                    continue
            # Skupinové / rodinné jízdenky pro 1 osobu nenabízíme, pokud vyžadují min >= 2
            if t.min_people > len(pax):
                continue
            if t.type == "family" and t.max_adults is not None:
                adults = sum(1 for p in pax if p.age >= (t.adult_from_age or 15))
                if adults > t.max_adults:
                    continue

            # Určíme přesnost shody s trasou
            cov_o = t.covers_place(query.origin)
            cov_d = t.covers_place(query.destination)
            if cov_o and cov_d and (cross_border_trip or t.type != "cross_border" or t.country in countries):
                route_match = "exact"
            elif cross_border_trip and t.type == "cross_border" and len(t.countries_covered & countries) >= 2 and (cov_o or cov_d):
                route_match = "cross_border"
            elif t.is_national and t.country in countries and (t.type in ("discount_card", "free_travel", "day_network", "weekend", "group", "family", "fixed_fare", "multi_day", "subscription") or t.price_model == "discount"):
                route_match = "country"
            elif (cov_o or cov_d) and t.type in ("hours_network", "day_network", "price_cap", "free_travel") and (t.country in countries or cross_border_trip):
                route_match = "endpoint"
            else:
                continue

            # Časová shoda pro jednodenní / víkendové jízdenky (pokud je víkendovka v úterý, posuneme níž nebo přeskočíme)
            if when is not None and t.type in ("weekend", "day_network", "free_travel") and t.days_of_week:
                if when.date().weekday() not in t.days_of_week and not (t.holidays_as_weekend and t._is_day_off(when.date())):
                    if t.type == "free_travel":
                        continue

            # Sleva WESTbahn nepomůže, když na trase žádná WESTbahn nejede
            if rides and not any(_useful_on(t, leg) for leg in rides):
                continue
            item = _offer_dict(t, pax, when, _covered_price(t, priced), route_match=route_match)

            # Hodnocení pořadí: nižší číslo = výš v seznamu
            tier = 50
            if t.price_model == "free" and route_match in ("exact", "endpoint", "country"):
                tier = 5
            elif item["estimatedSavingCzk"] and item["estimatedSavingCzk"] > 0 and t.type in _DIRECT_TYPES and route_match == "exact":
                tier = 10
            elif item["paysBackNow"]:
                tier = 12
            elif route_match == "exact" and t.type in ("day_network", "hours_network", "cross_border", "group", "family", "weekend", "price_cap"):
                tier = 18
            elif route_match == "cross_border":
                tier = 20
            elif t.price_model == "discount" and item["discountPercent"]:
                tier = 22
            elif t.type == "discount_card":
                tier = 28
            elif route_match == "endpoint":
                tier = 34
            elif t.type in ("multi_day", "week"):
                tier = 38
            elif t.type == "subscription":
                tier = 44

            if t.confidence == "medium":
                tier += 3
            if t.type in _DIRECT_TYPES and t.needs_paid_card and not t.holds_card(pax):
                tier += 20               # zlevněná varianta ke kartě, kterou cestující nemají
            saving_sort = -(item["estimatedSavingCzk"] or 0.0)
            price_sort = item["priceCzk"] if item["priceCzk"] is not None else 999999.0
            scored.append(((tier, saving_sort, price_sort, t.name), item))
            families[t.id] = _family(t)

    scored.sort(key=lambda pair: pair[0])
    out: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for _, item in scored:
        family = families[item["id"]]
        counts[family] = counts.get(family, 0) + 1
        if counts[family] <= _PER_FAMILY:
            out.append(item)
        if len(out) >= limit:
            break
    return out


# ---- prohlížení celého katalogu (Web UI / MCP / CLI) -------------------------
def search_catalog(
    *,
    country: str | None = None,
    ticket_type: str | None = None,
    query_text: str | None = None,
    origin: str | None = None,
    destination: str | None = None,
    age: int | None = None,
    passengers_count: int = 1,
    when: dt.datetime | None = None,
    foreigners_only: bool = True,
    limit: int = 60,
) -> list[dict[str, Any]]:
    """Vyhledá v celém katalogu 602 evropských jízdenek a slev."""
    pax = tuple(Passenger(age=age if age is not None else 26) for _ in range(max(1, min(9, passengers_count))))
    cc = country.strip().upper() if country else None
    tt = ticket_type.strip().lower() if ticket_type else None
    q_words = [w for w in normalize(query_text or "").split() if w]
    route_countries = {c for p in (origin, destination) if p and (c := geo.country_of(p))}

    out: list[tuple[tuple[int, str], dict[str, Any]]] = []
    for t in load_tickets():
        if foreigners_only and t.foreigners is False:
            continue
        if cc and cc not in t.countries_covered:
            continue
        if route_countries and not (t.countries_covered & route_countries):
            continue
        if tt and t.type != tt:
            continue
        if age is not None and not t.eligible_passengers(pax):
            continue
        if q_words and not all(w in t.search_blob for w in q_words):
            continue

        route_match = "catalog"
        rank = 10
        if origin and destination:
            co, cd = t.covers_place(origin), t.covers_place(destination)
            if co and cd:
                route_match, rank = "exact", 0
            elif co or cd:
                route_match, rank = "endpoint", 3
            elif t.is_national:
                route_match, rank = "country", 5
            else:
                continue
        elif t.type == "free_travel":
            rank = 2
        elif t.type in ("day_network", "hours_network", "cross_border", "group", "family"):
            rank = 4
        elif t.type == "discount_card":
            rank = 6

        name_miss = 0
        if q_words:
            n_name = normalize(t.name)
            name_miss = 0 if all(w in n_name for w in q_words) else 1

        out.append(((name_miss, rank, t.name), _offer_dict(t, pax, when, None, route_match=route_match)))

    out.sort(key=lambda pair: pair[0])
    return [item for _, item in out[:max(1, min(602, limit))]]


def catalog_summary() -> dict[str, Any]:
    """Souhrn katalogu pro ``/api/meta`` a MCP."""
    tickets = load_tickets()
    by_country: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for t in tickets:
        by_country[t.country] = by_country.get(t.country, 0) + 1
        by_type[t.type] = by_type.get(t.type, 0) + 1
    countries = [
        {"code": code, "name": COUNTRY_NAMES.get(code, code), "count": count}
        for code, count in sorted(by_country.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    types = [
        {"key": key, "label": TYPE_LABELS.get(key, key), "count": count}
        for key, count in sorted(by_type.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "total": len(tickets),
        "countries": countries,
        "types": types,
    }
