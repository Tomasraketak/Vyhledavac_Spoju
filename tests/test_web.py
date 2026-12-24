"""Webové rozhraní – serializace, průběh hledání a HTTP API.

Dopravci jsou falešní, nic nesahá na síť ani na prohlížeč.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import threading
import urllib.parse
import urllib.request
from decimal import Decimal

import pytest

from vyhledavac.models import DiscountCard, FareCategory, Mode, ProviderResult, SearchQuery
from vyhledavac.web import server as web
from vyhledavac.web.serialize import journey_key, journey_to_dict

from conftest import at, make_journey


def query():
    return SearchQuery(origin="Praha", destination="Vídeň", departure=at(8))


def snapshot(session):
    return json.loads(session.snapshot)


# ---- serializace ------------------------------------------------------------
def test_journey_serialization_keeps_what_the_page_needs():
    journey = make_journey(provider="RegioJet", price=299, stops=["Praha", "Brno", "Vídeň"])
    data = journey_to_dict(journey, journey_key(journey))
    assert data["price"] == 299.0 and data["priceLabel"] == "299 Kč"
    assert data["dep"].startswith("2026-10-01T08:00") and data["minutes"] == 240
    assert data["legs"][0]["mode"] == "train"
    assert [s["name"] for s in data["legs"][0]["stops"]] == ["Praha", "Brno", "Vídeň"]
    json.dumps(data)                                     # musí jít poslat


def test_journey_key_survives_price_update():
    """Rozbalený detail nesmí zmizet, když dopravce doplní cenu."""
    before = make_journey(provider="ZSSK")
    after = make_journey(provider="ZSSK", price=234)
    assert journey_key(before) == journey_key(after)


# ---- průběh hledání -----------------------------------------------------------
def session(providers=("RegioJet", "ZSSK", "OneTicket")):
    return web.SearchSession(query(), list(providers), [])


def test_progress_shows_timetable_before_prices():
    s = session()
    s.on_progress(ProviderResult(provider="ZSSK", partial=True,
                                 journeys=[make_journey(provider="ZSSK", dep=at(9), arr=at(13))]))
    data = snapshot(s)
    zssk = next(p for p in data["providers"] if p["name"] == "ZSSK")
    assert zssk["status"] == "running" and "ceny 0/1" in zssk["detail"]
    assert len(data["journeys"]) == 1 and data["journeys"][0]["price"] is None

    # Dorazila cena – stejný spoj, ne nový.
    s.on_progress(ProviderResult(provider="ZSSK", partial=True,
                                 journeys=[make_journey(provider="ZSSK", dep=at(9), arr=at(13), price=234)]))
    data = snapshot(s)
    assert len(data["journeys"]) == 1 and data["journeys"][0]["price"] == 234.0


def test_failures_go_to_the_problem_panel_not_away_with_results():
    s = session()
    s.on_partial(ProviderResult(provider="RegioJet", journeys=[make_journey(provider="RegioJet", price=240)],
                                elapsed=1.2))
    s.on_partial(ProviderResult(provider="ZSSK", error="blokováno ochranou (HTTP 403)", blocked=True))
    s.on_partial(ProviderResult(provider="OneTicket", error="OneTicket nezná stanici 'Vídeň'",
                                not_served=True))
    data = snapshot(s)
    status = {p["name"]: p for p in data["providers"]}
    assert status["RegioJet"]["status"] == "ok"
    assert status["ZSSK"]["status"] == "blocked"
    assert status["OneTicket"]["detail"] == "nejezdí tam"
    kinds = {p["provider"]: p for p in data["problems"]}
    assert kinds["ZSSK"]["kind"] == "blocked" and kinds["ZSSK"]["canDisable"]
    assert kinds["OneTicket"]["kind"] == "not_served" and not kinds["OneTicket"]["canDisable"]
    assert len(data["journeys"]) == 1                    # RegioJet zůstal


def test_dominated_journeys_are_flagged_not_dropped():
    s = session(("RegioJet",))
    cheap = make_journey(provider="RegioJet", dep=at(8), arr=at(12), price=200)
    worse = make_journey(provider="RegioJet", dep=at(8), arr=at(12, 30), price=400, line="EC 2")
    s.on_partial(ProviderResult(provider="RegioJet", journeys=[cheap, worse]))
    flags = {j["priceLabel"]: j["dominated"] for j in snapshot(s)["journeys"]}
    assert flags == {"200 Kč": False, "400 Kč": True}


def test_cancel_marks_running_providers():
    s = session()
    s.finish(cancelled=True)
    data = snapshot(s)
    assert data["done"] and data["cancelled"]
    assert {p["status"] for p in data["providers"]} == {"off"}


def test_isic_over_26_is_explained():
    from vyhledavac.models import DiscountCard, Passenger

    q = SearchQuery(origin="Praha", destination="Brno", departure=at(8),
                    passengers=(Passenger(age=30, cards=(DiscountCard.ISIC,)),))
    s = web.SearchSession(q, ["RegioJet"], [])
    assert any(p["provider"] == "ISIC" for p in snapshot(s)["problems"])


# ---- vstup ------------------------------------------------------------------
def test_parse_query():
    q = web.parse_query({"from": "Praha", "to": "Brno", "date": "2026-10-15", "time": "08:30",
                         "age": 22, "isic": True})
    assert q.departure == dt.datetime(2026, 10, 15, 8, 30, tzinfo=q.departure.tzinfo)
    assert q.lead.age == 22 and q.lead.cards


def test_parse_query_passenger_cards():
    base = {"from": "Bratislava", "to": "Košice", "date": "2026-10-15", "time": "08:30"}
    q = web.parse_query({**base, "age": 21, "isic": True, "skFree": True})
    assert q.lead.has(DiscountCard.ISIC) and q.lead.has(DiscountCard.SK_FREE)
    assert q.lead.category is FareCategory.STUDENT
    plain = web.parse_query({**base, "age": 40})
    assert plain.lead.cards == () and plain.lead.category is FareCategory.ADULT


def test_sk_free_without_zssk_warns():
    q = web.parse_query({"from": "Bratislava", "to": "Košice", "age": 20, "skFree": True})
    data = snapshot(web.SearchSession(q, ["RegioJet"], []))
    assert any(p["provider"] == "ZSSK" for p in data["problems"])
    with_zssk = snapshot(web.SearchSession(q, ["RegioJet", "ZSSK"], []))
    assert not any(p["provider"] == "ZSSK" for p in with_zssk["problems"])


@pytest.mark.parametrize("body", [{"from": "", "to": "Brno"},
                                  {"from": "A", "to": "B", "date": "15.10.2026"},
                                  {"from": "A", "to": "B", "age": "abc"}])
def test_parse_query_rejects_bad_input(body):
    with pytest.raises(ValueError):
        web.parse_query(body)


# ---- HTTP -------------------------------------------------------------------
class _FakeApp(web.WebApp):
    """Bez asyncio vlákna a kurzů – stačí na kontrolu HTTP vrstvy."""

    def __init__(self):  # noqa: D107 - záměrně bez rodiče
        self.sessions = {}
        self.lock = threading.Lock()
        self.last_seen = 0.0

    def meta(self):
        return {"providers": [{"name": "RegioJet"}], "hacks": [], "eurRate": 25.0}

    def start_search(self, body):
        q = web.parse_query(body)
        s = web.SearchSession(q, ["RegioJet"], [])
        s.on_partial(ProviderResult(provider="RegioJet",
                                    journeys=[make_journey(provider="RegioJet", price=199)]))
        s.finish()
        self.sessions[s.id] = s
        return s


@pytest.fixture
def http():
    srv = web.make_server(_FakeApp(), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.headers.get("Content-Type"), r.read().decode("utf-8")


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_static_page_and_meta(http):
    status, kind, body = _get(http + "/")
    assert status == 200 and kind.startswith("text/html") and "Vyhledávač spojů" in body
    assert _get(http + "/app.js")[0] == 200
    assert json.loads(_get(http + "/api/meta")[2])["providers"][0]["name"] == "RegioJet"


def test_provider_regions():
    from vyhledavac.registry import PROVIDERS, load_plugins
    from vyhledavac.web.server import REGIONS, provider_region

    load_plugins()
    region = {name: provider_region(cls) for name, cls in PROVIDERS.items()}
    assert {region[n] for n in ("RegioJet", "ČD", "LeoExpress", "IDS")} == {"cz"}
    assert {region[n] for n in ("DB", "ÖBB", "ZSSK", "PKP")} == {"central"}
    assert {region[n] for n in ("MÁV", "CFR", "BDŽ", "Srbijavoz")} == {"east"}
    assert {region[n] for n in ("SNCF", "SBB", "CP", "EuropeanSleeper")} == {"west"}
    assert {region[n] for n in ("Vy", "DSB", "SJ")} == {"north"}
    assert set(region.values()) <= {key for key, _ in REGIONS}
    assert [label for _, label in REGIONS] == ["Česko", "Střední Evropa", "Východní Evropa",
                                               "Západní Evropa", "Severní Evropa"]


def test_station_suggestions(http):
    status, kind, body = _get(http + "/api/stations?q=" + urllib.parse.quote("brno hl") + "&limit=5")
    data = json.loads(body)
    assert status == 200 and kind.startswith("application/json")
    hit = next(p for p in data["places"] if p["name"] == "Brno hl. n.")
    assert hit["kraj"] == "Jihomoravský kraj" and hit["ids"] == "IDS JMK" and hit["zones"] == ["100"]
    assert len(data["places"]) <= 5
    assert json.loads(_get(http + "/api/stations?q=")[2])["places"] == []


def test_leg_carries_station_info():
    journey = make_journey(origin="Praha hl.n.", destination="Brno hl.n.")
    leg = journey_to_dict(journey, journey_key(journey))["legs"][0]
    assert leg["fromInfo"]["ids"] == "PID" and leg["fromInfo"]["zones"] == ["P"]
    assert leg["toInfo"]["kraj"] == "Jihomoravský kraj"


def test_static_does_not_leave_its_folder(http):
    with pytest.raises(urllib.error.HTTPError):
        _get(http + "/../server.py")


def test_search_and_event_stream(http):
    status, body = _post(http + "/api/search", {"from": "Praha", "to": "Brno",
                                                "date": "2026-10-01", "time": "08:00"})
    assert status == 200
    _, kind, stream = _get(f"{http}/api/search/{body['id']}/events")
    assert kind.startswith("text/event-stream")
    events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
    assert events[-1]["done"] and events[-1]["journeys"][0]["price"] == 199.0


def test_diagnostics_download(http):
    status, body = _post(http + "/api/search", {"from": "Třeboň", "to": "Brašov",
                                                "date": "2026-10-01", "time": "07:00"})
    url = f"{http}/api/search/{body['id']}/diagnostics.txt?ui=" + urllib.parse.quote("Skrytí dopravci: –")
    with urllib.request.urlopen(url, timeout=5) as r:
        text = r.read().decode("utf-8")
        assert r.headers.get("Content-Type").startswith("text/plain")
        assert 'filename="diagnostika_Trebon-Brasov_2026-10-01_0700.txt"' in r.headers.get("Content-Disposition")
    assert "Odkud: Třeboň" in text and "Kam: Brašov" in text
    assert "== Výsledné spoje (1) ==" in text and "RegioJet" in text and "199 Kč" in text
    assert "Skrytí dopravci: –" in text and "== Co vrátili dopravci" in text
    with pytest.raises(urllib.error.HTTPError):
        _get(f"{http}/api/search/neznamy/diagnostics.txt")


def test_search_validation_error_is_readable(http):
    status, body = _post(http + "/api/search", {"from": "", "to": "Brno"})
    assert status == 400 and "odkud" in body["error"]


def test_parse_query_several_passengers():
    q = web.parse_query({"from": "Praha", "to": "Brno", "passengers": [
        {"age": 40}, {"age": 8}, {"age": 20, "isic": True}]})
    assert [p.age for p in q.passengers] == [40, 8, 20]
    assert q.passengers[2].category is FareCategory.STUDENT
    with pytest.raises(ValueError):
        web.parse_query({"from": "Praha", "to": "Brno", "passengers": [{"age": 30}] * 10})


def test_group_warns_about_single_passenger_providers():
    q = web.parse_query({"from": "Praha", "to": "Vídeň", "passengers": [{"age": 40}, {"age": 8}]})
    data = snapshot(web.SearchSession(q, ["RegioJet", "ÖBB"], []))
    assert any("ÖBB" in p["provider"] and "jednoho" in p["message"] for p in data["problems"])
    assert not any("RegioJet" in p["provider"] for p in data["problems"])


def test_parse_query_season_passes():
    q = web.parse_query({"from": "Praha", "to": "Brno", "passengers": [
        {"age": 40, "passes": {"PID": "p, 0 b", "IDS JMK": ["*"]}}, {"age": 8}]})
    assert q.passengers[0].pass_zones("PID") == frozenset({"P", "0", "B"})
    assert q.passengers[0].pass_zones("IDS JMK") == frozenset({"*"})
    assert q.passengers[1].pass_zones("PID") is None


def test_ping_reports_code_version_and_old_server_is_replaced(http):
    from vyhledavac import version

    port = int(http.rsplit(":", 1)[1])
    assert json.loads(_get(http + "/api/ping")[2])["version"] == version.fingerprint()
    assert web._running_version(port) == version.fingerprint()
    # bez hlavičky spouštěče se server nevypne (jiná stránka v prohlížeči to neumí)
    assert _post(http + "/api/shutdown", {})[0] == 404


def test_unknown_provider_is_reported_not_silently_dropped():
    q = web.parse_query({"from": "Třeboň", "to": "Domanín, Vrchy", "date": "2026-10-10", "time": "15:12"})
    s = web.SearchSession(q, ["RegioJet"], [], unknown=["IDSX"])
    problem = next(p for p in s.problems if p["provider"] == "IDSX")
    assert problem["kind"] == "error" and "starší verze" in problem["message"]


def test_cd_skips_places_without_railway():
    from vyhledavac.providers.cd import without_rail

    assert without_rail("Domanín, Vrchy")
    assert not without_rail("Třeboň") and not without_rail("Praha") and not without_rail("Wien")


def test_snapshots_are_throttled_but_the_last_one_always_arrives():
    """Deset odpovědí naráz = nejvýš dva snímky; konec se pošle hned."""
    s = session(("RegioJet", "FlixBus"))
    start = s.version

    async def burst():
        for _ in range(10):
            s.on_partial(ProviderResult(provider="RegioJet", journeys=[]))
        quick = s.version
        await asyncio.sleep(web.PUBLISH_EVERY + 0.1)
        assert quick - start <= 1 and s.version - quick <= 1
        s.on_partial(ProviderResult(provider="FlixBus", journeys=[]))
        s.finish()

    asyncio.run(burst())
    data = snapshot(s)
    assert data["done"] and [p["status"] for p in data["providers"]] == ["empty", "empty"]


def test_in_karta_reaches_the_query():
    q = web.parse_query({"from": "Praha", "to": "Brno", "passengers": [{"age": 30, "inKarta": 50}, {"age": 30, "inKarta": "25"}]})
    assert [p.cards for p in q.passengers] == [(DiscountCard.CZ_IN_50,), (DiscountCard.CZ_IN_25,)]


def test_cheaper_combinations_appear_before_all_hacks_finish():
    s = web.SearchSession(query(), ["RegioJet"], ["split_ticket", "idos_complete"])
    s.on_partial(ProviderResult(provider="RegioJet", journeys=[make_journey(provider="RegioJet", price=500)]))
    s.on_hack("split_ticket", [make_journey(provider="ČD + ÖBB", price=300, dep=at(9))], True)
    data = snapshot(s)
    assert [j["price"] for j in data["journeys"]] == [500.0, 300.0]
    assert data["hacks"] == {"done": 1, "total": 2} and not data["done"]


def test_answer_from_memory_is_not_a_problem():
    from vyhledavac.memory import MEMORY_NOTE

    s = session()
    s.on_partial(ProviderResult(provider="RegioJet", journeys=[make_journey(provider="RegioJet", price=240)],
                                cached=True, notes=[f"{MEMORY_NOTE} (před 2 min)"]))
    data = snapshot(s)
    status = next(p for p in data["providers"] if p["name"] == "RegioJet")
    assert "z paměti" in status["detail"] and "výhradou" not in status["detail"]
    assert data["problems"] == []


def test_same_price_prefers_the_carrier_over_idos():
    from vyhledavac.filters.builtin import Deduplicate

    idos = make_journey(provider="IDS", dep=at(9), arr=at(11), price=619)
    direct = make_journey(provider="RegioJet", dep=at(9), arr=at(11), price=619)
    for pair in ([idos, direct], [direct, idos]):
        assert [j.provider for j in Deduplicate().apply(pair, query())] == ["RegioJet"]


def test_bare_main_station_gets_its_city():
    from vyhledavac.transitous import stop_name

    assert stop_name({"name": "Hlavní nádraží", "lat": 49.19035, "lon": 16.612343}) == "Brno hl.n."
    assert stop_name({"name": "Hlavní nádraží"}) == "Hlavní nádraží"
    assert stop_name({"name": "Břeclav, autobusové nádraží", "lat": 48.75, "lon": 16.89}).startswith("Břeclav")
