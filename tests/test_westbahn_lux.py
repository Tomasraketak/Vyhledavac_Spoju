"""WESTbahn a Lux Express – nahrané odpovědi, bez sítě."""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from vyhledavac.cache import MemoryCache
from vyhledavac.errors import StationNotFoundError
from vyhledavac.models import DEFAULT_TZ, DiscountCard, FareStatus, Passenger, SearchQuery
from vyhledavac.providers import lux_express, westbahn

from replay import install

DATA = Path(__file__).parent / "data"


def query(origin, destination, *ages, **kwargs):
    return SearchQuery(origin=origin, destination=destination,
                       departure=dt.datetime(2027, 1, 20, 8, tzinfo=DEFAULT_TZ),
                       passengers=tuple(Passenger(age=a) for a in ages or (30,)), **kwargs)


def test_westbahn_vienna_salzburg(monkeypatch):
    install(monkeypatch, DATA / "westbahn_wien_salzburg.json.gz")
    provider = westbahn.WestbahnProvider(cache=MemoryCache())
    found = asyncio.run(provider.search(query("Vídeň", "Salzburg")))
    assert len(found) > 10 and [j.departure for j in found] == sorted(j.departure for j in found)
    first = found[0]
    assert first.fare_status is FareStatus.PRICED and first.fares[0].currency == "EUR"
    assert first.legs[0].line.startswith("WB ") and len(first.legs[0].stops) > 5
    assert first.legs[0].origin == "Wien Westbahnhof" and first.legs[0].destination == "Salzburg Hbf"
    assert all(f.amount > 0 for j in found for f in j.fares)
    with pytest.raises(StationNotFoundError):
        asyncio.run(provider.search(query("Vídeň", "Praha")))


def test_westbahn_family_price():
    people = tuple(Passenger(age=a) for a in (30, 30, 10, 4))
    assert westbahn.group_price(Decimal("10"), Decimal(3), people) == (Decimal(23), "")
    total, note = westbahn.group_price(Decimal("10"), None, people)          # spoj bez dětské ceny
    assert total == 30 and "děti" in note
    total, note = westbahn.group_price(Decimal("10"), Decimal(3), (Passenger(age=10),))
    assert total == 10 and "bez dospělého" in note
    six = tuple(Passenger(age=a) for a in (30, 7, 8, 9, 10, 11))             # pátá už za plnou cenu
    assert westbahn.group_price(Decimal("10"), Decimal(3), six)[0] == 32


def test_lux_express_riga_tallinn(monkeypatch):
    install(monkeypatch, DATA / "lux_riga_tallinn.json.gz")
    found = asyncio.run(lux_express.LuxExpressProvider(cache=MemoryCache()).search(query("Riga", "Tallinn")))
    first = found[0]
    assert str(first.departure.tzinfo) == "Europe/Riga" and first.departure.hour == 10
    assert (first.arrival - first.departure) == dt.timedelta(hours=4, minutes=35)
    assert {f.tariff: f.amount for f in first.fares} == {"Campaign": Decimal("14.9"), "Regular": Decimal("18.0")}


def test_lux_express_fare_classes():
    student = Passenger(age=20, cards=(DiscountCard.ISIC,))
    q = SearchQuery(origin="Riga", destination="Tallinn", departure=dt.datetime(2027, 1, 20, tzinfo=DEFAULT_TZ),
                    passengers=(Passenger(age=30), Passenger(age=10), Passenger(age=20), student, Passenger(age=70)))
    assert lux_express.fare_classes(q) == {"ADULT": 1, "CHILDREN": 1, "THE_YOUNG": 1, "STUDENTS": 1, "THE_ELDERLY": 1}


def test_lux_express_prefers_main_station_in_the_right_country():
    cities = [{"BusStops": [{"BusStopId": 1, "BusStopName": "Riga Airport", "CountryName": "Latvia"},
                            {"BusStopId": 2, "BusStopName": "Riga Coach Station", "CountryName": "Latvia"}]}]
    assert lux_express.pick_stop("Riga", cities)["id"] == 2
    assert lux_express.pick_stop("Riga Airport", cities)["id"] == 1
    assert lux_express.pick_stop("Praha", cities) is None


@pytest.mark.parametrize("origin,destination", [("Praha", "Brno"), ("Praha", "Vídeň"), ("Riga", "Paris")])
def test_lux_express_is_not_asked_elsewhere(origin, destination):
    with pytest.raises(StationNotFoundError):                 # bez jediného dotazu na web
        asyncio.run(lux_express.LuxExpressProvider(cache=MemoryCache()).search(query(origin, destination)))
