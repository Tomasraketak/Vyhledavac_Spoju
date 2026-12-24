"""Plánovač tras po Evropě (Transitous) a trasování úvah hacku."""

from __future__ import annotations

import asyncio
import datetime as dt

from vyhledavac import stations, trace
from vyhledavac.hacks import idos_complete
from vyhledavac.models import DEFAULT_TZ, Journey, Leg, Mode, SearchQuery
from vyhledavac.providers import planner
from vyhledavac.providers.planner import PlannerProvider


def leg(mode, frm, to, start, end, agency="", short="", trip="", stops=()):
    return {"mode": mode, "from": {"name": frm[0], "lat": frm[1], "lon": frm[2]},
            "to": {"name": to[0], "lat": to[1], "lon": to[2]},
            "startTime": start, "endTime": end, "agencyName": agency, "routeShortName": short,
            "tripShortName": trip, "intermediateStops": list(stops)}


CENTER = ("Kraków", 50.0614, 19.9366)
GLOWNY = ("Kraków Główny", 50.0677, 19.9476)
WAW = ("Warszawa Centralna", 52.2289, 21.0032)
LICHTENBERG = ("S+U Lichtenberg Bhf (Berlin)", 52.5099, 13.4969)
BERLIN_HBF = ("S+U Berlin Hauptbahnhof", 52.5251, 13.3694)
HAMBURG = ("Hamburg Hbf", 53.5530, 10.0067)


def itinerary():
    return {"legs": [
        leg("TRAM", CENTER, GLOWNY, "2026-10-15T04:00:00Z", "2026-10-15T04:10:00Z", "MPK", "18"),
        leg("WALK", GLOWNY, GLOWNY, "2026-10-15T04:10:00Z", "2026-10-15T04:15:00Z"),
        leg("HIGHSPEED_RAIL", GLOWNY, WAW, "2026-10-15T04:20:00Z", "2026-10-15T06:40:00Z", "PKP Intercity", "EIP",
            "3508"),
        leg("RAIL", WAW, LICHTENBERG, "2026-10-15T07:05:00Z", "2026-10-15T12:03:00Z", "PKP Intercity", "EC", "95"),
        leg("SUBURBAN", LICHTENBERG, BERLIN_HBF, "2026-10-15T12:10:00Z", "2026-10-15T12:26:00Z", "S-Bahn Berlin",
            "S7", "7100"),
        leg("HIGHSPEED_RAIL", BERLIN_HBF, HAMBURG, "2026-10-15T12:40:00Z", "2026-10-15T14:30:00Z",
            "DB Fernverkehr AG", "ICE", "176"),
    ]}


def test_planner_trims_city_transport_and_marks_local_legs():
    query = SearchQuery(origin="Krakov", destination="Hamburk",
                        departure=dt.datetime(2026, 10, 15, 6, tzinfo=DEFAULT_TZ))
    journey = PlannerProvider().to_journey(itinerary(), query)
    rides = [leg for leg in journey.legs if leg.mode is not Mode.WALK]
    assert rides[0].origin == "Kraków Główny"                      # tramvaj k nádraží vypuštěná
    assert [leg.carrier for leg in rides] == ["PKP Intercity", "PKP Intercity", "S-Bahn Berlin",
                                              "DB Fernverkehr AG"]
    (plan,) = journey.raw["plans"]
    assert [seg["kind"] for seg in plan] == ["buy", "local", "buy"]   # S-Bahn po Berlíně = MHD
    assert plan[0]["from"] == [0, 0] and plan[0]["to"][0] == 1 and plan[-1]["from"] == [3, 0]


def test_city_inside_station_names():
    assert idos_complete._query_name("S+U Berlin Hauptbahnhof", True) == "Berlín"
    assert idos_complete._query_name("Malmö central train station FlixBus stop", True) == "Malmö"
    assert idos_complete._query_name("Warszawa Zachodnia", True) == "Varšava"


def test_trace_collects_nested_lines():
    lines: list[str] = []
    with trace.collect(lines):
        trace.trace("▶ spoj")
        with trace.nested():
            trace.trace("? A → B")
    trace.trace("mimo sběr")
    assert lines == ["▶ spoj", "  ? A → B"]


# ---- cesty napříč Evropou (test 50 náhodných tras, prosinec 2026) ----------------------
def trip(origin, destination, start, end, short="1"):
    return {"startTime": start, "endTime": end,
            "legs": [leg("COACH", origin, destination, start, end, "FlixBus-eu", f"FlixBus {short}")]}


BULLE, PERAMA = ("Bulle", 46.6195, 7.0568), ("Pireas Port", 37.942, 23.6462)
HUB = ("Zagreb Bus Station", 45.805, 15.979)


