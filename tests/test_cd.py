"""ČD přes JSON: celý průchod hledáním nad zachycenou odpovědí cd.cz (24. 12. 2026)."""

import datetime as dt
import gzip
import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from vyhledavac.cache import MemoryCache
from vyhledavac.models import DEFAULT_TZ, LEG_RESULTS, DiscountCard, FareStatus, Mode, Passenger, SearchQuery
from vyhledavac.providers import cd

DATA = json.loads(gzip.decompress((Path(__file__).parent / "data" / "cd_results.json.gz").read_bytes()))
STATIONS = {
    "Praha": [("Praha hl.n.", "100003", "stanice, okres Praha, vlaky, autobusy"),
              ("Praha", "1", "obec, okres Praha, vlaky, autobusy")],
    "Brno": [("Brno", "1", "obec, okres Brno-město, vlaky"),
             ("Brno hl.n.", "100003", "stanice, okres Brno-město, vlaky")],
}


class FakeCd:
    """Server cd.cz: relace, token, výsledky, ceny a další stránka."""

    def __init__(self, sold_out=(), broken=()):
        self.sold_out, self.broken = set(sold_out), set(broken)
        self.searches, self.prices, self.pages = [], [], 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        if url.path.endswith("ACEConnection"):
            found = STATIONS.get(parse_qs(url.query)["prefixText"][0], [])
            items = [{"selectedText": t, "text": t, "description": d, "value": v} for t, v, d in found]
            return httpx.Response(200, text=f"cb({json.dumps(items)})")
        if request.method == "GET" and "/spojeni-tam/" in url.path:
            return httpx.Response(200, text='<input name="__RequestVerificationToken" type="hidden" value="tok2" />'
                                            f"<script>var model = {json.dumps(DATA['model'])};</script>")
        if request.method == "GET":
            return httpx.Response(200, text='<input name="__RequestVerificationToken" type="hidden" value="tok1" />')
        if url.path.endswith("/spojeni-a-jizdenka/"):
            assert request.headers["X-RequestToken-CD"] == "tok1"
            self.searches.append(json.loads(request.content))
            return httpx.Response(200, json={"guid": "g-1", "passengersToSpecifyAge": []})
        form = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        assert form["__RequestVerificationToken"] == "tok2" and form["model[guid]"] == "g-1"
        if url.path.endswith("GetConnListPrice/"):
            conn = int(form["model[loadPrices][0][connID]"])
            self.prices.append(conn)
            if conn in self.broken:
                return httpx.Response(400, text="chyba")
            price = {**DATA["price"], **({"soldOut": True, "price": 0} if conn in self.sold_out else {})}
            return httpx.Response(200, json={"list": [{"id": conn, "price": price}]})
        assert url.path.endswith("getconnectionlist")
        self.pages += 1
        return httpx.Response(200, json={"list": [], "allowNext": False})


def ids():
    return [item["id"] for item in DATA["model"]["list"]]


async def find(server, **changes):
    provider = cd.CdProvider(cache=MemoryCache())
    provider.min_interval = 0
    make = provider.new_client

    def new_client(**kw):
        client = make(**kw)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        client.retry.base_delay = 0.01
        return client

    provider.new_client = new_client
    query = SearchQuery(**{"origin": "Praha", "destination": "Brno", "passengers": (Passenger(age=30),),
                           "departure": dt.datetime(2026, 12, 24, 15, 10, tzinfo=DEFAULT_TZ), **changes})
    partial = []
    try:
        return await provider.run(query, lambda r: partial.append([j.price for j in r.journeys])), partial
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_search_reads_trains_and_prices_every_connection():
    server = FakeCd()
    result, partial = await find(server)
    assert result.error is None and not result.notes
    # spoj v 15:02 odjel před zadaným časem
    assert [f"{j.departure:%H:%M}" for j in result.journeys] == ["15:31", "15:58", "16:36", "17:02"]
    assert sorted(server.prices) == sorted(ids()[1:])
    assert {j.price for j in result.journeys} == {Decimal("553")}
    assert partial[0] == [None] * 4 and server.pages == 1       # jízdní řád hned, ceny postupně
    first = result.journeys[0]
    assert [(l.line, l.origin, l.destination) for l in first.legs] == [
        ("SC 511 Pendolino", "Praha hl.n.", "Pardubice hl.n."),
        ("rj 175 Hungaria (Ex3)", "Pardubice hl.n.", "Brno hl.n.")]
    assert first.legs[0].reservation_required and not first.legs[1].reservation_required
    assert (first.legs[0].stops[0].platform, first.legs[1].stops[0].platform) == ("4S", "kolej 8")
    assert result.journeys[-1].legs[0].carrier == "RegioJet" and first.legs[0].carrier == "ČD"
    # hledá se z celé obce, ne jen z první nabídnuté stanice
    assert server.searches[0]["stations"]["from"] == {"listID": 1, "name": "Praha", "errorName": "From"}
    assert server.searches[0]["dateTime"]["date"] == "24.12.2026"


