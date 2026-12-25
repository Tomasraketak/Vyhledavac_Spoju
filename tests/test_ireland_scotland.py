"""Irish Rail, Citylink a Scottish Citylink – nahrané odpovědi, bez sítě."""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from vyhledavac import buy_at, stations
from vyhledavac.cache import MemoryCache
from vyhledavac.errors import StationNotFoundError
from vyhledavac.hacks.idos_complete import _query_name, sellers_for
from vyhledavac.models import DEFAULT_TZ, FareStatus, Journey, Leg, Mode, Passenger, SearchQuery
from vyhledavac.providers import citylink, irish_rail
from vyhledavac.providers._hafas import NoConnectionError

from vyhledavac.registry import load_plugins

from replay import install

load_plugins()

DATA = Path(__file__).parent / "data"


def query(origin, destination, *ages, hour=8):
    return SearchQuery(origin=origin, destination=destination,
                       departure=dt.datetime(2027, 1, 19, hour, tzinfo=DEFAULT_TZ),
                       passengers=tuple(Passenger(age=a) for a in ages or (30,)))


def test_irish_rail_prices(monkeypatch):
    install(monkeypatch, DATA / "irishrail_dublin_cork.json.gz")
    provider = irish_rail.IrishRailProvider(cache=MemoryCache())
    journeys = asyncio.run(provider.search(query("Dublin", "Cork")))
    first = min(journeys, key=lambda j: j.departure)
    assert first.departure.hour == 7 and first.departure.utcoffset() is not None
    assert first.fare_status is FareStatus.PRICED
    assert min(f.amount for f in first.fares) == Decimal("21.49")
    # tarify výměna ne/částečně/plně – ne 1. třída ani ceny sousedních dnů
    assert 1 <= len({f.tariff for f in first.fares}) <= 3
    assert not any(ch.isdigit() for f in first.fares for ch in f.tariff)
    assert first.deep_link.startswith("https://booking.cf.irishrail.ie/")
    assert len(first.legs[0].stops) > 3                      # zastávky pro lomené jízdenky


def test_irish_rail_fare_for_part_of_the_way_is_ignored():
    provider = irish_rail.IrishRailProvider(cache=MemoryCache())
    fares = {"fSecRefX": 0, "tSecRefX": 0, "fareL": [{"dtl": "NF", "name": "No Flexible",
                                                       "price": {"amount": 1000, "currency": "EUR"}}]}
    journey = Journey(provider="IrishRail", legs=[], raw={"conn": {"secL": [{}, {}], "trfRes": {"fareSetL": [fares]}}})
    provider.price(journey)
    assert not journey.fares and journey.fare_status is FareStatus.UNKNOWN
    fares["tSecRefX"] = 1
    provider.price(journey)
    assert journey.fares[0].amount == 10


def test_irish_rail_travellers_and_area():
    group = tuple(Passenger(age=a) for a in (40, 15, 3))
    assert irish_rail.travellers(group) == [{"type": "E"}, {"type": "K"}]
    assert irish_rail.on_network("Belfast") and irish_rail.on_network("Sligo")
    assert not irish_rail.on_network("London") and not irish_rail.on_network("Glasgow")
    provider = irish_rail.IrishRailProvider(cache=MemoryCache())
    with pytest.raises(StationNotFoundError):
        asyncio.run(provider.search(query("Dublin", "Praha")))


def test_irish_rail_without_connection_is_not_an_error(monkeypatch):
    async def location(self, name, near_km=None, town=None):
        return {"lid": name}

    async def nothing(self, method, request):
        raise NoConnectionError("IrishRail", "nic")

    monkeypatch.setattr(irish_rail.HafasClient, "find_location", location)
    monkeypatch.setattr(irish_rail.HafasClient, "call", nothing)
    assert asyncio.run(irish_rail.IrishRailProvider(cache=MemoryCache()).search(query("Dublin", "Ennis"))) == []