def planner_with(monkeypatch, answer):
    """Plánovač bez sítě: ``answer(odkud, kam, kdy, daleko)`` → itineráře."""
    provider, asked = PlannerProvider(), []

    async def places(name):
        place = stations.place(name)
        return [f"{place.lat},{place.lon}"]

    async def plan(query, origin, destination, when, *, far=False):
        asked.append((origin, destination, far))
        return answer(origin, destination, when, far)

    monkeypatch.setattr(provider, "places", places)
    monkeypatch.setattr(provider, "plan", plan)
    return provider, asked


def long_query(origin="Bulle", destination="Pérama"):
    return SearchQuery(origin=origin, destination=destination,
                       departure=dt.datetime(2027, 1, 19, 8, tzinfo=DEFAULT_TZ))


def test_trip_longer_than_two_days_is_kept(monkeypatch):
    long = trip(BULLE, PERAMA, "2027-01-19T08:00:00Z", "2027-01-22T08:00:00Z")
    provider, _ = planner_with(monkeypatch, lambda *a: [long])
    result = asyncio.run(provider.run(long_query()))
    assert [j.duration for j in result.journeys] == [dt.timedelta(hours=72)]


def test_longer_walk_is_tried_before_anything_else(monkeypatch):
    found = trip(BULLE, PERAMA, "2027-01-19T08:00:00Z", "2027-01-20T08:00:00Z")
    provider, asked = planner_with(monkeypatch, lambda o, d, when, far: [found] if far else [])
    result = asyncio.run(provider.run(long_query()))
    assert len(result.journeys) == 1 and not result.notes
    assert [far for _, _, far in asked] == [False, True]


def test_bigger_town_nearby_replaces_unreachable_place(monkeypatch):
    piraeus = stations.place("Pireus")
    found = trip(BULLE, PERAMA, "2027-01-19T08:00:00Z", "2027-01-20T08:00:00Z")
    provider, _ = planner_with(
        monkeypatch, lambda o, d, when, far: [found] if d == f"{piraeus.lat},{piraeus.lon}" else [])
    result = asyncio.run(provider.run(long_query()))
    assert len(result.journeys) == 1
    assert "do města Pireus (7 km" in result.notes[0] and "zajistit zvlášť" in result.notes[0]


def test_trip_is_joined_over_a_hub(monkeypatch):
    here, there = (stations.place(n) for n in ("Bulle", "Pérama"))
    a, b = f"{here.lat},{here.lon}", f"{there.lat},{there.lon}"
    first = trip(BULLE, HUB, "2027-01-19T08:00:00Z", "2027-01-19T20:00:00Z", "1")
    soon = trip(HUB, PERAMA, "2027-01-19T20:30:00Z", "2027-01-20T12:00:00Z", "2")      # nestihne se
    later = trip(HUB, PERAMA, "2027-01-19T22:00:00Z", "2027-01-20T18:00:00Z", "3")

    hubs = {"{},{}".format(*p) for p in planner.HUBS.values()}

    def answer(origin, destination, when, far):
        if origin == a and destination in hubs:
            return [first]
        return [soon, later] if origin in hubs and destination == b else []

    provider, _ = planner_with(monkeypatch, answer)
    result = asyncio.run(provider.run(long_query()))
    (journey,) = result.journeys
    assert [x.line.split()[-1] for x in journey.legs] == ["1", "3"]
    assert "složená přes uzel" in result.notes[0]


def test_nothing_found_says_why(monkeypatch):
    provider, _ = planner_with(monkeypatch, lambda *a: [])
    result = asyncio.run(provider.run(long_query()))
    assert result.journeys == [] and "odjezd z místa Bulle" in result.notes[0]


def test_same_train_with_shifted_arrival():
    def train(line, arrival):
        return Leg("Rotterdam Centraal", "Paris Nord", dt.datetime(2027, 1, 19, 11, 58, tzinfo=DEFAULT_TZ),
                   dt.datetime(2027, 1, 19, 14, arrival, tzinfo=DEFAULT_TZ), mode=Mode.TRAIN, line=line)

    run = [train("Eurostar (9340)", 35)]
    assert idos_complete._shifted_trip(Journey(provider="Eurostar", legs=[train("Eurostar 9340", 42)]), run)
    assert not idos_complete._shifted_trip(Journey(provider="Eurostar", legs=[train("Eurostar 9352", 42)]), run)
    assert not idos_complete._shifted_trip(Journey(provider="Eurostar", legs=[train("Eurostar 9340", 59)]), run)


def test_stop_named_like_a_czech_village_is_kept(monkeypatch):
    found = trip(("Bus Station", 52.683, -1.826), ("Maidstone East", 51.278, 0.521),
                 "2027-01-19T08:00:00Z", "2027-01-19T12:00:00Z")
    provider, _ = planner_with(monkeypatch, lambda *a: [found])
    result = asyncio.run(provider.run(long_query("Lichfield", "Maidstone")))
    assert len(result.journeys) == 1 and not result.notes