@pytest.mark.asyncio
async def test_sold_out_and_failed_price_keep_the_timetable():
    server = FakeCd(sold_out=[ids()[1]], broken=[ids()[2]])
    result, _ = await find(server)
    assert [j.fare_status for j in result.journeys] == [
        FareStatus.SOLD_OUT, FareStatus.UNKNOWN, FareStatus.PRICED, FareStatus.PRICED]
    assert result.notes == ["cenu 1 z 4 spojů se u ČD nepodařilo zjistit"]


@pytest.mark.asyncio
async def test_connections_only_asks_for_no_price():
    server = FakeCd()
    result, _ = await find(server, connections_only=True)
    assert len(result.journeys) == 4 and not server.prices


@pytest.mark.asyncio
async def test_unknown_station_and_other_route_are_reported():
    result, _ = await find(FakeCd(), origin="Xyzzz")
    assert result.not_served and "Xyzzz" in result.error
    STATIONS["Ostrava"] = [("Ostrava", "1", "obec, vlaky")]
    try:
        result, _ = await find(FakeCd(), origin="Ostrava")
    finally:
        del STATIONS["Ostrava"]
    assert "jinou trasu" in result.error


@pytest.mark.asyncio
async def test_session_is_reused_and_leg_queries_price_less():
    server = FakeCd()
    starts = []
    provider = cd.CdProvider(cache=MemoryCache())
    make = provider.new_client

    def new_client(**kw):
        client = make(**kw)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        starts.append(client)
        return client

    provider.new_client = new_client
    query = SearchQuery(origin="Praha", destination="Brno",
                        departure=dt.datetime(2026, 12, 24, 15, 0, tzinfo=DEFAULT_TZ))
    try:
        await provider.search(query)
        server.prices.clear()
        found = await provider.search(query.leg_query("Praha", "Brno"))
    finally:
        await provider.aclose()
    assert len(starts) == 2                    # našeptávač + jedna relace pro obě hledání
    assert len(found) == len(server.prices) == LEG_RESULTS


def test_passengers_are_grouped_with_their_cards():
    group = (Passenger(age=30), Passenger(age=45), Passenger(age=8), Passenger(age=3),
             Passenger(age=21, cards=(DiscountCard.ISIC,)),
             Passenger(age=40, cards=(DiscountCard.CZ_IN_50,)))
    rows = [(p["typeID"], p["count"], p["cardIDs"]) for p in cd.passenger_list(group)]
    assert rows == [(5, 2, None), (2, 1, None), (1, 1, None), (4, 1, [9]), (5, 1, [2])]
    assert "In Karta 50" in cd._group_label(group) and "2× Dospělý 26—64 let" in cd._group_label(group)


def test_price_states():
    assert cd.parse_price({"price": 30500, "canProceed": True}) == (Decimal("305"), FareStatus.PRICED)
    assert cd.parse_price({"soldOut": True, "price": 0}) == (None, FareStatus.SOLD_OUT)
    assert cd.parse_price({"price": -1}) == (None, FareStatus.NOT_BOOKABLE)
    assert cd.parse_price({}) == (None, FareStatus.UNKNOWN)


def test_replacement_bus_and_overnight_arrival():
    train = {"trainTypeAndNum": "Os 8715", "from": "Třeboň", "to": "České Velenice", "depDate": "31.12.2026",
             "depTime": "23:50", "arrDate": "1.1.2027", "arrTime": "00:20", "isFromNAD": True, "isToNAD": True}
    leg = cd.to_journey({"id": 1, "trains": [train]}).legs[0]
    assert leg.mode is Mode.BUS and leg.duration == dt.timedelta(minutes=30)