def test_citylink_ireland(monkeypatch):
    install(monkeypatch, DATA / "citylink_dublin_galway.json.gz")
    journeys = asyncio.run(citylink.CitylinkProvider(cache=MemoryCache()).search(query("Dublin", "Galway", hour=18)))
    first = min(journeys, key=lambda j: j.departure)
    assert first.departure == dt.datetime(2027, 1, 19, 17, 15, tzinfo=dt.timezone.utc)
    assert first.arrival - first.departure == dt.timedelta(hours=2, minutes=30)
    assert first.legs[0].mode is Mode.BUS and first.legs[0].line == "761"
    assert first.fares[0].amount == Decimal("18") and first.fares[0].currency == "EUR"


def test_scottish_citylink(monkeypatch):
    install(monkeypatch, DATA / "citylink_glasgow_inverness.json.gz")
    journeys = asyncio.run(citylink.ScottishCitylinkProvider(cache=MemoryCache()).search(
        query("Glasgow", "Inverness")))
    assert journeys and all(j.fare_status is FareStatus.PRICED for j in journeys)
    assert journeys[0].fares[0].amount == Decimal("26.7") and journeys[0].fares[0].currency == "GBP"
    assert any(j.transfers == 1 for j in journeys)


def test_citylink_group_price_unknown_part_and_midnight():
    provider = citylink.CitylinkProvider(cache=MemoryCache())
    part = {"service": "761", "travelMode": "Bus", "walkLinkInd": "N", "originDescription": "A",
            "destDescription": "B", "departDate": "2027-01-19", "departTime": "22:45:00",
            "arriveDate": "2027-01-19", "arriveTime": "01:15:00"}
    raw = {"available": True, "journeys": [part], "fares": [
        {"fareClass": "ADULT", "priceWithoutIns": 36, "currency": "EUR"},
        {"fareClass": "CHILD", "priceWithoutIns": 13.5, "currency": "EUR"}]}
    journey = provider.to_journey(raw)
    assert journey.fares[0].amount == Decimal("49.5")
    assert journey.arrival - journey.departure == dt.timedelta(hours=2, minutes=30)
    raw["fares"][1]["priceWithoutIns"] = None                # cena jen za část skupiny se nebere
    assert not provider.to_journey(raw).fares
    raw["available"] = False
    assert provider.to_journey(raw).fare_status is FareStatus.SOLD_OUT


def test_citylink_picks_main_stop():
    stops = [{"code": c, "name": n, "lat": None, "lon": None} for c, n in (
        ("1", "Dublin Airport"), ("2", "Dublin City"), ("3", "Glasgow Buchanan Bus Station"),
        ("4", "Glasgow Airport"), ("5", "Manchester Airport"), ("6", "Manchester"))]
    assert [citylink.pick_stop(p, stops)["code"] for p in
            ("Dublin", "Dublin Airport", "Glasgow", "Manchester", "Manchester Airport")] == ["2", "1", "3", "6", "5"]
    assert citylink.pick_stop("Sligo", stops) is None


def test_new_sellers_are_asked_only_where_they_run():
    when = dt.datetime(2027, 1, 19, 8, tzinfo=DEFAULT_TZ)

    def asked(a, b, mode):
        return set(sellers_for(a, b, [Leg(a, b, when, when + dt.timedelta(hours=2), mode, "", "x")])[0])

    assert {"IrishRail", "Citylink"} <= asked("Dublin", "Galway", Mode.BUS)
    train = asked("Dublin", "Galway", Mode.TRAIN)
    assert "IrishRail" in train and "Citylink" not in train
    assert "ScottishCitylink" in asked("Glasgow", "Inverness", Mode.BUS)
    assert not {"IrishRail", "Citylink", "ScottishCitylink"} & asked("Praha", "Wien", Mode.BUS)


