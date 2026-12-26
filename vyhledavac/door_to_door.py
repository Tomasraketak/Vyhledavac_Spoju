"""Plánování spojení z adresy na adresu (pěšky / na kole na zastávku i ze zastávky).

Řeší dva reálné problémy dopravy z vesnic i městských adres:

1. **Přímý start a cíl na adrese** – např. *Domanín 87* → *Telč, náměstí*.
   Adresa se převede na souřadnice přes Mapy.cz REST API (nebo záložní
   geokodér), vyhledají se nejbližší zastávky i přesné trasy pěšky / na kole
   a spojení dostane úvodní a závěrečný úsek s reálnou vzdáleností, časem a
   odkazem do Mapy.com.
2. **Alternativní dopravní uzly v dosahu** – např. u *Domanín 87* vyhledávač
   nezkusí jen nejbližší vesnickou zastávku *Domanín, Vrchy*, ale automaticky
   přidá i nedaleký silnější uzel *Třeboň* (~4,6 km, autobusové i vlakové
   nádraží). Pokud je cesta z Třeboně (po dojezdu na kole nebo pěšky) výrazně
   rychlejší nebo levnější než z vesnice, ukáže se rovnou v hlavních výsledcích
   vedle sebe k přímému porovnání.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

import httpx

from . import geo, mapy, stations, transitous
from .cache import Cache
from .models import (
    ACCESS_MODES,
    FareStatus,
    Journey,
    Leg,
    Mode,
    ProviderResult,
    SearchQuery,
    SearchResult,
    Stop,
    sort_journeys,
)
from .normalize import normalize, same_place
from .trace import trace

log = logging.getLogger(__name__)

STOPS_TTL = 24 * 3600

#: Výchozí maximální doba přístupu v minutách (pokrývá i pěší/cyklo dojezd do sousedního města).
DEFAULT_MAX_MINUTES: dict[str, int] = {
    "walk": 65,
    "bike": 50,
}

#: Výchozí vzdušný poloměr hledání zastávek a uzlů (km).
DEFAULT_RADIUS_KM: dict[str, float] = {
    "walk": 6.5,
    "bike": 15.0,
}

#: Rezerva na nástup na zastávce (pěšky 3 min, na kole 5 min na zamčení kola).
BOARDING_BUFFER_MIN: dict[str, int] = {
    "walk": 3,
    "bike": 5,
}
ALIGHTING_BUFFER_MIN = 2


@dataclass(frozen=True, slots=True)
class NearbyStop:
    """Zastávka z Transitous v okolí adresy, obohacená o důležitost z lokální DB."""

    name: str
    lat: float
    lon: float
    air_km: float
    score: int = 0
    kind: str = "b"          # c = obec, t = vlak, b = autobus
    obec: str = ""
    stop_id: str = ""

    @property
    def is_rail(self) -> bool:
        low = self.name.lower()
        return (
            self.kind == "t"
            or "czptt" in self.stop_id.lower()
            or "žel." in low
            or "hl.n" in low
            or "hl. n" in low
            or "hbf" in low
        )


@dataclass(slots=True)
class AccessCandidate:
    """Jedna kandidátní nástupní nebo výstupní oblast (nejbližší zastávka nebo uzel)."""

    query_name: str
    anchor_name: str
    lat: float
    lon: float
    route: mapy.RouteInfo
    is_hub: bool = False
    score: int = 0
    local_reference: str = ""


@dataclass(slots=True)
class ResolvedEndpoint:
    """Vyřešený konec cesty: buď prostý název zastávky, nebo geokódovaná adresa + kandidáti."""

    raw_text: str
    access_mode: str                             # "none" | "walk" | "bike"
    point: mapy.GeoPoint | None = None
    candidates: list[AccessCandidate] = dataclasses.field(default_factory=list)
    stop_coords: dict[str, tuple[float, float]] = dataclasses.field(default_factory=dict)


def _clean_stop_query_name(name: str) -> str:
    """Odstraní cizí přívěsky jako „Třeboň (bus station)“ → „Třeboň“."""
    cleaned = name.strip()
    if cleaned.lower().endswith("(bus station)"):
        cleaned = cleaned[:-len("(bus station)")].strip()
    return cleaned


def _bbox_for(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    dlat = radius_km / 111.0
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    dlon = radius_km / (111.0 * cos_lat)
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon


async def fetch_nearby_stops(
    lat: float,
    lon: float,
    radius_km: float,
    cache: Cache,
    client: httpx.AsyncClient,
) -> list[NearbyStop]:
    """Načte zastávky v okolí ``(lat, lon)`` z Transitous ``/api/v1/map/stops`` (s cache)."""
    # Zaokrouhlení na ~500 m mřížku kvůli sdílení cache mezi blízkými adresami.
    ck = f"stops:{round(lat, 2):.2f},{round(lon, 2):.2f}:{round(radius_km, 1):.1f}"
    raw_stops = cache.get("door2door", ck)
    if raw_stops is None:
        min_lat, min_lon, max_lat, max_lon = _bbox_for(lat, lon, radius_km)
        try:
            resp = await client.get(
                f"{transitous.API}/v1/map/stops",
                params={"min": f"{min_lat:.5f},{min_lon:.5f}", "max": f"{max_lat:.5f},{max_lon:.5f}"},
                headers={"User-Agent": transitous.USER_AGENT},
            )
            if resp.status_code == 200:
                raw_stops = resp.json() or []
                cache.set("door2door", ck, raw_stops, ttl=STOPS_TTL)
            else:
                log.warning("Transitous map/stops vrátil HTTP %d", resp.status_code)
                raw_stops = []
        except Exception as exc:  # noqa: BLE001
            log.warning("Transitous map/stops selhal: %s", exc)
            raw_stops = []

    by_key: dict[str, NearbyStop] = {}
    for row in raw_stops or []:
        name = str(row.get("name") or "").strip()
        slat, slon = row.get("lat"), row.get("lon")
        if not name or slat is None or slon is None:
            continue
        air = geo.km((lat, lon), (float(slat), float(slon)))
        if air > radius_km * 1.15:
            continue
        clean = _clean_stop_query_name(name)
        pl = stations.place(clean) or stations.place(name)
        score = pl.score if pl is not None else 0
        kind = pl.kind if pl is not None else "b"
        obec = (pl.obec or (pl.name if pl.kind == "c" else "")) if pl is not None else ""
        stop = NearbyStop(
            name=clean,
            lat=float(slat),
            lon=float(slon),
            air_km=air,
            score=score,
            kind=kind,
            obec=obec,
            stop_id=str(row.get("stopId") or ""),
        )
        key = normalize(clean)
        prev = by_key.get(key)
        # U více nástupišť téže zastávky necháme nejbližší (nebo železniční, pokud má vyšší skóre).
        if prev is None or (stop.score > prev.score and abs(stop.air_km - prev.air_km) < 0.4) or stop.air_km < prev.air_km:
            by_key[key] = stop
    return sorted(by_key.values(), key=lambda s: s.air_km)


def _hub_name_for(stop: NearbyStop) -> str:
    """Jméno dopravního uzlu (obce / města) zastávky."""
    if stop.obec:
        return stop.obec
    if "," in stop.name:
        return stop.name.split(",", 1)[0].strip()
    return stop.name


def select_stop_candidates(
    stops: Sequence[NearbyStop],
    access_mode: str,
    *,
    is_origin: bool,
    fallback_label: str,
    fallback_point: tuple[float, float],
) -> list[tuple[str, str, float, float, bool, int]]:
    """Vybere nejbližší zastávku + 1–2 silnější dopravní uzly v dosahu.

    Vrací seznam ``(query_name, anchor_name, lat, lon, is_hub, score)``.
    """
    if not stops:
        return [(fallback_label, fallback_label, fallback_point[0], fallback_point[1], False, 0)]

    known = [s for s in stops if s.score > 0]
    pool = known or list(stops)

    # 1. Nejbližší použitelná zastávka
    closest = min(pool, key=lambda s: s.air_km)
    closest_muni = _hub_name_for(closest)
    closest_muni_norm = normalize(closest_muni)

    # Zjistíme, zda samotná obec nejbližší zastávky je větší uzel kousek od adresy
    # (např. Telč, Hradecká škola 0,3 km vs Telč, aut.nádr. / Telč 0,85 km) – pak
    # hledání na název města „Telč“ pokryje všechny zastávky i nádraží v obci najednou.
    same_muni_stops = [s for s in pool if normalize(_hub_name_for(s)) == closest_muni_norm]
    same_muni_best = max(same_muni_stops, key=lambda s: (s.score, s.is_rail, -s.air_km))
    local_hub_radius = 1.5 if access_mode == "walk" else 2.5

    if same_muni_best.score >= 2500 and same_muni_best.air_km <= local_hub_radius:
        primary_query = closest_muni
        primary_anchor = closest.name
        primary_lat, primary_lon = closest.lat, closest.lon
        primary_score = same_muni_best.score
    else:
        primary_query = closest.name
        primary_anchor = closest.name
        primary_lat, primary_lon = closest.lat, closest.lon
        primary_score = max(closest.score, same_muni_best.score if same_muni_best.air_km <= 1.0 else closest.score)

    selected: list[tuple[str, str, float, float, bool, int]] = [
        (primary_query, primary_anchor, primary_lat, primary_lon, False, primary_score)
    ]
    used_munis = {closest_muni_norm}

    # 2. Alternativní silnější uzly v okolí (např. Třeboň od Domanína!)
    # Grupujeme podle obce/uzlu a bereme nejbližší silnou zastávku (nádraží / aut.nádr.).
    hubs_by_muni: dict[str, list[NearbyStop]] = {}
    for s in pool:
        muni = _hub_name_for(s)
        mkey = normalize(muni)
        if not mkey or mkey in used_munis:
            continue
        hubs_by_muni.setdefault(mkey, []).append(s)

    scored_hubs: list[tuple[float, str, NearbyStop, int]] = []
    min_hub_score = max(1200, int(primary_score * 1.8))
    for mkey, group in hubs_by_muni.items():
        # Důležitost uzlu: maximum ze zastávek a záznamu obce v databázi.
        muni_name = _hub_name_for(group[0])
        muni_place = stations.place(muni_name)
        best_stop_score = max(s.score for s in group)
        hub_score = max(best_stop_score, muni_place.score if muni_place else 0)
        has_rail = any(s.is_rail for s in group)
        effective_score = int(hub_score * (1.25 if has_rail else 1.0))
        if effective_score < min_hub_score:
            continue
        # Kotva uzlu: preferujeme aut.nádr. / železniční stanici / nejvyšší skóre blízko k adrese.
        anchor = min(
            group,
            key=lambda s: (
                not ("aut.nadr" in normalize(s.name) or s.is_rail or s.kind == "c"),
                s.air_km,
                -s.score,
            ),
        )
        # Hodnota uzlu: velký uzel blízko (Třeboň 4,6 km, score 10k) vyhraje nad vzdálenou obcí.
        rank = effective_score / (1.0 + anchor.air_km ** 1.35)
        scored_hubs.append((rank, muni_name, anchor, hub_score))

    scored_hubs.sort(key=lambda item: -item[0])
    # Na začátku (nástup) zkoušíme až 2 alternativní uzly na kole / 1 pěšky;
    # v cíli (výstup) nejvýš 1 alternativní uzel, aby dotaz zůstal rychlý.
    max_alt = (2 if access_mode == "bike" else 1) if is_origin else 1
    for _, muni_name, anchor, hub_score in scored_hubs[:max_alt]:
        selected.append((muni_name, anchor.name, anchor.lat, anchor.lon, True, hub_score))
        used_munis.add(normalize(muni_name))

    return selected


def _build_stop_coord_map(stops: Sequence[NearbyStop]) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    for s in stops:
        key = normalize(s.name)
        if key and key not in out:
            out[key] = (s.lat, s.lon)
        # Také tvar bez přívěsku města u zastávek „Třeboň, aut.nádr.“
        if "," in s.name:
            short = normalize(s.name.replace(",", " "))
            out.setdefault(short, (s.lat, s.lon))
    return out


def _lookup_stop_coords(
    stop_name: str,
    stop_coords: dict[str, tuple[float, float]],
    fallback: tuple[float, float],
) -> tuple[float, float]:
    """Najde přesné souřadnice nástupní / výstupní zastávky spoje."""
    key = normalize(stop_name)
    if key in stop_coords:
        return stop_coords[key]
    flat = normalize(stop_name.replace(",", " "))
    if flat in stop_coords:
        return stop_coords[flat]
    # Částečná shoda (např. „Třeboň, aut.nádr.“ vs „Třeboň, aut.nádr. (stan. 3)“).
    tokens = [w for w in flat.split() if len(w) >= 3]
    best_match: tuple[int, tuple[float, float]] | None = None
    for k, coords in stop_coords.items():
        if k == key or key.startswith(k) or k.startswith(key):
            return coords
        if tokens:
            hits = sum(1 for t in tokens if t in k)
            if hits >= max(2, len(tokens) - 1):
                if best_match is None or hits > best_match[0]:
                    best_match = (hits, coords)
    if best_match is not None:
        return best_match[1]
    return fallback


async def resolve_endpoint(
    text: str,
    access_mode: str,
    coords: tuple[float, float] | None,
    max_minutes: int | None,
    *,
    is_origin: bool,
    mapy_client: mapy.MapyClient,
    cache: Cache,
) -> ResolvedEndpoint:
    """Vyřeší jeden konec cesty (geokódování adresy + výběr nejbližších zastávek a uzlů)."""
    if access_mode not in ("walk", "bike"):
        return ResolvedEndpoint(raw_text=text, access_mode="none")

    point: mapy.GeoPoint | None
    if coords is not None:
        point = mapy.GeoPoint(name=text, lat=float(coords[0]), lon=float(coords[1]), source="coords")
    else:
        point = await mapy_client.geocode(text)
    if point is None:
        raise ValueError(f"Nepodařilo se najít polohu adresy {text!r}.")

    cap_min = max_minutes if (max_minutes is not None and max_minutes > 0) else DEFAULT_MAX_MINUTES[access_mode]
    radius_km = DEFAULT_RADIUS_KM[access_mode]
    if max_minutes is not None and max_minutes > 0:
        # Poloměr přizpůsobíme zadanému časovému stropu.
        rate = 0.095 if access_mode == "walk" else 0.32
        radius_km = max(1.5, min(25.0 if access_mode == "bike" else 10.0, max_minutes * rate))

    http = await mapy_client._client()
    stops = await fetch_nearby_stops(point.lat, point.lon, radius_km, cache, http)
    stop_coords = _build_stop_coord_map(stops)

    raw_cands = select_stop_candidates(
        stops,
        access_mode,
        is_origin=is_origin,
        fallback_label=point.municipality or text,
        fallback_point=(point.lat, point.lon),
    )

    routes = await mapy_client.route_many(
        (point.lat, point.lon),
        [(c[2], c[3]) for c in raw_cands],
        access_mode,
        reverse=not is_origin,
    )

    local_ref = raw_cands[0][0]
    candidates: list[AccessCandidate] = []
    for (q_name, a_name, la, lo, is_hub, score), rinfo in zip(raw_cands, routes):
        # Nejbližší zastávku necháme vždy; alternativní uzel jen pokud se vejde do limitu.
        if is_hub and rinfo.duration_minutes > cap_min:
            continue
        candidates.append(AccessCandidate(
            query_name=q_name,
            anchor_name=a_name,
            lat=la,
            lon=lo,
            route=rinfo,
            is_hub=is_hub,
            score=score,
            local_reference=local_ref,
        ))
    trace(
        f"🗺 {'nástup' if is_origin else 'výstup'} ({access_mode}) z {point.display_name}: "
        + ", ".join(
            f"{c.query_name} ({c.route.km_label}, {c.route.duration_minutes} min{' · uzel' if c.is_hub else ''})"
            for c in candidates
        )
    )
    return ResolvedEndpoint(
        raw_text=text,
        access_mode=access_mode,
        point=point,
        candidates=candidates,
        stop_coords=stop_coords,
    )


def _access_leg(
    origin: str,
    destination: str,
    departure: dt.datetime,
    arrival: dt.datetime,
    access_mode: str,
    rinfo: mapy.RouteInfo,
    *,
    start_coord: tuple[float, float] | None = None,
    end_coord: tuple[float, float] | None = None,
) -> Leg:
    mode = Mode.BIKE if access_mode == "bike" else Mode.WALK
    verb = "Na kole" if mode is Mode.BIKE else "Pěšky"
    carrier = "Odhad trasy" if rinfo.estimated else "Mapy.cz"
    stops = [
        Stop(
            name=origin,
            departure=departure,
            lat=start_coord[0] if start_coord else None,
            lon=start_coord[1] if start_coord else None,
        ),
        Stop(
            name=destination,
            arrival=arrival,
            lat=end_coord[0] if end_coord else None,
            lon=end_coord[1] if end_coord else None,
        ),
    ]
    return Leg(
        origin=origin,
        destination=destination,
        departure=departure,
        arrival=arrival,
        mode=mode,
        carrier=carrier,
        line=f"{verb} · {rinfo.km_label}",
        stops=stops,
        distance_m=rinfo.distance_m,
        map_link=rinfo.map_link,
    )


async def search_door_to_door(
    engine: Any,
    query: SearchQuery,
    *,
    on_partial: Callable[[ProviderResult], None] | None = None,
    on_progress: Callable[[ProviderResult], None] | None = None,
    sort_by: str = "departure",
    enable_hacks: bool = True,
    mapy_client: mapy.MapyClient | None = None,
) -> SearchResult:
    """Hlavní orchestrátor hledání z adresy na adresu přes nejbližší zastávky i okolní uzly."""
    started = time.monotonic()
    owns_client = mapy_client is None
    client = mapy_client or mapy.MapyClient(api_key=query.mapy_api_key, cache=engine.cache)
    try:
        orig_ep, dest_ep = await asyncio.gather(
            resolve_endpoint(
                query.origin,
                query.origin_access,
                query.origin_coords,
                query.max_origin_minutes,
                is_origin=True,
                mapy_client=client,
                cache=engine.cache,
            ),
            resolve_endpoint(
                query.destination,
                query.destination_access,
                query.destination_coords,
                query.max_destination_minutes,
                is_origin=False,
                mapy_client=client,
                cache=engine.cache,
            ),
        )

        orig_cands = orig_ep.candidates or [
            AccessCandidate(
                query_name=query.origin, anchor_name=query.origin,
                lat=0.0, lon=0.0,
                route=mapy.RouteInfo(0, 0, "foot_fast", "", estimated=False),
            )
        ]
        dest_cands = dest_ep.candidates or [
            AccessCandidate(
                query_name=query.destination, anchor_name=query.destination,
                lat=0.0, lon=0.0,
                route=mapy.RouteInfo(0, 0, "foot_fast", "", estimated=False),
            )
        ]

        # Seznam dvojic (nástupní kandidát, výstupní kandidát)
        pairs: list[tuple[AccessCandidate, AccessCandidate]] = []
        for oc in orig_cands:
            for dc in dest_cands:
                if same_place(oc.query_name, dc.query_name):
                    continue
                pairs.append((oc, dc))

        # Pokud jsou oba konce velmi blízko u sebe, zkusíme i přímou pěší / cyklo trasu.
        direct_journeys: list[Journey] = []
        if orig_ep.point is not None and dest_ep.point is not None:
            direct_mode = "bike" if "bike" in (orig_ep.access_mode, dest_ep.access_mode) else "walk"
            max_direct_km = 18.0 if direct_mode == "bike" else 5.0
            if geo.km((orig_ep.point.lat, orig_ep.point.lon), (dest_ep.point.lat, dest_ep.point.lon)) <= max_direct_km:
                dr = await client.route(
                    (orig_ep.point.lat, orig_ep.point.lon),
                    (dest_ep.point.lat, dest_ep.point.lon),
                    direct_mode,
                )
                dep = query.departure
                arr = dep + dt.timedelta(minutes=dr.duration_minutes)
                leg = _access_leg(
                    orig_ep.point.display_name, dest_ep.point.display_name, dep, arr, direct_mode, dr,
                    start_coord=(orig_ep.point.lat, orig_ep.point.lon),
                    end_coord=(dest_ep.point.lat, dest_ep.point.lon),
                )
                direct_journeys.append(Journey(
                    provider="Mapy.cz" if not dr.estimated else "Odhad trasy",
                    legs=[leg],
                    fare_status=FareStatus.UNKNOWN,
                    deep_link=dr.map_link,
                    notes=[f"Přímá cesta bez MHD/vlaku/busu ({dr.km_label}, {dr.duration_minutes} min)."],
                ))

        # Spustíme dílčí hledání veřejné dopravy souběžně pro všechny dvojice kandidátů.
        from .engine import SearchEngine

        # Sdílený stav pro průtok průběžných hlášení (jen z prvního páru, aby se UI nezahltilo).
        async def run_pair(idx: int, oc: AccessCandidate, dc: AccessCandidate) -> tuple[AccessCandidate, AccessCandidate, SearchResult]:
            lead_min = 0
            if orig_ep.access_mode in ("walk", "bike"):
                lead_min = oc.route.duration_minutes + BOARDING_BUFFER_MIN[orig_ep.access_mode]
            sub_q = query.replace(
                origin=oc.query_name,
                destination=dc.query_name,
                departure=query.departure + dt.timedelta(minutes=lead_min),
                origin_access="none",
                destination_access="none",
                origin_coords=None,
                destination_coords=None,
            )
            sub_engine = SearchEngine(
                engine.providers,
                filters=engine.pipeline,
                hacks=engine.hacks,
                cache=engine.cache,
                converter=engine.converter,
                concurrency=engine.concurrency,
                provider_timeout=engine.provider_timeout,
                skip_browser_in_hacks=engine.skip_browser_in_hacks,
            )
            sub_res = await sub_engine.search(
                sub_q,
                on_partial=on_partial if idx == 0 else None,
                on_progress=on_progress if idx == 0 else None,
                sort_by=sort_by,
                enable_hacks=enable_hacks,
            )
            return oc, dc, sub_res

        pair_results = await asyncio.gather(*(run_pair(i, oc, dc) for i, (oc, dc) in enumerate(pairs)))

        # Nasbíráme unikátní skutečné nástupní / výstupní zastávky pro přesné routování z Mapy.cz.
        board_targets: dict[tuple[float, float], tuple[float, float]] = {}
        alight_targets: dict[tuple[float, float], tuple[float, float]] = {}

        raw_items: list[tuple[AccessCandidate, AccessCandidate, Journey, tuple[float, float] | None, tuple[float, float] | None]] = []
        for oc, dc, sub_res in pair_results:
            for j in sub_res.journeys:
                rides = [leg for leg in j.legs if leg.mode not in ACCESS_MODES] or j.legs
                b_coord = None
                a_coord = None
                if orig_ep.point is not None:
                    b_coord = _lookup_stop_coords(rides[0].origin, orig_ep.stop_coords, (oc.lat, oc.lon))
                    board_targets[b_coord] = b_coord
                if dest_ep.point is not None:
                    a_coord = _lookup_stop_coords(rides[-1].destination, dest_ep.stop_coords, (dc.lat, dc.lon))
                    alight_targets[a_coord] = a_coord
                raw_items.append((oc, dc, j, b_coord, a_coord))

        board_routes: dict[tuple[float, float], mapy.RouteInfo] = {}
        if orig_ep.point is not None and board_targets:
            b_list = list(board_targets.values())
            r_list = await client.route_many(
                (orig_ep.point.lat, orig_ep.point.lon), b_list, orig_ep.access_mode, reverse=False
            )
            board_routes = dict(zip(b_list, r_list))

        alight_routes: dict[tuple[float, float], mapy.RouteInfo] = {}
        if dest_ep.point is not None and alight_targets:
            a_list = list(alight_targets.values())
            r_list = await client.route_many(
                (dest_ep.point.lat, dest_ep.point.lon), a_list, dest_ep.access_mode, reverse=True
            )
            alight_routes = dict(zip(a_list, r_list))

        # Sestavíme výsledné spoje s úvodním a závěrečným pěším / cyklo úsekem.
        wrapped: list[Journey] = list(direct_journeys)
        cap_orig = query.max_origin_minutes or DEFAULT_MAX_MINUTES.get(orig_ep.access_mode, 65)
        cap_dest = query.max_destination_minutes or DEFAULT_MAX_MINUTES.get(dest_ep.access_mode, 65)

        for oc, dc, j, b_coord, a_coord in raw_items:
            legs = list(j.legs)
            notes = list(j.notes)

            if orig_ep.point is not None and b_coord is not None:
                rinfo = board_routes[b_coord]
                if oc.is_hub and rinfo.duration_minutes > cap_orig:
                    continue
                buf = dt.timedelta(minutes=BOARDING_BUFFER_MIN[orig_ep.access_mode])
                dur = dt.timedelta(minutes=rinfo.duration_minutes)
                leg_arr = legs[0].departure - buf
                leg_dep = leg_arr - dur
                if leg_dep < query.departure - dt.timedelta(minutes=2):
                    continue
                first_leg = _access_leg(
                    orig_ep.point.display_name, legs[0].origin, leg_dep, leg_arr, orig_ep.access_mode, rinfo,
                    start_coord=(orig_ep.point.lat, orig_ep.point.lon),
                    end_coord=b_coord,
                )
                legs.insert(0, first_leg)
                if oc.is_hub:
                    icon_mark = "🚲" if orig_ep.access_mode == "bike" else "🚶"
                    how = "na kole" if orig_ep.access_mode == "bike" else "pěšky"
                    notes.insert(
                        0,
                        f"{icon_mark} Alternativní nástup: {legs[1].origin} ({rinfo.km_label}, "
                        f"{rinfo.duration_minutes} min {how} místo {oc.local_reference}).",
                    )

            if dest_ep.point is not None and a_coord is not None:
                rinfo = alight_routes[a_coord]
                if dc.is_hub and rinfo.duration_minutes > cap_dest:
                    continue
                buf = dt.timedelta(minutes=ALIGHTING_BUFFER_MIN)
                dur = dt.timedelta(minutes=rinfo.duration_minutes)
                leg_dep = legs[-1].arrival + buf
                leg_arr = leg_dep + dur
                last_leg = _access_leg(
                    legs[-1].destination, dest_ep.point.display_name, leg_dep, leg_arr, dest_ep.access_mode, rinfo,
                    start_coord=a_coord,
                    end_coord=(dest_ep.point.lat, dest_ep.point.lon),
                )
                legs.append(last_leg)
                if dc.is_hub:
                    icon_mark = "🚲" if dest_ep.access_mode == "bike" else "🚶"
                    how = "na kole" if dest_ep.access_mode == "bike" else "pěšky"
                    notes.append(
                        f"{icon_mark} Alternativní výstup: {legs[-2].destination} ({rinfo.km_label}, "
                        f"{rinfo.duration_minutes} min {how} do cíle).",
                    )

            wrapped.append(dataclasses.replace(j, legs=legs, notes=notes))

        # Sloučíme duplicity napříč páry (stejný odjezd, příjezd, linky a nástupní zastávka).
        wrapped = _dedupe_wrapped(wrapped)

        effective_sort = "departure" if query.connections_only and sort_by == "price" else sort_by
        wrapped = sort_journeys(wrapped, by=effective_sort)
        # Respektujeme cenové / limitní filtry (ale bez nového zkracování okna, časy už sedí).
        if not query.connections_only and any(f.name == "pareto" for f in engine.pipeline.filters):
            wrapped = [f for f in engine.pipeline.filters if f.name == "pareto"][0].apply(wrapped, query)
        limit_filters = [f for f in engine.pipeline.filters if f.name == "limit"]
        if limit_filters:
            wrapped = limit_filters[0].apply(wrapped, query)
        wrapped = sort_journeys(wrapped, by=effective_sort)

        # Agregace výsledků a poznámek dopravců
        provider_results: list[ProviderResult] = []
        seen_providers: dict[str, ProviderResult] = {}
        for _, _, sub_res in pair_results:
            for pr in sub_res.provider_results:
                prev = seen_providers.get(pr.provider)
                if prev is None or (prev.error and pr.ok) or len(pr.journeys) > len(prev.journeys):
                    seen_providers[pr.provider] = pr
        provider_results.extend(seen_providers.values())

        # Informativní poznámka o Mapy.cz a vybraných nástupních/výstupních uzlech.
        access_notes: list[str] = []
        if orig_ep.point is not None and orig_ep.candidates:
            parts = ", ".join(
                f"{c.query_name} ({c.route.km_label}, {c.route.duration_minutes} min)"
                for c in orig_ep.candidates
            )
            access_notes.append(f"Nástupní body ({'na kole' if orig_ep.access_mode == 'bike' else 'pěšky'}): {parts}.")
        if dest_ep.point is not None and dest_ep.candidates:
            parts = ", ".join(
                f"{c.query_name} ({c.route.km_label}, {c.route.duration_minutes} min)"
                for c in dest_ep.candidates
            )
            access_notes.append(f"Výstupní body ({'na kole' if dest_ep.access_mode == 'bike' else 'pěšky'}): {parts}.")
        if not client.api_key:
            access_notes.append(
                "Mapy.cz API klíč není nastaven – trasy pěšky/na kole jsou orientační odhad "
                "(přesné trasy po cestách a cyklostezkách i našeptávač adres zapnete zadáním "
                "bezplatného klíče z developer.mapy.com)."
            )
        elif client.last_error:
            access_notes.append(f"Mapy.cz API upozornění: {client.last_error} (použit záložní odhad).")

        provider_results.append(ProviderResult(
            provider="Mapy.cz",
            journeys=direct_journeys,
            elapsed=time.monotonic() - started,
            notes=access_notes,
        ))
        return SearchResult(query=query, journeys=wrapped, provider_results=provider_results)
    finally:
        if owns_client:
            await client.aclose()


def _dedupe_wrapped(journeys: list[Journey]) -> list[Journey]:
    """Sloučí shodné door-to-door spoje (ponechá levnější / podrobnější)."""
    best: dict[tuple, Journey] = {}
    for j in journeys:
        rides = tuple(
            (leg.origin, leg.destination, leg.line, leg.departure)
            for leg in j.legs
            if leg.mode not in ACCESS_MODES
        )
        key = (rides, j.departure, j.arrival, j.is_hack)
        cur = best.get(key)
        if cur is None:
            best[key] = j
            continue
        if cur.price is None and j.price is not None:
            best[key] = j
        elif j.price is not None and cur.price is not None and j.price < cur.price:
            best[key] = j
    return list(best.values())
