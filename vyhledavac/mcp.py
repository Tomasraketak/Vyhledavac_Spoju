"""MCP (Model Context Protocol) server pro Vyhledávač spojů.

Umožňuje připojit Vyhledávač spojů přímo do **Claude Desktop**, **Claude Code**,
**Antigravity** i dalších MCP klientů – bez jakýchkoli dalších závislostí mimo
standardní knihovnu a jádro vyhledávače.

Podporované transporty:

* **stdio** (výchozí): ``python -m vyhledavac.mcp`` – čte a zapisuje JSON-RPC 2.0
  zprávy po řádcích na ``stdin``/``stdout`` (veškeré logy jdou na ``stderr``).
* **Streamable HTTP**: ``python -m vyhledavac.mcp --http --port 8766`` – lokální
  HTTP koncový bod ``http://127.0.0.1:8766/mcp`` pro klienty, které preferují URL.

Rychlý výpis hotové konfigurace pro Claude Desktop / Antigravity / Claude Code::

    python -m vyhledavac.mcp --print-config

Připojení ke Claudovi na tomto počítači (viz ``mcp_install``)::

    python -m vyhledavac.mcp --install
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import sys
import threading
import uuid
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence

from . import __version__, calendar_scan, eu_tickets, mapy, mcp_install, stations
from .browser import playwright_available
from .cli import DEFAULT_PROVIDERS, parse_when
from .engine import TIMETABLE_SOURCES, SearchEngine
from .hacks.ids_ticket import PASS_EXAMPLES, SYSTEMS as IDS_SYSTEMS
from .memory import SHARED
from .models import (
    DEFAULT_TZ,
    DiscountCard,
    Journey,
    Mode,
    Passenger,
    SearchQuery,
    SearchResult,
)
from .normalize import carrier_name
from .registry import HACKS, PROVIDERS, load_plugins
from .runtime import AsyncRunner

log = logging.getLogger(__name__)

#: Podporované verze specifikace MCP (od nejnovější).
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-03-26"
DEFAULT_HTTP_PORT = 8766
MAX_BODY_BYTES = 1_048_576
#: Do kolika sekund odpovědět. Klienti delší volání utnou (běžně po 60 s) a
#: výsledek by se ztratil; co se stihlo, zůstane v paměti pro další volání.
DEFAULT_MAX_SECONDS = 50
#: Kolik spojů projde filtry, než se jich do odpovědi vybere ``limit``.
MAX_FOUND = 200
DEFAULT_HACKS = (
    "split_ticket",
    "ids_ticket",
    "idos_complete",
    "obb_partial",
    "hub_transfer",
    "cd_europe_border",
    "cd_europe_beyond",
    "regional_pass",
    "night_train",
)

SERVER_INSTRUCTIONS = (
    "Vyhledávač spojů (vlaky, autobusy, MHD) po Česku a Evropě. "
    "Pokud uživatel chce jen jízdní řád / časy odjezdů bez ceny, vždy použij "
    "rychlý nástroj `search_timetable` (nebo `search_connections` s `connections_only=true`). "
    "Pro vyhledání cen, porovnání dopravců a travel hacků (lomené jízdenky, IDS) použij "
    "`search_connections`. Pokud uživatel zadá konkrétní adresu (dům, ulici, náměstí) a chce "
    "dojít pěšky nebo dojet na kole na zastávku / ze zastávky (včetně zvážení blízkých uzlů "
    "jako okresní město), nastav nezávisle `origin_access` a `destination_access` na `'walk'` "
    "nebo `'bike'`. Pro srovnání nejnižších cen v okolních dnech použij `price_calendar`. "
    "Pro ověření přesného názvu zastávky, adresy nebo zón IDS použij `search_stations`. "
    "Odpověď uživateli vypiš jako přehlednou tabulku (odjezd, příjezd, doba, přestupy, čím se jede, cena, "
    "odkaz ke koupi z `deep_link`) a zvýrazni nejlevnější a nejrychlejší spoj. U spoje složeného z více "
    "jízdenek vypiš každou jízdenku z `tickets`. Ceny si program pamatuje hodinu; když je uživatel chce "
    "zjistit znovu, použij `refresh=true`. Když je `complete` false, výsledek není úplný: zavolej nástroj "
    "se stejnými parametry ještě jednou, naváže na to, co už zjistil. Chybějící cenu nikdy neodhaduj."
)


# ---------------------------------------------------------------------------
#  Definice MCP nástrojů, zdrojů a promptů
# ---------------------------------------------------------------------------
_PASSENGER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "age": {"type": "integer", "minimum": 0, "maximum": 120, "default": 26,
                "description": "Věk cestujícího v letech."},
        "isic": {"type": "boolean", "default": False,
                 "description": "Studentský průkaz ISIC (sleva do 26 let)."},
        "sk_free": {"type": "boolean", "default": False,
                    "description": "Slovenská 100% sleva na vlaky ZSSK."},
        "in_karta": {"type": "integer", "enum": [0, 25, 50, 100], "default": 0, "description": "In Karta ČD se slevou 25 nebo 50 %, 100 = síťová IN 100."},
        "dticket": {"type": "boolean", "default": False,
                    "description": "Deutschlandticket (regionální vlaky, autobusy a MHD v Německu)."},
        "cards": {
            "type": "array",
            "items": {"type": "string", "enum": [c.value for c in DiscountCard if c is not DiscountCard.NONE]},
            "description": "Další slevové karty (např. de_bahncard_25, at_vorteilscard, at_klimaticket).",
        },
        "passes": {
            "type": "object",
            "additionalProperties": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
            "description": "Předplatné zóny IDS, např. {\"PID\": [\"P\", \"0\", \"B\"], \"IDS JMK\": [\"*\"]}.",
        },
    },
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_connections",
        "description": (
            "Vyhledá vlaková, autobusová i MHD spojení po Česku a Evropě včetně cen, "
            "slev a travel hacků (lomené jízdenky, jízdenky IDS, kombinace dopravců). "
            "S parametrem `connections_only: true` hledá jen jízdní řád bez cen (mnohem rychlejší)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Výchozí město nebo zastávka (např. 'Praha', 'Brno hl. n.', 'Praha, Anděl')."},
                "destination": {"type": "string", "description": "Cílové město nebo zastávka (např. 'Vídeň', 'Brno', 'Mnichov')."},
                "date": {"type": "string", "description": "Datum odjezdu ve formátu YYYY-MM-DD nebo DD.MM.RRRR (výchozí dnes)."},
                "time": {"type": "string", "description": "Čas odjezdu HH:MM. Bez něj se dnes hledá od teď a v jiný den po celý den."},
                "connections_only": {
                    "type": "boolean", "default": False,
                    "description": "Pokud true, vyhledá pouze spojení (jízdní řád) bez zjišťování cen a bez travel hacků (1–3 s).",
                },
                "trains_only": {"type": "boolean", "default": False, "description": "Jen vlaky (bez autobusů)."},
                "regional_only": {
                    "type": "boolean", "default": False,
                    "description": "V Německu a Rakousku jen regionální vlaky (RE, RB, S, REX, R) bez ICE/IC/EC/RJ.",
                },
                "direct_only": {"type": "boolean", "default": False, "description": "Pouze přímá spojení bez přestupu."},
                "max_transfers": {"type": "integer", "minimum": 0, "description": "Maximální počet přestupů."},
                "max_price_czk": {"type": "number", "minimum": 0, "description": "Cenový strop v Kč."},
                "max_duration_hours": {"type": "number", "exclusiveMinimum": 0, "description": "Maximální doba jízdy v hodinách."},
                "window_hours": {"type": "number", "exclusiveMinimum": 0, "maximum": 48, "default": 12,
                                 "description": "Časové okno odjezdu v hodinách od zadaného času."},
                "sort_by": {"type": "string", "enum": ["departure", "price", "duration"], "default": "departure",
                            "description": "Řazení výsledků."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 60, "default": 15,
                          "description": "Maximální počet vrácených spojů."},
                "refresh": {"type": "boolean", "default": False,
                            "description": "Zjistit ceny znovu u dopravců, i když je program zná z poslední hodiny."},
                "max_seconds": {"type": "integer", "minimum": 15, "maximum": 280, "default": DEFAULT_MAX_SECONDS,
                                "description": "Do kolika sekund vrátit, co se stihlo."},
                "only_priced": {"type": "boolean", "default": False,
                                "description": "Vrátit jen spoje se známou cenou (ignoruje se při connections_only=true)."},
                "pareto": {"type": "boolean", "default": False,
                           "description": "Skrýt spoje, které jsou zároveň dražší i pomalejší."},
                "round_trip": {"type": "string", "enum": ["day", "24h"],
                               "description": "Dopočítat i cenu zpáteční cesty ('day' tentýž den, '24h' do 24 hodin)."},
                "age": {"type": "integer", "minimum": 0, "maximum": 120, "default": 26,
                        "description": "Věk cestujícího (pokud není zadáno `passengers`)."},
                "isic": {"type": "boolean", "default": False, "description": "ISIC karta (pokud není zadáno `passengers`)."},
                "sk_free": {"type": "boolean", "default": False, "description": "SK 100% sleva na ZSSK (pokud není zadáno `passengers`)."},
                "dticket": {"type": "boolean", "default": False, "description": "Deutschlandticket (pokud není zadáno `passengers`)."},
                "in_karta": {"type": "integer", "enum": [0, 25, 50, 100], "default": 0, "description": "In Karta ČD se slevou 25 nebo 50 %, 100 = síťová IN 100."},
                "passengers": {
                    "type": "array", "minItems": 1, "maxItems": 9, "items": _PASSENGER_SCHEMA,
                    "description": "Skupina cestujících (přepíše jednotlivé parametry age/isic/sk_free/dticket).",
                },
                "providers": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Konkrétní zdroje dat (např. ['RegioJet', 'FlixBus', 'ÖBB', 'IDS']). Výchozí: všechny rychlé zdroje.",
                },
                "enable_hacks": {"type": "boolean", "default": True,
                                 "description": "Zapnout travel hacky (lomené jízdenky, IDS, kombinace). V režimu connections_only se vypíná."},
                "origin_access": {
                    "type": "string", "enum": ["none", "walk", "bike"], "default": "none",
                    "description": "Doprava z výchozí adresy na zastávku ('none' = zadána zastávka, 'walk' = pěšky, 'bike' = na kole). Při 'walk'/'bike' zkouší i blízké přestupní uzly (Mapy.cz).",
                },
                "destination_access": {
                    "type": "string", "enum": ["none", "walk", "bike"], "default": "none",
                    "description": "Doprava ze zastávky na cílovou adresu ('none' = zadána zastávka, 'walk' = pěšky, 'bike' = na kole).",
                },
                "max_origin_minutes": {
                    "type": "integer", "minimum": 5, "maximum": 180,
                    "description": "Volitelný limit minut pro cestu na nástupní zastávku/uzel.",
                },
                "max_destination_minutes": {
                    "type": "integer", "minimum": 5, "maximum": 180,
                    "description": "Volitelný limit minut pro cestu z výstupní zastávky na cílovou adresu.",
                },
                "include_stops": {"type": "boolean", "default": False,
                                  "description": "Přiložit všechny nácestné zastávky u každého úseku."},
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "name": "search_timetable",
        "description": (
            "Rychlé vyhledání POUZE spojení (jízdního řádu) bez vyhledávání cen a bez travel hacků. "
            "Ptá se jen rychlých zdrojů jízdních řádů (IDOS, Transitous / Plánovač, ÖBB HAFAS, MHD) "
            "a obvykle odpoví během 1–3 sekund. Podporuje i adresy s `origin_access` / `destination_access`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Výchozí město, zastávka nebo adresa."},
                "destination": {"type": "string", "description": "Cílové město, zastávka nebo adresa."},
                "date": {"type": "string", "description": "Datum odjezdu YYYY-MM-DD nebo DD.MM.RRRR (výchozí dnes)."},
                "time": {"type": "string", "description": "Čas odjezdu HH:MM (výchozí teď)."},
                "trains_only": {"type": "boolean", "default": False, "description": "Pouze vlaky."},
                "regional_only": {"type": "boolean", "default": False, "description": "V DE a AT jen regionální vlaky."},
                "direct_only": {"type": "boolean", "default": False, "description": "Pouze přímá spojení."},
                "max_transfers": {"type": "integer", "minimum": 0, "description": "Maximální počet přestupů."},
                "max_duration_hours": {"type": "number", "exclusiveMinimum": 0, "description": "Maximální doba jízdy v hodinách."},
                "window_hours": {"type": "number", "exclusiveMinimum": 0, "maximum": 48, "default": 12,
                                 "description": "Časové okno odjezdu v hodinách."},
                "sort_by": {"type": "string", "enum": ["departure", "duration"], "default": "departure",
                            "description": "Řazení výsledků."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 60, "default": 15,
                          "description": "Maximální počet vrácených spojů."},
                "providers": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Volitelný seznam konkrétních zdrojů (výchozí rychlé zdroje jízdních řádů).",
                },
                "origin_access": {
                    "type": "string", "enum": ["none", "walk", "bike"], "default": "none",
                    "description": "Doprava z výchozí adresy na zastávku ('none' | 'walk' | 'bike').",
                },
                "destination_access": {
                    "type": "string", "enum": ["none", "walk", "bike"], "default": "none",
                    "description": "Doprava ze zastávky na cílovou adresu ('none' | 'walk' | 'bike').",
                },
                "max_origin_minutes": {
                    "type": "integer", "minimum": 5, "maximum": 180,
                    "description": "Volitelný limit minut pro cestu na nástupní zastávku/uzel.",
                },
                "max_destination_minutes": {
                    "type": "integer", "minimum": 5, "maximum": 180,
                    "description": "Volitelný limit minut pro cestu z výstupní zastávky.",
                },
                "include_stops": {"type": "boolean", "default": False,
                                  "description": "Přiložit všechny nácestné zastávky u každého úseku."},
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "name": "search_stations",
        "description": (
            "Vyhledá stanice, zastávky a města v lokální databázi (našeptávač) – vrátí přesný název, "
            "zemi, kraj, integrovaný dopravní systém (PID, IDS JMK, IDESKA, ODIS…) a tarifní zóny. "
            "S `include_addresses: true` (při nastaveném Mapy.cz API klíči) našeptává i konkrétní adresy."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Část názvu města, zastávky nebo adresy (např. 'brno hl', 'Domanín 87')."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10,
                          "description": "Maximální počet návrhů."},
                "include_addresses": {"type": "boolean", "default": False,
                                      "description": "Zahrnout i adresy a místa přes Mapy.cz API."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "price_calendar",
        "description": (
            "Cenový kalendář: porovná nejnižší ceny spojení v okolních dnech kolem zvoleného data "
            "(výchozí 7 dní, tj. ±3 dny; max. 14 dní) u rychlých dopravců."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Výchozí město nebo stanice."},
                "destination": {"type": "string", "description": "Cílové město nebo stanice."},
                "date": {"type": "string", "description": "Středové datum YYYY-MM-DD nebo DD.MM.RRRR (výchozí dnes)."},
                "days": {"type": "integer", "minimum": 3, "maximum": 14, "default": 7,
                         "description": "Počet porovnávaných dní (3–14)."},
                "trains_only": {"type": "boolean", "default": False, "description": "Pouze vlaky."},
                "age": {"type": "integer", "minimum": 0, "maximum": 120, "default": 26, "description": "Věk cestujícího."},
                "isic": {"type": "boolean", "default": False, "description": "ISIC karta."},
                "sk_free": {"type": "boolean", "default": False, "description": "SK 100% sleva."},
                "dticket": {"type": "boolean", "default": False, "description": "Deutschlandticket."},
                "in_karta": {"type": "integer", "enum": [0, 25, 50, 100], "default": 0, "description": "In Karta ČD se slevou 25 nebo 50 %, 100 = síťová IN 100."},
                "passengers": {"type": "array", "minItems": 1, "maxItems": 9, "items": _PASSENGER_SCHEMA},
                "providers": {"type": "array", "items": {"type": "string"}, "description": "Volitelný seznam dopravců."},
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "name": "list_providers",
        "description": (
            "Vrátí seznam dostupných zdrojů dat (dopravců a jízdních řádů), travel hacků, "
            "podporovaných slevových karet a integrovaných dopravních systémů (IDS)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "european_discounts",
        "description": (
            "Vyhledá v katalogu více než 600 evropských slev, síťových a regionálních jízdenek, "
            "přeshraničních jízdenek, skupinových/rodinných tarifů, bezplatné dopravy a slevových karet "
            "napříč 31 evropskými zeměmi. Lze filtrovat podle země (ISO kód, např. DE, CZ, AT, CH, PL), "
            "typu jízdenky, textu, trasy (origin/destination), věku cestujícího a data cesty."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "country": {"type": "string", "description": "ISO kód země (např. DE, CZ, AT, CH, PL, ES, GB, HU…)."},
                "type": {
                    "type": "string",
                    "description": (
                        "Typ jízdenky/slevy: day_network, hours_network, cross_border, fixed_fare, "
                        "group, family, weekend, discount_card, free_travel, multi_day, week, price_cap, subscription."
                    ),
                },
                "query": {"type": "string", "description": "Fulltextové hledání (název, region, dopravce, např. 'Halbtax', 'Bayern')."},
                "origin": {"type": "string", "description": "Volitelné výchozí město pro vyhodnocení pokrytí trasy."},
                "destination": {"type": "string", "description": "Volitelné cílové město pro vyhodnocení pokrytí trasy."},
                "age": {"type": "integer", "minimum": 0, "maximum": 120, "description": "Věk cestujícího (filtruje věkově omezené slevy)."},
                "passengers": {"type": "integer", "minimum": 1, "maximum": 9, "default": 1,
                               "description": "Počet cestujících pro výpočet skupinové ceny."},
                "date": {"type": "string", "description": "Datum cesty YYYY-MM-DD nebo DD.MM.RRRR (zohlední plánované změny cen)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25,
                          "description": "Maximální počet vrácených položek."},
            },
        },
    },
]

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "vyhledavac://providers",
        "name": "Dopravci a zdroje dat",
        "description": "Seznam všech registrovaných dopravců, jejich zemí a vlastností.",
        "mimeType": "application/json",
    },
    {
        "uri": "vyhledavac://hacks",
        "name": "Travel hacky",
        "description": "Seznam dostupných travel hacků (lomené jízdenky, IDS, kombinace).",
        "mimeType": "application/json",
    },
    {
        "uri": "vyhledavac://discount-cards",
        "name": "Slevové karty a IDS systémy",
        "description": "Podporované slevové karty a integrované dopravní systémy.",
        "mimeType": "application/json",
    },
]

PROMPTS: list[dict[str, Any]] = [
    {
        "name": "plan_trip",
        "description": "Naplánuje cestu veřejnou dopravou z místa A do místa B s volitelným porovnáním cen.",
        "arguments": [
            {"name": "origin", "description": "Výchozí město nebo zastávka", "required": True},
            {"name": "destination", "description": "Cílové město nebo zastávka", "required": True},
            {"name": "date", "description": "Datum cesty (YYYY-MM-DD nebo DD.MM.RRRR)", "required": False},
            {"name": "connections_only", "description": "true pro rychlý jízdní řád bez cen", "required": False},
        ],
    },
]


# ---------------------------------------------------------------------------
#  Pomocné převody vstupů a výstupů
# ---------------------------------------------------------------------------
def _parse_departure(date_text: str | None, time_text: str | None) -> dt.datetime:
    try:
        return parse_when(date_text or None, time_text or None)
    except SystemExit as exc:
        raise ValueError(str(exc)) from None


def _parse_passes(raw: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(raw, dict):
        return ()
    out: list[tuple[str, tuple[str, ...]]] = []
    for system, zones in raw.items():
        if isinstance(zones, str):
            items = [z.strip().upper() for z in zones.replace(";", ",").split(",") if z.strip()]
        elif isinstance(zones, list):
            items = [str(z).strip().upper() for z in zones if str(z).strip()]
        else:
            continue
        clean = tuple(dict.fromkeys(items))[:60]
        if clean:
            out.append((str(system)[:20], clean))
    return tuple(out[:20])


def _build_passenger(item: dict[str, Any]) -> Passenger:
    try:
        age = int(item.get("age", 26))
    except (TypeError, ValueError) as exc:
        raise ValueError("Věk cestujícího musí být celé číslo.") from exc
    if not 0 <= age <= 120:
        raise ValueError("Věk cestujícího musí být mezi 0 a 120.")
    cards: list[DiscountCard] = []
    if item.get("isic"):
        cards.append(DiscountCard.ISIC)
    if item.get("sk_free"):
        cards.append(DiscountCard.SK_FREE)
    if str(item.get("in_karta") or "") in ("25", "50", "100"):
        cards.append(DiscountCard(f"cz_in_{item['in_karta']}"))
    if item.get("dticket"):
        cards.append(DiscountCard.DE_DEUTSCHLANDTICKET)
    for raw in item.get("cards") or ():
        try:
            card = DiscountCard(str(raw).lower())
        except ValueError:
            valid = ", ".join(c.value for c in DiscountCard if c is not DiscountCard.NONE)
            raise ValueError(f"Neznámá slevová karta {raw!r}. Platné: {valid}") from None
        if card is not DiscountCard.NONE and card not in cards:
            cards.append(card)
    return Passenger(age=age, cards=tuple(cards), passes=_parse_passes(item.get("passes")))


def _build_passengers(args: dict[str, Any]) -> tuple[Passenger, ...]:
    raw = args.get("passengers")
    if isinstance(raw, list) and raw:
        if len(raw) > 9:
            raise ValueError("Nejvýše 9 cestujících.")
        return tuple(_build_passenger(p if isinstance(p, dict) else {}) for p in raw)
    return (_build_passenger(args),)


def _num(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _serialize_journey(journey: Journey, *, connections_only: bool, include_stops: bool) -> dict[str, Any]:
    legs = []
    for leg in journey.legs:
        item: dict[str, Any] = {
            "mode": leg.mode.value,
            "line": leg.line,
            "carrier": carrier_name(leg.carrier),
            "from": leg.origin,
            "to": leg.destination,
            "departure": leg.departure.isoformat(timespec="minutes"),
            "arrival": leg.arrival.isoformat(timespec="minutes"),
            "duration_minutes": int(leg.duration.total_seconds() // 60),
        }
        if leg.reservation_required:
            item["reservation_required"] = True
        if leg.distance_m is not None:
            item["distance_m"] = leg.distance_m
        if leg.map_link:
            item["map_link"] = leg.map_link
        if include_stops and leg.stops:
            item["stops"] = [
                {
                    "name": s.name,
                    "arrival": s.arrival.isoformat(timespec="minutes") if s.arrival else None,
                    "departure": s.departure.isoformat(timespec="minutes") if s.departure else None,
                    **({"platform": s.platform} if s.platform else {}),
                }
                for s in leg.stops
            ]
        legs.append(item)

    payload: dict[str, Any] = {
        "provider": journey.provider,
        "departure": journey.departure.isoformat(timespec="minutes"),
        "arrival": journey.arrival.isoformat(timespec="minutes"),
        "duration_minutes": int(journey.duration.total_seconds() // 60),
        "transfers": journey.transfers,
        "origin": journey.origin,
        "destination": journey.destination,
        "legs": legs,
    }
    if not connections_only:
        payload["price_czk"] = _num(journey.price)
        payload["price_label"] = journey.price_label
        payload["fare_status"] = journey.fare_status.value
        payload["is_hack"] = journey.is_hack
        if journey.fares:
            payload["fares"] = [
                {
                    "amount": _num(f.amount),
                    "currency": f.currency,
                    "amount_czk": _num(f.amount_czk),
                    "label": f.label,
                    "tariff": f.tariff,
                    "bookable": f.bookable,
                    **({"seats_left": f.seats_left} if f.seats_left is not None else {}),
                }
                for f in journey.fares
            ]
        if journey.segments:
            payload["tickets"] = [
                {
                    "provider": s.provider,
                    "from": s.origin,
                    "to": s.destination,
                    "price_czk": _num(s.price),
                    "price_label": s.price_label,
                    "deep_link": s.deep_link,
                }
                for s in journey.segments
            ]
        rt = journey.raw.get("round_trip") if isinstance(journey.raw, dict) else None
        if rt:
            payload["round_trip"] = {
                "price_czk": _num(rt.get("price")),
                "mode": rt.get("mode"),
                "how": list(rt.get("how") or ()),
                "saving_czk": _num(rt.get("saving")),
            }
    if journey.notes:
        payload["notes"] = list(journey.notes)
    if journey.deep_link:
        payload["deep_link"] = journey.deep_link
    return payload


def _providers_catalog() -> dict[str, Any]:
    load_plugins()
    return {
        "providers": [
            {
                "name": name,
                "label": getattr(cls, "label", name),
                "provides_prices": bool(getattr(cls, "provides_prices", True)),
                "timetable_source": name in TIMETABLE_SOURCES,
                "needs_browser": bool(getattr(cls, "needs_browser", False)),
                "countries": list(getattr(cls, "countries", ())),
                "multi_passenger": bool(getattr(cls, "multi_passenger", False)),
            }
            for name, cls in PROVIDERS.items()
        ],
        "timetable_sources": sorted(TIMETABLE_SOURCES),
        "hacks": [
            {"name": name, "label": getattr(cls, "label", name), "default": name in DEFAULT_HACKS}
            for name, cls in HACKS.items()
        ],
        "discount_cards": [c.value for c in DiscountCard if c is not DiscountCard.NONE],
        "ids_systems": [
            {"name": name, "example_zones": PASS_EXAMPLES.get(name, "")}
            for name in IDS_SYSTEMS
        ],
        "playwright_available": playwright_available(),
        "mapy_configured": mapy.key_status()["configured"],
        "european_discounts_catalog": eu_tickets.catalog_summary(),
    }


# ---------------------------------------------------------------------------
#  Implementace nástrojů
# ---------------------------------------------------------------------------
def _pick(result: SearchResult, limit: int) -> list[Journey]:
    """Prvních ``limit`` spojů; nejlevnější a nejrychlejší nesmí chybět, i když jedou později."""
    chosen = list(result.journeys[:limit])
    for best in (result.cheapest, result.fastest):
        if best is not None and all(best is not j for j in chosen):
            chosen.append(best)
    return [j for j in result.journeys if any(j is c for c in chosen)]


async def _tool_search(args: dict[str, Any], *, force_connections_only: bool = False) -> dict[str, Any]:
    load_plugins()
    origin = str(args.get("origin") or "").strip()
    destination = str(args.get("destination") or "").strip()
    if not origin or not destination:
        raise ValueError("Parametry 'origin' a 'destination' jsou povinné.")

    connections_only = True if force_connections_only else bool(args.get("connections_only", False))
    departure = _parse_departure(args.get("date"), args.get("time"))
    whole_day = not args.get("time") and departure.date() > dt.datetime.now(DEFAULT_TZ).date()
    if whole_day:                    # „zítra“ bez hodiny = celý den, ne až od teď
        departure = departure.replace(hour=5, minute=0, second=0, microsecond=0)
    window_hours = float(args.get("window_hours") or (19.0 if whole_day else 12.0))
    max_seconds = max(15.0, min(280.0, float(args.get("max_seconds") or DEFAULT_MAX_SECONDS)))
    if not 0 < window_hours <= 48:
        raise ValueError("'window_hours' musí být v rozmezí (0, 48].")
    limit = int(args.get("limit", 15))
    limit = max(1, min(60, limit))
    trains_only = bool(args.get("trains_only", False))
    regional_only = bool(args.get("regional_only", False))
    round_trip_raw = args.get("round_trip")
    round_trip = None if connections_only else (round_trip_raw if round_trip_raw in ("day", "24h") else None)
    passengers = _build_passengers(args)

    origin_access = str(args.get("origin_access") or "none").strip().lower()
    destination_access = str(args.get("destination_access") or "none").strip().lower()
    if origin_access not in ("none", "walk", "bike"):
        raise ValueError("Neplatné 'origin_access' (povolené: none, walk, bike).")
    if destination_access not in ("none", "walk", "bike"):
        raise ValueError("Neplatné 'destination_access' (povolené: none, walk, bike).")
    max_origin_min = int(args["max_origin_minutes"]) if args.get("max_origin_minutes") is not None else None
    max_dest_min = int(args["max_destination_minutes"]) if args.get("max_destination_minutes") is not None else None

    query = SearchQuery(
        origin=origin,
        destination=destination,
        departure=departure,
        passengers=passengers,
        window=dt.timedelta(hours=window_hours),
        max_results=limit,
        modes=frozenset({Mode.TRAIN}) if trains_only else None,
        round_trip=round_trip,
        regional_only=regional_only,
        connections_only=connections_only,
        origin_access=origin_access,
        destination_access=destination_access,
        max_origin_minutes=max_origin_min,
        max_destination_minutes=max_dest_min,
    )

    requested_providers = args.get("providers")
    if isinstance(requested_providers, list) and requested_providers:
        provider_names = [str(p) for p in requested_providers]
        unknown = [p for p in provider_names if p not in PROVIDERS.names()]
        provider_names = [p for p in provider_names if p in PROVIDERS.names()]
        if not provider_names:
            raise ValueError(f"Žádný platný dopravce (neznámí: {', '.join(unknown)}).")
    else:
        unknown = []
        if connections_only:
            provider_names = [p for p in ("IDS", "Transitous", "Plánovač", "ÖBB", "MHD", "TCDD")
                              if p in PROVIDERS.names()]
        else:
            provider_names = [p for p in DEFAULT_PROVIDERS if p in PROVIDERS.names()]

    filter_spec: list[Any] = [("departure_window", {"hours": window_hours})]
    if args.get("max_price_czk") is not None and not connections_only:
        filter_spec.append(("max_price", {"limit": float(args["max_price_czk"])}))
    if args.get("direct_only"):
        filter_spec.append(("max_transfers", {"limit": 0}))
    elif args.get("max_transfers") is not None:
        filter_spec.append(("max_transfers", {"limit": int(args["max_transfers"])}))
    if args.get("max_duration_hours") is not None:
        filter_spec.append(("max_duration", {"hours": float(args["max_duration_hours"])}))
    if trains_only:
        filter_spec.append(("only_modes", {"modes": [Mode.TRAIN.value]}))
    filter_spec.extend(["drop_sold_out", "deduplicate"])
    if not connections_only:
        filter_spec.append("price_backfill")
    filter_spec.extend(["same_trip", "regional_only"])
    if args.get("only_priced") and not connections_only:
        filter_spec.append("require_price")
    if args.get("pareto") and not connections_only:
        filter_spec.append("pareto")
    filter_spec.append(("limit", {"count": MAX_FOUND}))

    enable_hacks = False if connections_only else bool(args.get("enable_hacks", True))
    hack_names = list(DEFAULT_HACKS) if enable_hacks else []
    sort_by = str(args.get("sort_by") or "departure")
    if sort_by not in ("departure", "price", "duration"):
        raise ValueError("Neplatné 'sort_by' (povolené: departure, price, duration).")
    if connections_only and sort_by == "price":
        sort_by = "departure"

    include_stops = bool(args.get("include_stops", False))

    engine = SearchEngine.build(
        provider_names,
        filter_spec=filter_spec,
        hack_names=hack_names,
        memory=SHARED,
    )
    try:
        result: SearchResult = await engine.search(
            query, sort_by=sort_by, enable_hacks=enable_hacks,
            fresh=bool(args.get("refresh", False)), budget=max_seconds,
        )
    finally:
        await engine.aclose()

    summary: dict[str, Any] = {
        "total_journeys": len(result.journeys),
        "complete": not result.unfinished and not any(
            "časový limit" in " ".join([r.error or "", *r.notes]) for r in result.provider_results),
        "connections_only": connections_only,
    }
    if result.fastest is not None:
        summary["fastest"] = {
            "departure": result.fastest.departure.isoformat(timespec="minutes"),
            "arrival": result.fastest.arrival.isoformat(timespec="minutes"),
            "duration_minutes": int(result.fastest.duration.total_seconds() // 60),
            "provider": result.fastest.provider,
        }
    if not connections_only:
        summary["priced_count"] = len(result.priced)
        summary["price_coverage"] = round(result.price_coverage, 2)
        if result.cheapest is not None:
            summary["cheapest"] = {
                "departure": result.cheapest.departure.isoformat(timespec="minutes"),
                "arrival": result.cheapest.arrival.isoformat(timespec="minutes"),
                "duration_minutes": int(result.cheapest.duration.total_seconds() // 60),
                "price_czk": _num(result.cheapest.price),
                "price_label": result.cheapest.price_label,
                "provider": result.cheapest.provider,
            }
        saving = result.savings_vs_fastest()
        if saving is not None:
            summary["savings_vs_fastest_czk"] = _num(saving)

    warnings = [
        {"provider": r.provider, "notes": list(r.notes)}
        for r in result.provider_results
        if r.notes and not r.error
    ]
    failed = [
        {"provider": r.provider, "error": r.error, "blocked": r.blocked, "not_served": r.not_served}
        for r in result.failed_providers
        if not r.skipped
    ]
    if unknown:
        warnings.append({"provider": "vyhledavac", "notes": [f"Neznámí dopravci přeskočeni: {', '.join(unknown)}"]})

    return {
        "query": {
            "origin": query.origin,
            "destination": query.destination,
            "departure": query.departure.isoformat(timespec="minutes"),
            "window_hours": window_hours,
            "connections_only": connections_only,
            "trains_only": trains_only,
            "regional_only": regional_only,
            "round_trip": round_trip,
            "origin_access": origin_access,
            "destination_access": destination_access,
            "sort_by": sort_by,
        },
        "summary": summary,
        "journeys": [
            _serialize_journey(j, connections_only=connections_only, include_stops=include_stops)
            for j in _pick(result, limit)
        ],
        **({"offers": result.offers[:10]} if not connections_only and result.offers else {}),
        "warnings": warnings,
        "failed_providers": failed,
    }


async def _tool_stations(args: dict[str, Any]) -> dict[str, Any]:
    q = str(args.get("query") or "").strip()
    if not q:
        raise ValueError("Parametr 'query' je povinný.")
    limit = max(1, min(30, int(args.get("limit", 10))))
    include_addresses = bool(args.get("include_addresses", False))
    places = stations.suggest(q, limit)
    if include_addresses and len(q) >= 2 and mapy.get_api_key():
        client = mapy.MapyClient()
        try:
            addr_items = await client.suggest(q, limit=min(6, limit))
        finally:
            await client.aclose()
        mapped = [pt.to_suggest_dict() for pt in addr_items]
        if any(ch.isdigit() for ch in q) or not places:
            places = (mapped + places)[:limit]
        else:
            places = (places[: max(1, limit - len(mapped))] + mapped)[:limit]
    return {"query": q, "places": places}


async def _tool_calendar(args: dict[str, Any]) -> dict[str, Any]:
    load_plugins()
    origin = str(args.get("origin") or "").strip()
    destination = str(args.get("destination") or "").strip()
    if not origin or not destination:
        raise ValueError("Parametry 'origin' a 'destination' jsou povinné.")
    departure = _parse_departure(args.get("date"), "06:00")
    days_count = max(3, min(calendar_scan.MAX_DAYS, int(args.get("days", calendar_scan.DEFAULT_DAYS))))
    trains_only = bool(args.get("trains_only", False))
    query = SearchQuery(
        origin=origin,
        destination=destination,
        departure=departure,
        passengers=_build_passengers(args),
        modes=frozenset({Mode.TRAIN}) if trains_only else None,
    )
    requested = args.get("providers")
    providers = [str(p) for p in requested] if isinstance(requested, list) and requested else list(DEFAULT_PROVIDERS)
    fast = calendar_scan.select_fast_providers(providers)
    if not fast:
        raise ValueError("Žádný rychlý dopravce s cenami pro cenový kalendář.")
    days = await calendar_scan.scan_calendar(query, fast, days=days_count)
    priced = [d for d in days if d.min_price is not None]
    best = min(priced, key=lambda d: (d.min_price, d.date)) if priced else None
    selected = next((d for d in days if d.date == query.date), None)
    saving = None
    if best is not None and selected is not None and selected.min_price is not None and best.min_price < selected.min_price:
        saving = float(selected.min_price - best.min_price)
    return {
        "origin": origin,
        "destination": destination,
        "selected_date": query.date.isoformat(),
        "providers": fast,
        "cheapest_day": best.to_dict() if best is not None else None,
        "savings_vs_selected_czk": saving,
        "days": [d.to_dict() for d in days],
    }


def _tool_european_discounts(args: dict[str, Any]) -> dict[str, Any]:
    country = str(args.get("country") or "").strip().upper() or None
    ticket_type = str(args.get("type") or "").strip().lower() or None
    query_text = str(args.get("query") or "").strip() or None
    origin = str(args.get("origin") or "").strip() or None
    destination = str(args.get("destination") or "").strip() or None
    age_raw = args.get("age")
    age = int(age_raw) if age_raw is not None else None
    if age is not None and not 0 <= age <= 120:
        raise ValueError("Věk musí být mezi 0 a 120.")
    passengers = max(1, min(9, int(args.get("passengers") or 1)))
    date_raw = str(args.get("date") or "").strip() or None
    when = _parse_departure(date_raw, "10:00") if date_raw else None
    limit = max(1, min(100, int(args.get("limit") or 25)))
    items = eu_tickets.search_catalog(
        country=country,
        ticket_type=ticket_type,
        query_text=query_text,
        origin=origin,
        destination=destination,
        age=age,
        passengers_count=passengers,
        when=when,
        limit=limit,
    )
    summary = eu_tickets.catalog_summary()
    return {
        "total_in_catalog": summary["total"],
        "returned": len(items),
        "filters": {
            "country": country,
            "type": ticket_type,
            "query": query_text,
            "origin": origin,
            "destination": destination,
            "age": age,
            "passengers": passengers,
            "date": date_raw,
        },
        "items": items,
        "countries": summary["countries"],
        "types": summary["types"],
    }


# ---------------------------------------------------------------------------
#  MCP JSON-RPC 2.0 jádro
# ---------------------------------------------------------------------------
class McpServer:
    """Bezstavový / relacemi řízený MCP JSON-RPC 2.0 router."""

    def __init__(self) -> None:
        self._inflight: dict[Any, asyncio.Task[Any]] = {}

    def _error(self, req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        return {"jsonrpc": "2.0", "id": req_id, "error": err}

    def _ok(self, req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def cancel_request(self, req_id: Any) -> None:
        task = self._inflight.get(req_id)
        if task is not None and not task.done():
            task.cancel()

    async def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Zpracuje jednu JSON-RPC 2.0 zprávu. Pro notifikace vrátí ``None``."""
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request")
        method = message.get("method")
        has_id = "id" in message
        req_id = message.get("id")
        if not isinstance(method, str):
            return self._error(req_id if has_id else None, -32600, "Invalid Request: missing method")

        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if not has_id:
                return None
            return self._error(req_id, -32602, "Invalid params: expected object")

        # Notifikace (bez id) – odpověď se neposílá.
        if not has_id:
            if method == "notifications/cancelled":
                self.cancel_request(params.get("requestId"))
            return None

        try:
            if method == "initialize":
                requested = params.get("protocolVersion")
                protocol = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
                return self._ok(req_id, {
                    "protocolVersion": protocol,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "vyhledavac-spoju",
                        "version": __version__,
                    },
                    "instructions": SERVER_INSTRUCTIONS,
                })

            if method == "ping":
                return self._ok(req_id, {})

            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOLS})

            if method == "tools/call":
                return await self._handle_tool_call(req_id, params)

            if method == "resources/list":
                return self._ok(req_id, {"resources": RESOURCES})

            if method == "resources/read":
                return self._handle_resource_read(req_id, params)

            if method == "prompts/list":
                return self._ok(req_id, {"prompts": PROMPTS})

            if method == "prompts/get":
                return self._handle_prompt_get(req_id, params)

            return self._error(req_id, -32601, f"Method not found: {method}")
        except asyncio.CancelledError:
            return self._error(req_id, -32800, "Request cancelled")
        except Exception as exc:  # noqa: BLE001
            log.exception("MCP chyba při metodě %s", method)
            return self._error(req_id, -32603, f"Internal error: {exc}")

    async def _handle_tool_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return self._error(req_id, -32602, "Invalid params: expected tool name and arguments object")

        known = {t["name"] for t in TOOLS}
        if name not in known:
            return self._error(req_id, -32602, f"Unknown tool: {name}")

        try:
            if name == "search_connections":
                data = await _tool_search(arguments, force_connections_only=False)
            elif name == "search_timetable":
                data = await _tool_search(arguments, force_connections_only=True)
            elif name == "search_stations":
                data = await _tool_stations(arguments)
            elif name == "price_calendar":
                data = await _tool_calendar(arguments)
            elif name == "list_providers":
                data = _providers_catalog()
            elif name == "european_discounts":
                data = _tool_european_discounts(arguments)
            else:  # pragma: no cover
                return self._error(req_id, -32602, f"Unknown tool: {name}")
        except ValueError as exc:
            return self._ok(req_id, {
                "content": [{"type": "text", "text": f"Chyba vstupu: {exc}"}],
                "isError": True,
            })
        except Exception as exc:  # noqa: BLE001
            log.exception("MCP nástroj %s selhal", name)
            return self._ok(req_id, {
                "content": [{"type": "text", "text": f"Chyba při volání {name}: {exc}"}],
                "isError": True,
            })

        return self._ok(req_id, {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
            "isError": False,
        })

    def _handle_resource_read(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        catalog = _providers_catalog()
        mapping = {
            "vyhledavac://providers": {"providers": catalog["providers"], "timetable_sources": catalog["timetable_sources"]},
            "vyhledavac://hacks": {"hacks": catalog["hacks"]},
            "vyhledavac://discount-cards": {
                "discount_cards": catalog["discount_cards"],
                "ids_systems": catalog["ids_systems"],
            },
        }
        if uri not in mapping:
            return self._error(req_id, -32602, f"Unknown resource URI: {uri}")
        return self._ok(req_id, {
            "contents": [{
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(mapping[uri], ensure_ascii=False, indent=2),
            }],
        })

    def _handle_prompt_get(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if name != "plan_trip":
            return self._error(req_id, -32602, f"Unknown prompt: {name}")
        args = params.get("arguments") or {}
        origin = str(args.get("origin") or "").strip() or "Praha"
        destination = str(args.get("destination") or "").strip() or "Vídeň"
        date = str(args.get("date") or "").strip()
        conn_only = str(args.get("connections_only") or "").lower() in ("true", "1", "ano", "yes")
        date_part = f" dne {date}" if date else ""
        if conn_only:
            text = (
                f"Najdi pomocí nástroje `search_timetable` spojení z {origin} do {destination}{date_part} "
                f"(pouze jízdní řád bez cen) a přehledně shrň nejbližší a nejrychlejší možnosti."
            )
        else:
            text = (
                f"Najdi pomocí nástroje `search_connections` spojení z {origin} do {destination}{date_part} "
                f"včetně cen a travel hacků. Přehledně porovnej nejlevnější, nejrychlejší a nejlepší poměr cena/čas."
            )
        return self._ok(req_id, {
            "description": "Plánování cesty přes Vyhledávač spojů",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        })


# ---------------------------------------------------------------------------
#  Transport 1: stdio (Claude Desktop, Claude Code, Antigravity)
# ---------------------------------------------------------------------------
async def serve_stdio(
    server: McpServer | None = None,
    *,
    stdin: Any = None,
    stdout: Any = None,
) -> None:
    """Spustí MCP server přes standardní vstup/výstup (JSON-RPC 2.0 po řádcích)."""
    srv = server or McpServer()
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer
    write_lock = asyncio.Lock()
    loop = asyncio.get_running_loop()
    tasks: set[asyncio.Task[Any]] = set()

    async def write_json(payload: dict[str, Any]) -> None:
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        async with write_lock:
            out_stream.write(line)
            out_stream.flush()

    async def dispatch_one(msg: Any) -> None:
        req_id = msg.get("id") if isinstance(msg, dict) and "id" in msg else None
        task = asyncio.current_task()
        if req_id is not None and task is not None:
            srv._inflight[req_id] = task
        try:
            response = await srv.handle_message(msg)
            if response is not None:
                await write_json(response)
        finally:
            if req_id is not None:
                srv._inflight.pop(req_id, None)

    while True:
        raw_line = await loop.run_in_executor(None, in_stream.readline)
        if not raw_line:
            break
        text = raw_line.decode("utf-8", errors="replace").strip() if isinstance(raw_line, (bytes, bytearray)) else str(raw_line).strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            await write_json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
            continue

        messages = parsed if isinstance(parsed, list) else [parsed]
        for msg in messages:
            t = asyncio.create_task(dispatch_one(msg))
            tasks.add(t)
            t.add_done_callback(tasks.discard)

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
#  Transport 2: Streamable HTTP (http://127.0.0.1:8766/mcp)
# ---------------------------------------------------------------------------
def _origin_allowed(origin: str | None) -> bool:
    """Ochrana lokálního HTTP MCP serveru proti DNS rebinding / cizím stránkám."""
    if not origin or origin == "null":
        return True
    low = origin.lower()
    return low.startswith(("http://127.0.0.1", "http://localhost", "https://127.0.0.1", "https://localhost"))


def make_http_server(
    host: str = "127.0.0.1",
    port: int = DEFAULT_HTTP_PORT,
    *,
    mcp_server: McpServer | None = None,
    runner: AsyncRunner | None = None,
) -> tuple[ThreadingHTTPServer, AsyncRunner]:
    """Vytvoří HTTP server s MCP koncovým bodem ``/mcp`` (Streamable HTTP)."""
    srv = mcp_server or McpServer()
    async_runner = runner or AsyncRunner()
    sessions: set[str] = set()
    sessions_lock = threading.Lock()

    class McpHttpHandler(BaseHTTPRequestHandler):
        server_version = "VyhledavacMCP/2"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - %s", self.address_string(), fmt % args)

        def _send_json(self, payload: Any, status: int = 200, session_id: str | None = None) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if session_id:
                self.send_header("Mcp-Session-Id", session_id)
            self.end_headers()
            self.wfile.write(data)

        def _check_origin(self) -> bool:
            if not _origin_allowed(self.headers.get("Origin")):
                self._send_json({"error": "Forbidden origin"}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_origin():
                return
            path = self.path.split("?", 1)[0]
            if path == "/health":
                return self._send_json({
                    "ok": True,
                    "server": "vyhledavac-spoju",
                    "version": __version__,
                    "transport": "streamable-http",
                    "endpoint": "/mcp",
                })
            if path == "/mcp":
                self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
                self.send_header("Allow", "POST, DELETE")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._check_origin():
                return
            path = self.path.split("?", 1)[0]
            if path != "/mcp":
                return self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            sid = self.headers.get("Mcp-Session-Id")
            if sid:
                with sessions_lock:
                    sessions.discard(sid)
            self._send_json({"ok": True})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_origin():
                return
            path = self.path.split("?", 1)[0]
            if path != "/mcp":
                return self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send_json(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid Content-Length"}},
                    HTTPStatus.BAD_REQUEST,
                )
            if length <= 0 or length > MAX_BODY_BYTES:
                return self._send_json(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Empty or oversized body"}},
                    HTTPStatus.BAD_REQUEST,
                )
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                return self._send_json(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                    HTTPStatus.BAD_REQUEST,
                )

            session_id = self.headers.get("Mcp-Session-Id")
            if isinstance(body, dict) and body.get("method") == "initialize" and not session_id:
                session_id = uuid.uuid4().hex
                with sessions_lock:
                    sessions.add(session_id)

            future = async_runner.submit(srv.handle_message(body))
            try:
                response = future.result(timeout=300)
            except Exception as exc:  # noqa: BLE001
                return self._send_json(
                    {"jsonrpc": "2.0", "id": body.get("id") if isinstance(body, dict) else None,
                     "error": {"code": -32603, "message": f"Internal error: {exc}"}},
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    session_id=session_id,
                )

            if response is None:
                self.send_response(HTTPStatus.ACCEPTED)
                if session_id:
                    self.send_header("Mcp-Session-Id", session_id)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(response, HTTPStatus.OK, session_id=session_id)

    httpd = ThreadingHTTPServer((host, port), McpHttpHandler)
    httpd.daemon_threads = True
    return httpd, async_runner


# ---------------------------------------------------------------------------
#  Generátor konfigurace pro Claude Desktop / Claude Code / Antigravity
# ---------------------------------------------------------------------------
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def build_client_configs(port: int = DEFAULT_HTTP_PORT) -> dict[str, Any]:
    """Vrátí hotové konfigurační úryvky pro Claude Desktop, Antigravity i Claude Code."""
    stdio_entry = mcp_install.server_entry()
    python = stdio_entry["command"]
    return {
        "stdio": {
            "mcpServers": {
                "vyhledavac-spoju": stdio_entry,
            },
        },
        "claudeDesktop": {
            "mcpServers": {
                "vyhledavac-spoju": stdio_entry,
            },
        },
        "antigravity": {
            "mcpServers": {
                "vyhledavac-spoju": stdio_entry,
            },
        },
        "http": {
            "mcpServers": {
                "vyhledavac-spoju": {
                    "serverUrl": f"http://127.0.0.1:{port}/mcp",
                },
            },
            "startCommand": f'"{python}" -m vyhledavac.mcp --http --port {port}',
        },
        "claudeCodeCommand": "claude " + " ".join(
            f'"{part}"' if set(part) & set(' \\()&') else part for part in mcp_install.claude_code_args()),
        "python": python,
        "cwd": str(repo_root()),
    }


def _print_config(target: str, port: int) -> None:
    configs = build_client_configs(port=port)
    if target == "claude-code":
        print(configs["claudeCodeCommand"])
        return
    if target == "http":
        print("# 1. Spusťte MCP HTTP server:")
        print(configs["http"]["startCommand"])
        print("\n# 2. Konfigurace MCP klienta (Antigravity / URL MCP klient):")
        print(json.dumps({"mcpServers": configs["http"]["mcpServers"]}, ensure_ascii=False, indent=2))
        return
    if target in ("claude", "antigravity"):
        label = "Claude Desktop (claude_desktop_config.json)" if target == "claude" else "Antigravity (mcp_config.json)"
        print(f"# {label}")
        print(json.dumps(configs["stdio"], ensure_ascii=False, indent=2))
        return
    print("# Claude Desktop (claude_desktop_config.json) / Antigravity (mcp_config.json):")
    print(json.dumps(configs["stdio"], ensure_ascii=False, indent=2))
    print("\n# Claude Code (CLI):")
    print(configs["claudeCodeCommand"])
    print("\n# Volitelně Streamable HTTP režim:")
    print(configs["http"]["startCommand"])


# ---------------------------------------------------------------------------
#  CLI vstupní bod
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vyhledavac-mcp",
        description="MCP server pro Vyhledávač spojů (Claude Desktop, Claude Code, Antigravity).",
    )
    parser.add_argument("--http", action="store_true",
                        help="spustit jako lokální Streamable HTTP MCP server na /mcp místo stdio")
    parser.add_argument("--host", default="127.0.0.1",
                        help="adresa pro HTTP režim (výchozí 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT,
                        help=f"port pro HTTP režim (výchozí {DEFAULT_HTTP_PORT})")
    parser.add_argument("--print-config", nargs="?", const="all",
                        choices=["all", "claude", "antigravity", "claude-code", "http"],
                        help="vypsat hotovou konfiguraci pro Claude Desktop / Antigravity / Claude Code a skončit")
    parser.add_argument("--install", action="store_true",
                        help="připojit server ke Claude Desktop a Claude Code na tomto počítači a skončit")
    parser.add_argument("-v", "--verbose", action="count", default=0,
                        help="podrobnější logy na stderr")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.print_config is not None:
        _print_config(args.print_config, args.port)
        return 0

    if args.install:
        return mcp_install.install()

    level = logging.WARNING if args.verbose == 0 else (logging.INFO if args.verbose == 1 else logging.DEBUG)
    # Všechny logy striktně na stderr – stdout patří výhradně JSON-RPC protokolu!
    logging.basicConfig(stream=sys.stderr, level=level, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_plugins()

    if args.http:
        httpd, runner = make_http_server(host=args.host, port=args.port)
        actual_port = httpd.server_address[1]
        print(f"Vyhledávač spojů MCP (Streamable HTTP): http://{args.host}:{actual_port}/mcp",
              file=sys.stderr, flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
            runner.stop()
        return 0

    try:
        asyncio.run(serve_stdio())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
