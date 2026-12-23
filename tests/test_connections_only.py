"""Testy režimu „pouze spojení (bez cen)“ napříč enginem, dopravci, filtry, CLI a webem."""

from __future__ import annotations

import datetime as dt
import json
import threading
import urllib.request
from decimal import Decimal

import pytest

from tests.conftest import at, make_journey
from vyhledavac import cli, idos
from vyhledavac.engine import SearchEngine, TIMETABLE_SOURCES
from vyhledavac.filters.base import FilterPipeline
from vyhledavac.hacks.base import TravelHack
from vyhledavac.models import Fare, FareStatus, Mode, ProviderResult, SearchQuery
from vyhledavac.providers.base import Provider
from vyhledavac.providers.city_transit import CityTransitProvider
from vyhledavac.providers.ids_idos import IdsIdosProvider
from vyhledavac.providers.obb import ObbProvider
from vyhledavac.providers.planner import PlannerProvider
from vyhledavac.web import server as web


class _StubProvider(Provider):
    def __init__(self, name: str, journeys=(), *, provides_prices: bool = True, **kw):
        super().__init__(**kw)
        self.name = name
        self.provides_prices = provides_prices
        self._journeys = list(journeys)
        self.called = 0

    async def search(self, query: SearchQuery):
        self.called += 1
        return list(self._journeys)


class _SpyHack(TravelHack):
    name = "spy_hack"
    label = "Spy"

    def __init__(self) -> None:
        self.called = 0

    async def find(self, query, base, leg_search):
        self.called += 1
        return [make_journey(provider="Hack", price=99)]


@pytest.mark.asyncio
async def test_engine_connections_only_skips_price_sellers_and_hacks():
    ids = _StubProvider("IDS", [make_journey(provider="IDS", dep=at(8), arr=at(10), price=250)])
    rj = _StubProvider("RegioJet", [make_journey(provider="RegioJet", dep=at(9), arr=at(11), price=199)])
    hack = _SpyHack()
    partials: list[ProviderResult] = []

    engine = SearchEngine([ids, rj], hacks=[hack])
    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8), connections_only=True, round_trip="day")
    result = await engine.search(q, on_partial=partials.append, sort_by="price", enable_hacks=True)

    assert ids.called == 1
    assert rj.called == 0
    assert hack.called == 0
    assert len(result.journeys) == 1
    assert result.journeys[0].price is None
    assert result.journeys[0].fares == []
    assert result.journeys[0].fare_status is FareStatus.UNKNOWN
    assert "round_trip" not in result.journeys[0].raw
    skipped = [r for r in partials if r.provider == "RegioJet"]
    assert skipped and skipped[0].skipped and "pouze spojení" in (skipped[0].error or "")


@pytest.mark.asyncio
async def test_engine_connections_only_runs_explicit_non_timetable_provider_without_fares():
    rj = _StubProvider("RegioJet", [make_journey(provider="RegioJet", dep=at(9), arr=at(11), price=199)])
    engine = SearchEngine([rj])
    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8), connections_only=True)
    result = await engine.search(q)

    assert rj.called == 1
    assert len(result.journeys) == 1
    assert result.journeys[0].price is None
    assert result.journeys[0].fares == []


def test_filters_behave_sensibly_in_connections_only_mode():
    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8),
                    window=dt.timedelta(hours=4), connections_only=True)
    inside = make_journey(provider="IDS", dep=at(9), arr=at(11))
    outside = make_journey(provider="IDS", dep=at(14), arr=at(16))

    pipe = FilterPipeline.from_spec([
        ("departure_window", {"hours": 4}),
        "price_backfill",
        "require_price",
    ])
    kept = pipe.apply([inside, outside], q)
    # Okno se nesmí zdvojnásobit jen proto, že chybí ceny, a require_price nesmí vše smazat.
    assert kept == [inside]


@pytest.mark.asyncio
async def test_ids_idos_connections_only_skips_pricing_and_returns_more_than_three(monkeypatch):
    provider = IdsIdosProvider()
    conns = [
        idos.IdosConnection(
            legs=[idos.IdosLeg(
                line=f"R {800 + i}", kind="rychlík", carrier="České dráhy",
                origin="Praha hl.n.", destination="Brno hl.n.",
                departure=at(8 + i), arrival=at(10 + i, 30),
            )],
            share_url=f"https://idos.cz/share/{i}",
        )
        for i in range(6)
    ]

    async def fake_idos(self, query):
        return conns

    async def fail_priced(self, query, conn):
        raise AssertionError("_priced nesmí být voláno v režimu connections_only")

    monkeypatch.setattr(IdsIdosProvider, "_idos", fake_idos)
    monkeypatch.setattr(IdsIdosProvider, "_priced", fail_priced)

    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8), connections_only=True)
    journeys = await provider.search(q)
    assert len(journeys) == 6
    assert all(j.price is None and j.fare_status is FareStatus.UNKNOWN for j in journeys)
    assert journeys[0].legs[0].mode is Mode.TRAIN


