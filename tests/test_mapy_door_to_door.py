"""Testy pro integraci Mapy.cz REST API a plánování cesty z adresy na adresu."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import httpx
import pytest

from vyhledavac import door_to_door, mapy
from vyhledavac.cache import Cache
from vyhledavac.cli import build_parser
from vyhledavac.engine import SearchEngine
from vyhledavac.filters.builtin import MinTransferTime, OnlyModes
from vyhledavac.mcp import McpServer
from vyhledavac.models import (
    DEFAULT_TZ,
    Fare,
    Journey,
    Leg,
    Mode,
    ProviderResult,
    SearchQuery,
)
from vyhledavac.providers.base import Provider
from vyhledavac.web.serialize import leg_to_dict
from vyhledavac.web.server import WebApp, parse_query


def _dt(hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 10, 15, hour, minute, tzinfo=DEFAULT_TZ)


# ---------------------------------------------------------------------------
#  Mapy.cz API klíč, URL odkazy a klient
# ---------------------------------------------------------------------------
def test_mapy_api_key_config_and_masking(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    monkeypatch.setenv("VYHLEDAVAC_CONFIG", str(cfg))
    monkeypatch.delenv("MAPY_CZ_API_KEY", raising=False)
    monkeypatch.delenv("MAPY_API_KEY", raising=False)

    assert mapy.get_api_key() is None
    st = mapy.key_status()
    assert st["configured"] is False
    assert st["source"] is None

    mapy.save_api_key("my-super-secret-mapy-key-123456")
    assert mapy.get_api_key() == "my-super-secret-mapy-key-123456"
    st = mapy.key_status()
    assert st["configured"] is True
    assert st["source"] == "file"
    assert "secret" not in st["masked"]
    assert st["masked"].startswith("my-s")
    assert st["masked"].endswith("3456")

    # Proměnná prostředí má přednost před souborem.
    monkeypatch.setenv("MAPY_CZ_API_KEY", "env-key-99998888")
    assert mapy.get_api_key() == "env-key-99998888"
    assert mapy.key_status()["source"] == "env"
    assert mapy.get_api_key("override-key") == "override-key"

    monkeypatch.delenv("MAPY_CZ_API_KEY")
    mapy.save_api_key("")
    assert mapy.get_api_key() is None


def test_mapy_route_url_and_estimate():
    url = mapy.route_url(48.9693, 14.7427, 49.0036, 14.7707, "bike")
    assert url.startswith("https://mapy.com/fnc/v1/route?")
    assert "start=14.742700,48.969300" in url
    assert "end=14.770700,49.003600" in url
    assert "routeType=bike_road" in url

    est_walk = mapy.estimate_route((48.9693, 14.7427), (49.0036, 14.7707), "walk")
    est_bike = mapy.estimate_route((48.9693, 14.7427), (49.0036, 14.7707), "bike")
    assert est_walk.estimated is True
    assert est_bike.estimated is True
    assert est_bike.duration_s < est_walk.duration_s
    assert 4000 <= est_bike.distance_m <= 6500
    assert est_bike.map_link.startswith("https://mapy.com/fnc/v1/route")


@pytest.mark.asyncio
async def test_mapy_client_suggest_geocode_and_matrix(tmp_path):
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/v1/suggest":
            return httpx.Response(200, json={
                "items": [
                    {
                        "name": "Domanín 87",
                        "label": "Adresa",
                        "position": {"lon": 14.7427, "lat": 48.9693},
                        "type": "regional.address",
                        "location": "Domanín, okres Jindřichův Hradec",
                        "zip": "37901",
                        "regionalStructure": [
                            {"name": "Česko", "type": "regional.country", "isoCode": "CZ"},
                        ],
                    }
                ]
            })
        if request.url.path == "/v1/geocode":
            return httpx.Response(200, json={
                "items": [
                    {
                        "name": "náměstí Zachariáše z Hradce",
                        "label": "Ulice",
                        "position": {"lon": 15.4527, "lat": 49.1842},
                        "type": "regional.street",
                        "location": "Telč, okres Jihlava",
                        "regionalStructure": [
                            {"name": "Česko", "type": "regional.country", "isoCode": "CZ"},
                        ],
                    }
                ]
            })
        if request.url.path == "/v1/routing/matrix-m":
            return httpx.Response(200, json={
                "matrix": [[
                    {"length": 420, "duration": 180},
                    {"length": 4850, "duration": 1020},
                ]]
            })
        return httpx.Response(404)

    cache = Cache(tmp_path / "cache.sqlite")
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = mapy.MapyClient(api_key="test-key", cache=cache)
    client._http = http_client
    try:
        items = await client.suggest("Domanín 87")
        assert len(items) == 1
        assert items[0].name == "Domanín 87"
        assert items[0].country_code == "CZ"
        assert items[0].lat == pytest.approx(48.9693)
        sug = items[0].to_suggest_dict()
        assert sug["kind"] == "a"
        assert sug["lat"] == pytest.approx(48.9693)

        pt = await client.geocode("Telč náměstí")
        assert pt is not None
        assert pt.source == "mapy"
        assert pt.lon == pytest.approx(15.4527)

        routes = await client.route_many(
            (48.9693, 14.7427),
            [(48.9701, 14.7440), (49.0036, 14.7707)],
            "bike",
        )
        assert len(routes) == 2
        assert routes[0].distance_m == 420
        assert routes[0].duration_s == 180
        assert routes[0].estimated is False
        assert routes[1].distance_m == 4850
        assert routes[1].duration_s == 1020

        # Druhé volání musí jít z cache (žádný nový HTTP request).
        before = len(calls)
        routes_cached = await client.route_many(
            (48.9693, 14.7427),
            [(48.9701, 14.7440), (49.0036, 14.7707)],
            "bike",
        )
        assert len(calls) == before
        assert routes_cached[1].distance_m == 4850
    finally:
        await http_client.aclose()


# ---------------------------------------------------------------------------
#  Výběr místní zastávky + blízkého přestupního uzlu (Domanín 87 → Třeboň)
# ---------------------------------------------------------------------------
def test_select_stop_candidates_discovers_trebon_hub_from_domanin():
    stops = [
        door_to_door.NearbyStop(
            name="Domanín,Vrchy", lat=48.9705, lon=14.7445, air_km=0.18,
            score=120, kind="b", obec="Domanín",
        ),
        door_to_door.NearbyStop(
            name="Domanín", lat=48.9668, lon=14.7478, air_km=0.47,
            score=480, kind="c", obec="Domanín",
        ),
        door_to_door.NearbyStop(
            name="Branná", lat=48.9750, lon=14.7650, air_km=1.8,
            score=210, kind="b", obec="Třeboň",
        ),
        door_to_door.NearbyStop(
            name="Třeboň", lat=49.0036, lon=14.7707, air_km=4.6,
            score=10083, kind="c", obec="Třeboň",
        ),
        door_to_door.NearbyStop(
            name="Třeboň lázně", lat=49.0070, lon=14.7790, air_km=5.1,
            score=3500, kind="t", obec="Třeboň",
        ),
        door_to_door.NearbyStop(
            name="Borovany", lat=48.8980, lon=14.6420, air_km=11.3,
            score=4995, kind="c", obec="Borovany",
        ),
    ]

    # Na kole z Domanína 87: vybere místní zastávku Domanín + uzel Třeboň (a případně Borovany).
    bike_cands = door_to_door.select_stop_candidates(
        stops, "bike", is_origin=True, fallback_label="Domanín 87", fallback_point=(48.9693, 14.7427)
    )
    names_bike = [c[0] for c in bike_cands]
    assert names_bike[0] in ("Domanín", "Domanín,Vrchy")
    assert "Třeboň" in names_bike
    # Zastávky v Třeboni jsou sloučené pod jeden uzel Třeboň (ne duplikát).
    assert names_bike.count("Třeboň") == 1
    assert any(c[4] is True and c[0] == "Třeboň" for c in bike_cands)

    # Pěšky z Domanína 87: s poloměrem 6,5 km je Třeboň (4,6 km) dostupná, Borovany (11,3 km) mimo.
    walk_stops = [s for s in stops if s.air_km <= 6.5]
    walk_cands = door_to_door.select_stop_candidates(
        walk_stops, "walk", is_origin=True, fallback_label="Domanín 87", fallback_point=(48.9693, 14.7427)
    )
    names_walk = [c[0] for c in walk_cands]
    assert names_walk[0] in ("Domanín", "Domanín,Vrchy")
    assert "Třeboň" in names_walk
    assert "Borovany" not in names_walk


def test_select_stop_candidates_uses_town_hub_for_telc_namesti():
    stops = [
        door_to_door.NearbyStop(
            name="Telč,Hradecká škola", lat=49.1858, lon=15.4565, air_km=0.34,
            score=180, kind="b", obec="Telč",
        ),
        door_to_door.NearbyStop(
            name="Telč,aut.nádr.", lat=49.1882, lon=15.4622, air_km=0.85,
            score=900, kind="b", obec="Telč",
        ),
        door_to_door.NearbyStop(
            name="Telč", lat=49.1885, lon=15.4630, air_km=0.88,
            score=6350, kind="c", obec="Telč",
        ),
    ]
    cands = door_to_door.select_stop_candidates(
        stops, "walk", is_origin=False, fallback_label="Telč, náměstí", fallback_point=(49.1842, 15.4527)
    )
    assert cands[0][0] == "Telč"
    assert cands[0][4] is False


# ---------------------------------------------------------------------------
#  Modely a filtry s Mode.BIKE
# ---------------------------------------------------------------------------
def test_mode_bike_transfers_and_filters():
    j = Journey(
        provider="Test",
        legs=(
            Leg(origin="Domanín 87", destination="Třeboň", departure=_dt(8, 0), arrival=_dt(8, 18),
                mode=Mode.BIKE, line="Kolo 4.8 km", distance_m=4800,
                map_link="https://mapy.com/fnc/v1/route?routeType=bike_road"),
            Leg(origin="Třeboň", destination="Telč", departure=_dt(8, 25), arrival=_dt(9, 40),
                mode=Mode.TRAIN, line="Os 8105"),
            Leg(origin="Telč", destination="Telč, náměstí", departure=_dt(9, 42), arrival=_dt(9, 52),
                mode=Mode.WALK, line="Pěšky 850 m", distance_m=850),
        ),
        fares=(Fare(amount=Decimal("110"), currency="CZK", label="ČD"),),
    )
    # Kolo ani pěší úsek se nepočítají jako přestup.
    assert j.transfers == 0

    q = SearchQuery(origin="Domanín 87", destination="Telč, náměstí", departure=_dt(8, 0),
                    origin_access="bike", destination_access="walk")
    assert q.has_access is True

    # OnlyModes(TRAIN) pustí vlak s kolem a pěší chůzí!
    kept = OnlyModes(modes=["train"]).apply([j], q)
    assert len(kept) == 1

    # MinTransferTime také ignoruje přístupové úseky.
    assert len(MinTransferTime(minutes=15).apply([j], q)) == 1

    # Serializace pro web vrátí distanceM i mapLink.
    d = leg_to_dict(j.legs[0])
    assert d["mode"] == "bike"
    assert d["distanceM"] == 4800
    assert d["mapLink"].startswith("https://mapy.com/fnc/v1/route")


# ---------------------------------------------------------------------------
#  End-to-end door-to-door vyhledání: Domanín 87 → Telč náměstí
# ---------------------------------------------------------------------------
class _FakeRuralTransitProvider(Provider):
    name = "FakeBus"
    label = "Testovací dopravce"

    async def search(self, query: SearchQuery) -> list[Journey]:
        # Z vesnické zastávky Domanín: pomalé, drahé spojení s přestupem.
        if "doman" in query.origin.lower() and "telč" in query.destination.lower():
            j = Journey(
                provider=self.name,
                legs=(
                    Leg(origin="Domanín,Vrchy", destination="Jindřichův Hradec",
                        departure=_dt(8, 20), arrival=_dt(9, 45), mode=Mode.BUS, line="Bus 340210"),
                    Leg(origin="Jindřichův Hradec", destination="Telč,aut.nádr.",
                        departure=_dt(10, 15), arrival=_dt(11, 20), mode=Mode.BUS, line="Bus 340500"),
                ),
                fares=(Fare(amount=Decimal("185"), currency="CZK", label="IDS"),),
            )
            return [j]

        # Z Třeboně: přímý rychlý a levný autobus do Telče!
        if "třebo" in query.origin.lower() and "telč" in query.destination.lower():
            j = Journey(
                provider=self.name,
                legs=(
                    Leg(origin="Třeboň,aut.nádr.", destination="Telč,aut.nádr.",
                        departure=_dt(8, 35), arrival=_dt(9, 40), mode=Mode.BUS, line="Bus 340900"),
                ),
                fares=(Fare(amount=Decimal("98"), currency="CZK", label="Přímý bus"),),
            )
            return [j]

        return []


@pytest.mark.asyncio
async def test_door_to_door_end_to_end_compares_local_stop_and_trebon_hub(monkeypatch):
    # Namockujeme geokódování a routování přes MapyClient + zastávky v okolí.
    async def fake_geocode(self, text: str, **kwargs):
        low = text.lower()
        if "doman" in low:
            return mapy.GeoPoint(name="Domanín 87", lat=48.9693, lon=14.7427, label="Adresa", source="mapy")
        if "telč" in low or "telc" in low:
            return mapy.GeoPoint(name="Telč, náměstí", lat=49.1842, lon=15.4527, label="Náměstí", source="mapy")
        return None

    async def fake_route_many(self, start, ends, mode, *, reverse=False):
        if reverse:
            return [mapy.estimate_route(e, start, mode) for e in ends]
        return [mapy.estimate_route(start, e, mode) for e in ends]

    async def fake_fetch_stops(lat, lon, radius_km, cache, client):
        if lat < 49.05:  # oblast Domanín / Třeboň
            return [
                door_to_door.NearbyStop(
                    name="Domanín,Vrchy", lat=48.9705, lon=14.7445, air_km=0.18,
                    score=120, kind="b", obec="Domanín",
                ),
                door_to_door.NearbyStop(
                    name="Třeboň", lat=49.0036, lon=14.7707, air_km=4.6,
                    score=10083, kind="c", obec="Třeboň",
                ),
                door_to_door.NearbyStop(
                    name="Třeboň,aut.nádr.", lat=49.0038, lon=14.7710, air_km=4.62,
                    score=2500, kind="b", obec="Třeboň",
                ),
            ]
        # oblast Telč
        return [
            door_to_door.NearbyStop(
                name="Telč,aut.nádr.", lat=49.1882, lon=15.4622, air_km=0.85,
                score=900, kind="b", obec="Telč",
            ),
            door_to_door.NearbyStop(
                name="Telč", lat=49.1885, lon=15.4630, air_km=0.88,
                score=6350, kind="c", obec="Telč",
            ),
        ]

    monkeypatch.setattr(mapy.MapyClient, "geocode", fake_geocode)
    monkeypatch.setattr(mapy.MapyClient, "route_many", fake_route_many)
    monkeypatch.setattr(door_to_door, "fetch_nearby_stops", fake_fetch_stops)

    engine = SearchEngine(providers=[_FakeRuralTransitProvider()], filters=[], hacks=[])
    query = SearchQuery(
        origin="Domanín 87",
        destination="Telč, náměstí",
        departure=_dt(8, 0),
        origin_access="bike",
        destination_access="walk",
    )
    try:
        res = await engine.search(query, sort_by="price", enable_hacks=False)
    finally:
        await engine.aclose()

    # Vrátily se OBĚ varianty: přes Třeboň (na kole) i z Domanín, Vrchy!
    assert len(res.journeys) == 2
    trebon_j = next(j for j in res.journeys if any("Třeboň" in l.origin for l in j.legs))
    domanin_j = next(j for j in res.journeys if any("Domanín,Vrchy" in l.origin for l in j.legs))

    # Varianta přes Třeboň je levnější (98 Kč vs 185 Kč) i rychlejší!
    assert trebon_j.price == Decimal("98")
    assert domanin_j.price == Decimal("185")
    assert trebon_j.duration < domanin_j.duration
    assert res.journeys[0] is trebon_j  # sort_by="price"

    # Úvodní úsek je na kole z Domanín 87 do Třeboň,aut.nádr. a má Mapy.cz odkaz.
    assert trebon_j.legs[0].mode is Mode.BIKE
    assert trebon_j.legs[0].origin == "Domanín 87"
    assert "Třeboň" in trebon_j.legs[0].destination
    assert trebon_j.legs[0].distance_m and trebon_j.legs[0].distance_m > 4000
    assert trebon_j.legs[0].map_link and "routeType=bike_road" in trebon_j.legs[0].map_link

    # Závěrečný úsek je pěšky z Telč,aut.nádr. do Telč, náměstí.
    assert trebon_j.legs[-1].mode is Mode.WALK
    assert trebon_j.legs[-1].destination == "Telč, náměstí"
    assert trebon_j.legs[-1].map_link and "routeType=foot_fast" in trebon_j.legs[-1].map_link

    # Alternativní uzel má vysvětlující poznámku.
    assert any("Třeboň" in n for n in trebon_j.notes)

    # Provider results obsahují informační poznámku Mapy.cz o zvážených nástupech.
    mapy_pr = next((r for r in res.provider_results if r.provider == "Mapy.cz"), None)
    assert mapy_pr is not None
    assert any("Třeboň" in n for n in mapy_pr.notes)


# ---------------------------------------------------------------------------
#  CLI, Web backend a MCP integrace
# ---------------------------------------------------------------------------
def test_cli_parses_door_to_door_flags():
    parser = build_parser()
    args = parser.parse_args([
        "Domanín 87", "Telč, náměstí",
        "--na-zastavku", "bike",
        "--ze-zastavky", "walk",
        "--max-pristup", "40",
        "--mapy-key", "abc123",
    ])
    assert args.origin_access == "bike"
    assert args.destination_access == "walk"
    assert args.max_access_minutes == 40
    assert args.mapy_api_key == "abc123"


def test_web_parse_query_and_meta_mapy_status(tmp_path, monkeypatch):
    monkeypatch.setenv("VYHLEDAVAC_CONFIG", str(tmp_path / "cfg.json"))
    monkeypatch.delenv("MAPY_CZ_API_KEY", raising=False)
    monkeypatch.delenv("MAPY_API_KEY", raising=False)

    q = parse_query({
        "from": "Domanín 87",
        "to": "Telč, náměstí",
        "date": "2026-10-15",
        "time": "08:00",
        "originAccess": "bike",
        "destinationAccess": "walk",
        "originCoords": {"lat": 48.9693, "lon": 14.7427},
        "maxOriginMinutes": 45,
        "maxDestinationMinutes": 20,
    })
    assert q.origin_access == "bike"
    assert q.destination_access == "walk"
    assert q.origin_coords == (48.9693, 14.7427)
    assert q.destination_coords is None
    assert q.max_origin_minutes == 45
    assert q.max_destination_minutes == 20
    assert q.has_access is True

    app = WebApp()
    try:
        meta = app.meta()
        assert "mapy" in meta
        assert meta["mapy"]["configured"] is False
    finally:
        app.shutdown()


@pytest.mark.asyncio
async def test_mcp_exposes_door_to_door_schema_and_validation():
    server = McpServer()
    res = await server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert res is not None
    tools = {t["name"]: t for t in res["result"]["tools"]}
    for tool_name in ("search_connections", "search_timetable"):
        props = tools[tool_name]["inputSchema"]["properties"]
        assert "origin_access" in props
        assert "destination_access" in props
        assert props["origin_access"]["enum"] == ["none", "walk", "bike"]
    assert "include_addresses" in tools["search_stations"]["inputSchema"]["properties"]

    # Neplatná hodnota origin_access vrátí přehlednou isError odpověď.
    bad = await server.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {
            "name": "search_timetable",
            "arguments": {"origin": "A", "destination": "B", "origin_access": "car"},
        },
    })
    assert bad is not None
    assert bad["result"]["isError"] is True


# ---------------------------------------------------------------------------
#  Mapa celé trasy (route_map.py + route_geometry)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mapy_route_geometry_geojson_and_cache(tmp_path):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path == "/v1/routing/route"
        return httpx.Response(200, json={
            "length": 4850,
            "duration": 1020,
            "geometry": {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [14.7427, 48.9693],
                        [14.7520, 48.9820],
                        [14.7620, 48.9940],
                        [14.7707, 49.0036],
                    ],
                },
            },
        })

    cache = Cache(tmp_path / "cache.sqlite")
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = mapy.MapyClient(api_key="test-key", cache=cache)
    client._http = http_client
    try:
        pts = await client.route_geometry((48.9693, 14.7427), (49.0036, 14.7707), "bike")
        assert pts is not None
        assert len(pts) == 4
        assert pts[0] == pytest.approx((48.9693, 14.7427))
        assert pts[-1] == pytest.approx((49.0036, 14.7707))

        # Podruhé jde z cache bez síťového volání.
        pts2 = await client.route_geometry((48.9693, 14.7427), (49.0036, 14.7707), "bike")
        assert calls == 1
        assert pts2 == pts
    finally:
        await http_client.aclose()


@pytest.mark.asyncio
async def test_build_route_map_full_multimodal_journey_with_transfers_and_outlier_filter(tmp_path):
    from vyhledavac import route_map

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/geocode":
            q = (request.url.params.get("text") or "").lower()
            if "jind" in q:
                return httpx.Response(200, json=[
                    {"name": "Jindřichův Hradec", "lat": 49.1440, "lon": 15.0030, "type": "STOP", "id": "cz-1"}
                ])
            if "stráž" in q or "straz" in q:
                return httpx.Response(200, json=[
                    {"name": "Stráž nad Nežárkou", "lat": 49.0695, "lon": 14.9045, "type": "STOP", "id": "cz-2"}
                ])
            if "jmenovec" in q:
                # Záměrný jmenovec 400 km daleko (mimo koridor) – má se odfiltrovat!
                return httpx.Response(200, json=[
                    {"name": "Jmenovec", "lat": 52.5200, "lon": 13.4050, "type": "STOP", "id": "de-9"}
                ])
            return httpx.Response(200, json=[])
        if request.url.path == "/v1/routing/route":
            return httpx.Response(200, json={
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[14.7427, 48.9693], [14.7560, 48.9860], [14.7710, 49.0038]],
                }
            })
        return httpx.Response(404)

    cache = Cache(tmp_path / "rm_cache.sqlite")
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = mapy.MapyClient(api_key="test-key", cache=cache)
    client._http = http_client

    legs = [
        {
            "mode": "bike",
            "line": "Na kole · 4,8 km",
            "from": "Domanín 87",
            "to": "Třeboň,aut.nádr.",
            "dep": "2026-10-15T08:00+02:00",
            "arr": "2026-10-15T08:18+02:00",
            "distanceM": 4800,
            "stops": [
                {"name": "Domanín 87", "lat": 48.9693, "lon": 14.7427},
                {"name": "Třeboň,aut.nádr.", "lat": 49.0038, "lon": 14.7710},
            ],
        },
        {
            "mode": "bus",
            "line": "Bus 340210",
            "from": "Třeboň,aut.nádr.",
            "to": "Jindřichův Hradec",
            "dep": "2026-10-15T08:25+02:00",
            "arr": "2026-10-15T09:05+02:00",
            "stops": [
                {"name": "Třeboň,aut.nádr.", "dep": "2026-10-15T08:25+02:00"},
                {"name": "Stráž nad Nežárkou", "arr": "2026-10-15T08:45+02:00"},
                {"name": "Jmenovec", "arr": "2026-10-15T08:50+02:00"},
                {"name": "Jindřichův Hradec", "arr": "2026-10-15T09:05+02:00"},
            ],
        },
        {
            "mode": "train",
            "line": "Os 8105",
            "from": "Jindřichův Hradec",
            "to": "Telč,aut.nádr.",
            "dep": "2026-10-15T09:20+02:00",
            "arr": "2026-10-15T10:15+02:00",
            "stops": [
                {"name": "Jindřichův Hradec", "dep": "2026-10-15T09:20+02:00"},
                {"name": "Telč,aut.nádr.", "arr": "2026-10-15T10:15+02:00", "lat": 49.1882, "lon": 15.4622},
            ],
        },
        {
            "mode": "walk",
            "line": "Pěšky · 850 m",
            "from": "Telč,aut.nádr.",
            "to": "Telč, náměstí",
            "dep": "2026-10-15T10:17+02:00",
            "arr": "2026-10-15T10:28+02:00",
            "distanceM": 850,
            "stops": [
                {"name": "Telč,aut.nádr.", "lat": 49.1882, "lon": 15.4622},
                {"name": "Telč, náměstí", "lat": 49.1842, "lon": 15.4527},
            ],
        },
    ]

    try:
        data = await route_map.build_route_map(legs, cache=cache, mapy_client=client)
    finally:
        await http_client.aclose()

    assert data["bounds"] is not None
    assert data["tileMode"] == "mapy"
    assert data["exactGeometry"] is True
    assert len(data["legs"]) == 4

    # Úvodní kolo má přesnou geometrii (3 body z Mapy.cz).
    assert data["legs"][0]["geometrySource"] == "mapy"
    assert len(data["legs"][0]["points"]) == 3

    # Autobus má nácestnou Stráž nad Nežárkou, ale odfiltroval vzdáleného Jmenovce (Berlín)!
    bus_stop_names = [s["name"] for s in data["legs"][1]["stops"]]
    assert "Stráž nad Nežárkou" in bus_stop_names
    assert "Jmenovec" not in bus_stop_names

    # Markery pokrývají start, nástup, přestup v Jindřichově Hradci, výstup i cíl.
    kinds = [m["kind"] for m in data["markers"]]
    assert kinds == ["start", "board", "transfer", "alight", "end"]
    transfer = next(m for m in data["markers"] if m["kind"] == "transfer")
    assert transfer["name"] == "Jindřichův Hradec"
    assert "15 min" in transfer["detail"]