@pytest.mark.parametrize("name, lat, lon, expected", [
    ("Burgh Quay", 53.347, -6.257, "Dublin, Burgh Quay"),
    ("Bus Station", 57.4805, -4.2235, "Inverness, Bus Station"),     # ne česká obec Buš
    ("Sol", 40.4168, -3.7034, "Madrid, Sol"),
    ("Galway Ceannt", 53.2736, -9.047, "Galway Ceannt"),
    ("Praha hl.n.", 50.083, 14.435, "Praha hl.n."),
    ("Aš", 50.22, 12.19, "Aš"),                                      # u hranic české jméno platí
    ("Bus Station", None, None, "Bus Station"),
])
def test_stop_gets_its_town(name, lat, lon, expected):
    assert stations.with_town(name, lat, lon) == expected


def test_where_to_buy():
    when = dt.datetime(2027, 1, 19, 8, tzinfo=DEFAULT_TZ)

    def leg(carrier, mode=Mode.TRAIN):
        return Leg("A", "B", when, when, mode, carrier, "x")

    assert buy_at.shops([leg("Avanti West Coast"), leg("ScotRail"), leg("VR")]) == {
        "britských vlaků": "nationalrail.co.uk", "vlaků VR": "vr.fi"}
    assert "alsa.com" in buy_at.note([leg("ALSA", Mode.BUS)])
    assert buy_at.note([leg("Northern Bus Co", Mode.BUS), leg("Vy"), leg("VRR"), leg("Citylink", Mode.BUS)]) is None


def test_airport_stays_in_the_question():
    assert _query_name("Dublin, Airport Zone 10", True) == "Dublin Airport"
    assert _query_name("Dublin, Burgh Quay", True) == "Dublin"
    assert _query_name("Wien Flughafen", True) != "Wien Airport"


def test_renfe_finds_station_of_a_town_with_a_longer_name():
    from vyhledavac.providers.renfe import pick_station

    known = [{"code": "1", "name": "MIERES-PUENTE"}, {"code": "2", "name": "OVIEDO"},
             {"code": "3", "name": "ARANDA DE DUERO"}, {"code": "4", "name": "ARANDA NORTE"}]
    assert pick_station("Mieres del Camino", known)["code"] == "1"
    assert pick_station("Santa de Oviedo", known) is None
    known.append({"code": "5", "name": "VILANOVA DE LA BARCA"})
    assert pick_station("San Andrés de la Barca", known) is None


def test_flixbus_prices_finnish_buses():
    when = dt.datetime(2027, 1, 19, 9, tzinfo=DEFAULT_TZ)
    leg = Leg("Rauma", "Vaasa", when, when + dt.timedelta(hours=3), Mode.BUS, "FlixBus Finland Oy", "Bus 3001")
    assert "FlixBus" in sellers_for("Rauma", "Vaasa", [leg])[0]


def test_flixbus_keeps_asked_time(monkeypatch, journey_factory):
    from vyhledavac.providers.flixbus import FlixBusProvider

    def at(hour):
        return dt.datetime(2027, 1, 19, hour, tzinfo=DEFAULT_TZ)

    async def city(self, place, hint=None):
        return place, place

    async def call(self, *args):
        return {"trips": [{"results": {"a": at(5), "b": at(9), "c": at(21)}}]}

    monkeypatch.setattr(FlixBusProvider, "resolve_city", city)
    monkeypatch.setattr(FlixBusProvider, "_call", call)
    monkeypatch.setattr(FlixBusProvider, "_to_journey", lambda self, raw, *a: journey_factory(
        dep=raw, arr=raw + dt.timedelta(hours=2), price=100))
    found = asyncio.run(FlixBusProvider(cache=MemoryCache()).search(query("Glasgow", "Inverness", hour=8)))
    assert [j.departure.hour for j in found] == [9]         # okno je 12 hodin od zadaného času


def test_irish_rail_station_must_be_in_the_town(monkeypatch):
    async def call(self, method, request):
        return {"match": {"locL": [{"name": "Navan Road Parkway", "lid": "x",
                                    "crd": {"x": -6345917, "y": 53377704}}]}}

    monkeypatch.setattr(irish_rail.HafasClient, "call", call)
    with pytest.raises(StationNotFoundError):
        asyncio.run(irish_rail.IrishRailProvider(cache=MemoryCache()).search(query("Navan", "Dublin")))