@pytest.mark.asyncio
async def test_obb_connections_only_skips_shop_offers(monkeypatch):
    provider = ObbProvider()
    shop_called = {"n": 0}

    async def fake_shop(self, query):
        shop_called["n"] += 1
        return []

    async def fake_timetable(self, query):
        return [make_journey(provider="ÖBB", dep=at(8), arr=at(12))]

    monkeypatch.setattr(ObbProvider, "_shop_offers", fake_shop)
    monkeypatch.setattr(ObbProvider, "_timetable", fake_timetable)

    q = SearchQuery(origin="Praha", destination="Vídeň", departure=at(8), connections_only=True)
    journeys = await provider.search(q)
    assert len(journeys) == 1
    assert shop_called["n"] == 0


@pytest.mark.asyncio
async def test_planner_connections_only_returns_all_itineraries_without_hack_plans(monkeypatch):
    provider = PlannerProvider()

    async def fake_places(self, name):
        return ["50.0,14.0" if name == "Praha" else "48.2,16.3"]

    itineraries = [
        {
            "legs": [{
                "mode": "RAIL",
                "startTime": f"2026-10-01T{6 + i:02d}:00:00Z",
                "endTime": f"2026-10-01T{10 + i:02d}:00:00Z",
                "from": {"name": "Praha hl.n.", "lat": 50.083, "lon": 14.435},
                "to": {"name": "Wien Hbf", "lat": 48.185, "lon": 16.377},
                "agencyName": "ČD",
                "routeShortName": f"rjet {70 + i}",
            }]
        }
        for i in range(5)
    ]

    async def fake_get_json(url, params=None, headers=None):
        assert params["numItineraries"] == 10
        return {"itineraries": itineraries}

    monkeypatch.setattr(PlannerProvider, "places", fake_places)
    monkeypatch.setattr(provider.client, "get_json", fake_get_json)

    q = SearchQuery(origin="Praha", destination="Vídeň", departure=at(8), connections_only=True)
    journeys = await provider.search(q)
    assert len(journeys) == 5
    assert all("plans" not in j.raw and not j.notes for j in journeys)


def test_city_transit_connections_only_omits_fares():
    from vyhledavac import city

    provider = CityTransitProvider()
    trip = city.trip("Vídeň, Stephansplatz", "Vídeň, Praterstern")
    assert trip is not None
    it = {
        "legs": [{
            "mode": "SUBWAY",
            "startTime": "2026-10-01T06:00:00Z",
            "endTime": "2026-10-01T06:10:00Z",
            "from": {"name": "Stephansplatz", "lat": 48.208, "lon": 16.373},
            "to": {"name": "Praterstern", "lat": 48.218, "lon": 16.392},
            "agencyName": "Wiener Linien",
            "routeShortName": "U1",
        }]
    }
    q_conn = SearchQuery(origin="Vídeň, Stephansplatz", destination="Vídeň, Praterstern",
                         departure=at(8), connections_only=True)
    q_price = SearchQuery(origin="Vídeň, Stephansplatz", destination="Vídeň, Praterstern",
                          departure=at(8), connections_only=False)
    j_conn = provider.to_journey(it, q_conn, trip)
    j_price = provider.to_journey(it, q_price, trip)
    assert j_conn is not None and j_conn.price is None and not j_conn.fares
    assert j_price is not None and j_price.price is not None


def test_cli_bez_cen_flag_and_render(capsys):
    parser = cli.build_parser()
    args = parser.parse_args(["Praha", "Brno", "--bez-cen", "--only-priced", "--max-price", "500"])
    assert args.connections_only is True
    specs = cli.build_filters(args)
    names = [s[0] if isinstance(s, tuple) else s for s in specs]
    assert "max_price" not in names
    assert "require_price" not in names
    assert "price_backfill" not in names

    from vyhledavac.models import SearchResult

    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8), connections_only=True)
    res = SearchResult(query=q, journeys=[make_journey(provider="IDS", dep=at(8), arr=at(10, 30))])
    cli.render(res, as_json=False)
    out = capsys.readouterr().out
    assert "CENA" not in out
    assert "CENOVÝ PŘEHLED" not in out
    assert "režim bez cen" in out


def test_web_connections_only_parse_and_session():
    q = web.parse_query({"from": "Praha", "to": "Brno", "date": "2026-10-15", "time": "08:00",
                         "age": 30, "isic": True, "roundTrip": "day", "connectionsOnly": True})
    assert q.connections_only is True
    assert q.round_trip is None

    session = web.SearchSession(q, ["RegioJet", "IDS"], ["split_ticket", "ids_ticket"])
    snap = json.loads(session.snapshot)
    assert snap["query"]["connectionsOnly"] is True
    assert session.hacks == []
    # V režimu bez cen se nezobrazují zbytečná cenová/slevová varování (ISIC apod.)
    assert not any(p["provider"] in ("ISIC", "Jízdenky IDS") for p in snap["problems"])
    assert web._skip_detail("režim pouze spojení (bez cen) – stačí jízdní řády") == "bez cen"
