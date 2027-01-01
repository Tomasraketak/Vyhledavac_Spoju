"""Testy katalogu evropských jízdenek a slev (602 záznamů z 31 zemí)."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import pytest

from tests.conftest import at, make_journey
from vyhledavac import cli, eu_tickets, mcp, money, round_trip
from vyhledavac.hacks.cd_europe import RegionalPassHack
from vyhledavac.models import DEFAULT_TZ, Leg, Mode, Passenger, SearchQuery, SearchResult
from vyhledavac.web import server as web


# ---- načtení katalogu a převod měn ------------------------------------------
def test_catalog_loads_all_602_tickets_and_converts_all_currencies():
    tickets = eu_tickets.load_tickets()
    assert len(tickets) == 602

    summary = eu_tickets.catalog_summary()
    assert summary["total"] == 602
    assert len(summary["countries"]) == 31
    assert len(summary["types"]) == 13

    conv = money.get_converter()
    missing_fx = set()
    for t in tickets:
        if t.currency and t.currency != "CZK":
            if conv.to_czk(Decimal("10"), t.currency) is None:
                missing_fx.add(t.currency)
    assert missing_fx == set()


# ---- cenové modely, změny cen a oprávněnost ---------------------------------
def test_pricing_models_and_price_changes():
    by_id = {t.id: t for t in eu_tickets.load_tickets()}

    # 1. price_changes: Turista Plzeňskem 140 Kč v roce 2026 -> 160 Kč od 2027-01-01
    idpk = by_id["cz-idpk-turista-1os"]
    pax1 = (Passenger(age=30),)
    assert idpk.price_for(pax1, dt.datetime(2026, 12, 31, 9, 0, tzinfo=DEFAULT_TZ)) == Decimal("140")
    assert idpk.price_for(pax1, dt.datetime(2027, 1, 2, 9, 0, tzinfo=DEFAULT_TZ)) == Decimal("160")

    # 2. flat_group: Hessenticket stojí stejně pro 1 i 5 osob
    hessen = by_id["de-he-hessenticket"]
    assert hessen.price_for((Passenger(age=30),), at(10)) == Decimal("43.5")
    assert hessen.price_for(tuple(Passenger(age=30) for _ in range(5)), at(10)) == Decimal("43.5")

    # 3. free_travel + věkový limit: Maďarsko 65+ a děti < 14
    hu_sen = by_id["hu-free-65plus"]
    assert hu_sen.eligible_passengers((Passenger(age=66),)) is True
    assert hu_sen.eligible_passengers((Passenger(age=30),)) is False
    assert hu_sen.price_for((Passenger(age=66),), at(10)) == Decimal("0")

    hu_kid = by_id["hu-free-under14"]
    assert hu_kid.eligible_passengers((Passenger(age=10),)) is True
    assert hu_kid.eligible_passengers((Passenger(age=16),)) is False

    # 4. by_group_size: roste podle velikosti skupiny
    bgs = next(t for t in eu_tickets.load_tickets() if t.price_model == "by_group_size" and t.foreigners is not False)
    p1 = bgs.price_for((Passenger(age=30),), at(10))
    p2 = bgs.price_for((Passenger(age=30), Passenger(age=30)), at(10))
    assert p1 is not None and p2 is not None and p2 >= p1

    # 5. slevová karta pro seniory vs mládež
    dorada = by_id["es-renfe-tarjeta-dorada-1y"]
    assert dorada.eligible_passengers((Passenger(age=62),)) is True
    assert dorada.eligible_passengers((Passenger(age=30),)) is False

    joven_cards = [t for t in eu_tickets.load_tickets() if "joven" in t.name.lower()]
    for card in joven_cards:
        assert card.eligible_passengers((Passenger(age=62),)) is False


def test_geographic_precision_guards():
    by_id = {t.id: t for t in eu_tickets.load_tickets()}

    # Graz Zone 101 nesmí pokrývat celé Štýrsko (Leoben je mimo zónu 101)
    graz_101 = next(t for t in eu_tickets.load_tickets() if "Zone 101" in t.name and t.country == "AT")
    assert graz_101.covers_place("Graz Hbf") is True
    assert graz_101.covers_place("Leoben Hbf") is False

    # Frankfurt (Oder) nesmí odpovídat Frankfurt (Main)
    f_oder_tickets = [
        t for t in eu_tickets.load_tickets()
        if any("frankfurt oder" in p for p in t.place_tokens)
        and not any("frankfurt main" in p or p == "frankfurt" for p in t.place_tokens)
    ]
    assert f_oder_tickets
    for t in f_oder_tickets:
        assert t.covers_place("Frankfurt (Main) Hbf") is False

    # EgroNet nesmí pokrýt Erfurt -> Weimar
    egronet = next(t for t in eu_tickets.load_tickets() if "EgroNet" in t.name)
    assert egronet.covers_place("Erfurt Hbf") is False


def _journey_with_carrier(*, provider: str, origin: str, destination: str, dep: dt.datetime,
                          arr: dt.datetime, price: int, line: str, carrier: str):
    j = make_journey(provider=provider, origin=origin, destination=destination, dep=dep, arr=arr,
                     price=price, line=line)
    j.legs[0].carrier = carrier
    return j


# ---- RegionalPassHack a round_trip integrace --------------------------------
@pytest.mark.asyncio
async def test_regional_pass_hack_prices_new_eu_tickets():
    hack = RegionalPassHack()

    async def search(q, allow_browser=False, only=None):
        return []

    # 1. Hessenticket pro regionální vlak Frankfurt (Main) -> Kassel (v sobotu)
    sat = dt.datetime(2026, 10, 10, 10, 0, tzinfo=DEFAULT_TZ)
    j_hessen = _journey_with_carrier(
        provider="DB", origin="Frankfurt (Main) Hbf", destination="Kassel Hbf",
        dep=sat, arr=sat + dt.timedelta(hours=2), price=2200,
        line="RE 30", carrier="DB Regio",
    )
    q_hessen = SearchQuery(
        origin="Frankfurt (Main) Hbf", destination="Kassel Hbf",
        departure=sat, passengers=(Passenger(age=30), Passenger(age=30)),
    )
    found = await hack.find(q_hessen, [j_hessen], search)
    assert any("Hessenticket" in j.provider for j in found)

    # 2. Maďarsko zdarma pro seniora 65+: Budapest -> Szeged = 0 Kč
    j_hu = _journey_with_carrier(
        provider="MÁV", origin="Budapest-Nyugati", destination="Szeged",
        dep=sat, arr=sat + dt.timedelta(hours=2, minutes=20), price=350,
        line="IC 702", carrier="MÁV",
    )
    q_hu = SearchQuery(
        origin="Budapest-Nyugati", destination="Szeged",
        departure=sat, passengers=(Passenger(age=68),),
    )
    found_hu = await hack.find(q_hu, [j_hu], search)
    free_hu = [j for j in found_hu if j.price == Decimal("0")]
    assert free_hu, "Senior 65+ v Maďarsku by měl dostat 0 Kč variantu"

    # 3. Polsko (všední den): Małopolski Bilet Zintegrowany 24h pro Kraków -> Zakopane (KMŁ)
    wed = dt.datetime(2026, 10, 14, 10, 0, tzinfo=DEFAULT_TZ)
    j_pl = _journey_with_carrier(
        provider="PKP", origin="Kraków Główny", destination="Zakopane",
        dep=wed, arr=wed + dt.timedelta(hours=2, minutes=30), price=600,
        line="R 30511", carrier="Koleje Małopolskie",
    )
    q_pl = SearchQuery(
        origin="Kraków Główny", destination="Zakopane",
        departure=wed, passengers=(Passenger(age=30),),
    )
    found_pl = await hack.find(q_pl, [j_pl], search)
    # levnější je Wspólny Bilet Samorządowy (59 zł) než Małopolski Bilet Zintegrowany (65 zł)
    assert [j.provider for j in found_pl] == ["Wspólny Bilet Samorządowy (WBS)"]


def test_round_trip_uses_eu_catalog_ticket():
    sat = dt.datetime(2026, 10, 10, 9, 0, tzinfo=DEFAULT_TZ)
    j = _journey_with_carrier(
        provider="ČD", origin="Plzeň hl.n.", destination="Klatovy",
        dep=sat, arr=sat + dt.timedelta(minutes=55), price=110,
        line="Os 7504", carrier="České dráhy",
    )
    q = SearchQuery(
        origin="Plzeň hl.n.", destination="Klatovy",
        departure=sat, passengers=(Passenger(age=30),), round_trip="day",
    )
    rt = round_trip.compute(j, q)
    assert rt is not None
    # Zpáteční by stála 220 Kč, Turista Plzeňskem (24h) stojí 140 Kč -> úspora 80 Kč
    assert rt["price"] <= Decimal("140")
    assert any("Turista Plzeňskem" in step for step in rt["how"])


# ---- kontextové nabídky a payback slevových karet ---------------------------
def test_match_offers_discount_card_payback_and_filtering():
    sat = dt.datetime(2026, 10, 10, 10, 0, tzinfo=DEFAULT_TZ)
    # Senior 65+ ve Španělsku, drahá jízdenka (2000 Kč): Tarjeta Dorada stojí 6 € (~150 Kč) a dává 25-40 % slevu -> vyplatí se hned
    j_es = _journey_with_carrier(
        provider="Renfe", origin="Madrid Puerta de Atocha", destination="Barcelona Sants",
        dep=sat, arr=sat + dt.timedelta(hours=2, minutes=45), price=2000,
        line="AVE 3080", carrier="Renfe",
    )
    q_es = SearchQuery(
        origin="Madrid", destination="Barcelona",
        departure=sat, passengers=(Passenger(age=65),),
    )
    offers = eu_tickets.match_offers(q_es, [j_es])
    dorada = next((o for o in offers if o["id"] == "es-renfe-tarjeta-dorada-1y"), None)
    assert dorada is not None
    assert dorada["paysBackNow"] is True
    assert dorada["estimatedSavingCzk"] and dorada["estimatedSavingCzk"] > 0

    # Pro 30letého cestujícího se Tarjeta Dorada nesmí nabídnout
    q_es_30 = SearchQuery(
        origin="Madrid", destination="Barcelona",
        departure=sat, passengers=(Passenger(age=30),),
    )
    offers_30 = eu_tickets.match_offers(q_es_30, [j_es])
    assert not any(o["id"] == "es-renfe-tarjeta-dorada-1y" for o in offers_30)


# ---- Web API, CLI a MCP integrace -------------------------------------------
def test_web_meta_and_catalog_search():
    app = web.WebApp()
    meta = app.meta()
    assert meta["euTickets"]["total"] == 602
    assert len(meta["euTickets"]["countries"]) == 31

    ch_cards = eu_tickets.search_catalog(country="CH", ticket_type="discount_card", query_text="Halbtax")
    assert any("Halbtax" in it["name"] for it in ch_cards)


def test_cli_slevy_and_render_offers(capsys):
    parser = cli.build_parser()
    args = parser.parse_args(["--slevy", "CH", "--limit", "5"])
    cli.print_eu_discounts(args)
    out = capsys.readouterr().out
    assert "EVROPSKÉ JÍZDENKY A SLEVY" in out
    assert "[CH]" in out

    # JSON režim --slevy
    args_json = parser.parse_args(["--slevy", "Halbtax", "--json", "--limit", "5"])
    cli.print_eu_discounts(args_json)
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["total"] == 602
    assert any("Halbtax" in it["name"] for it in payload["items"])

    # Výpis kontextových nabídek v render()
    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8))
    j = make_journey(provider="RegioJet", dep=at(8), arr=at(10, 30), price=250)
    res = SearchResult(
        query=q,
        journeys=[j],
        offers=[{
            "id": "demo", "name": "Demo Sleva", "country": "CZ", "countryName": "Česko",
            "issuer": "ČD", "type": "discount_card", "typeLabel": "Slevová karta",
            "currency": "CZK", "price": 490.0, "priceLabel": "490 Kč", "priceCzk": 490.0,
            "discountPercent": 25.0, "discountAppliesTo": None, "estimatedSavingCzk": 63.0,
            "paysBackNow": False, "area": "Česko", "note": "25 % sleva", "cardRequired": None,
            "url": "https://www.cd.cz", "confidence": "high", "routeMatch": "country",
        }],
    )
    cli.render(res, as_json=False)
    rendered = capsys.readouterr().out
    assert "EVROPSKÉ SLEVY A JÍZDENKY PRO TUTO TRASU" in rendered
    assert "Demo Sleva" in rendered


@pytest.mark.asyncio
async def test_mcp_european_discounts_tool():
    srv = mcp.McpServer()
    resp = await srv.handle_message({
        "jsonrpc": "2.0", "id": 99, "method": "tools/call",
        "params": {
            "name": "european_discounts",
            "arguments": {"country": "DE", "query": "Hessen", "passengers": 3, "limit": 10},
        },
    })
    assert resp["result"]["isError"] is False
    data = json.loads(resp["result"]["content"][0]["text"])
    assert data["total_in_catalog"] == 602
    assert any(it["id"] == "de-he-hessenticket" for it in data["items"])
