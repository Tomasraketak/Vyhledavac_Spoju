"""Sestavení kompletní mapy libovolného spoje (pěšky / kolo / bus / vlak / MHD + přestupy).

Volá se na vyžádání při rozkliknutí detailu spoje ve webovém rozhraní
(``POST /api/route-map``). Pro každý úsek spoje:

1. Zjistí přesné souřadnice výchozí, cílové i nácestných zastávek (z uložených
   souřadnic úseku, z odkazu Mapy.cz, z lokální databáze měst, z Transitous
   ``/api/v1/geocode`` pro české i evropské zastávky a případně z Mapy.cz / Nominatim).
2. Odfiltruje zjevné jmenovce (např. obec stejného jména na druhé straně republiky)
   podle polohy sousedních zastávek.
3. Pro pěší / cyklo úseky (a při nastaveném Mapy.cz klíči i pro regionální autobusy)
   stáhne skutečnou geometrii po cestách z Mapy.cz ``/v1/routing/route``; pro vlaky,
   tramvaje, metro i při režimu bez klíče propojí skutečnou posloupnost zastávek.
4. Vyznačí start, nástup, každý přestup (včetně doby přestupu a navazující linky),
   výstup a cíl.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import urllib.parse
from typing import Any, Sequence

import httpx

from . import geo, mapy, stations, transitous
from .cache import Cache, get_cache
from .normalize import normalize

log = logging.getLogger(__name__)

STOP_GEO_TTL = 30 * 24 * 3600
MAX_MID_STOPS_PER_LEG = 18
ACCESS_MODES = frozenset({"walk", "bike"})


def _parse_map_link_coords(url: str | None) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """Vytáhne ``(start_latlon, end_latlon)`` z odkazu ``mapy.com/fnc/v1/route?start=lon,lat&end=lon,lat``."""
    if not url:
        return None, None
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    except Exception:
        return None, None

    def parse_pair(key: str) -> tuple[float, float] | None:
        raw = (qs.get(key) or [""])[0]
        parts = raw.split(",")
        if len(parts) != 2:
            return None
        try:
            lon, lat = float(parts[0]), float(parts[1])
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return (lat, lon)
        except ValueError:
            return None
        return None

    return parse_pair("start"), parse_pair("end")


def _hhmm(iso: str | None) -> str:
    if not iso or len(iso) < 16:
        return ""
    return iso[11:16]


def _minutes_diff(dep_iso: str | None, arr_iso: str | None) -> int | None:
    if not dep_iso or not arr_iso:
        return None
    try:
        t1 = dt.datetime.fromisoformat(arr_iso)
        t2 = dt.datetime.fromisoformat(dep_iso)
        return int(round((t2 - t1).total_seconds() / 60.0))
    except ValueError:
        return None


def _sample_mid_stops(stops: Sequence[dict[str, Any]], max_count: int = MAX_MID_STOPS_PER_LEG) -> list[dict[str, Any]]:
    """Vrátí nácestné zastávky (bez první a poslední); dlouhé linky rovnoměrně zředí."""
    if len(stops) <= 2:
        return []
    mids = list(stops[1:-1])
    if len(mids) <= max_count:
        return mids
    step = (len(mids) - 1) / (max_count - 1)
    return [mids[round(i * step)] for i in range(max_count)]


def _pick_best_candidate(
    name: str,
    candidates: Sequence[dict[str, Any]],
    *,
    hint: tuple[float, float] | None,
) -> tuple[float, float] | None:
    """Vybere nejlepší souřadnice z kandidátů (preferuje přesný název, správnou zemi a blízkost k ``hint``)."""
    if not candidates:
        return None
    target_norm = normalize(name)
    target_country = geo.country_of(name) or ""

    def score(c: dict[str, Any]) -> tuple[int, int, float]:
        lat, lon = float(c["lat"]), float(c["lon"])
        cnorm = normalize(str(c.get("name") or ""))
        ccountry = str(c.get("country") or "").upper()
        exact = 0 if cnorm == target_norm else (1 if target_norm in cnorm or cnorm in target_norm else 2)
        country_pen = 0
        if target_country and ccountry:
            country_pen = 0 if ccountry == target_country else 1
        elif not target_country and ccountry and ccountry != "CZ":
            country_pen = 1
        dist = geo.km(hint, (lat, lon)) if hint is not None else 0.0
        # Když máme hint, vzdálenost má rozhodující váhu u jmenovců (Domanín u Třeboně vs u Hodonína).
        if hint is not None:
            return (0 if dist <= 120.0 else 1, exact + country_pen, dist)
        return (country_pen, exact, 0.0 if c.get("kind") == "STOP" else 1.0)

    best = min(candidates, key=score)
    return (float(best["lat"]), float(best["lon"]))


async def _fetch_stop_candidates(
    name: str,
    *,
    mapy_client: mapy.MapyClient,
    http_client: httpx.AsyncClient,
    cache: Cache,
    sem: asyncio.Semaphore,
) -> list[dict[str, Any]]:
    """Načte seznam možných souřadnic pro název zastávky/místa (kešováno 30 dní)."""
    clean = name.strip()
    if not clean:
        return []
    ck = f"rmstop2:{normalize(clean)}"
    cached = cache.get("routemap", ck)
    if cached is not None:
        return cached

    cands: list[dict[str, Any]] = []

    # 1. Lokální databáze evropských měst (má přesné souřadnice).
    pl = stations.place(clean)
    if pl is not None and pl.lat is not None and pl.lon is not None:
        cands.append({
            "name": pl.name,
            "lat": float(pl.lat),
            "lon": float(pl.lon),
            "country": pl.code or "",
            "kind": "CITY",
        })

    # 2. Transitous /api/v1/geocode – zná všechny české zastávky CIS JŘ i evropská nádraží.
    async with sem:
        try:
            qtext = clean
            if pl is not None and pl.local and pl.country and normalize(pl.name) == normalize(clean):
                qtext = pl.local
            resp = await http_client.get(
                f"{transitous.API}/v1/geocode",
                params={"text": qtext, "language": "cs"},
                headers={"User-Agent": transitous.USER_AGENT},
            )
            if resp.status_code == 200:
                rows = resp.json() or []
                for r in rows[:8]:
                    rlat, rlon = r.get("lat"), r.get("lon")
                    if rlat is None or rlon is None:
                        continue
                    rid = str(r.get("id") or "")
                    cc = rid.split("-", 1)[0].upper() if "-" in rid and len(rid.split("-", 1)[0]) == 2 else ""
                    cands.append({
                        "name": str(r.get("name") or clean),
                        "lat": float(rlat),
                        "lon": float(rlon),
                        "country": cc,
                        "kind": str(r.get("type") or "STOP"),
                    })
        except Exception as exc:  # noqa: BLE001
            log.debug("Transitous geocode pro mapu (%s) selhal: %s", clean, exc)

    # 3. Pokud Transitous nic nenašel (např. konkrétní adresa domu), použijeme Mapy.cz / Nominatim.
    if not cands:
        async with sem:
            try:
                pt = await mapy_client.geocode(clean)
                if pt is not None:
                    cands.append({
                        "name": pt.name,
                        "lat": pt.lat,
                        "lon": pt.lon,
                        "country": pt.country_code,
                        "kind": "ADDR",
                    })
            except Exception as exc:  # noqa: BLE001
                log.debug("Mapy geocode pro mapu (%s) selhal: %s", clean, exc)

    if cands:
        cache.set("routemap", ck, cands[:10], ttl=STOP_GEO_TTL)
    return cands[:10]


async def build_route_map(
    legs: Sequence[dict[str, Any]],
    *,
    api_key: str | None = None,
    cache: Cache | None = None,
    mapy_client: mapy.MapyClient | None = None,
) -> dict[str, Any]:
    """Sestaví mapová data (polylines, zastávky, přestupy, bounding box) pro celý spoj."""
    if not legs:
        return {"bounds": None, "legs": [], "markers": [], "tileMode": "osm", "exactGeometry": False}

    cache_obj = cache or get_cache()
    owns_client = mapy_client is None
    client = mapy_client or mapy.MapyClient(api_key=api_key, cache=cache_obj, timeout=10.0)
    sem = asyncio.Semaphore(6)

    try:
        http_client = await client._client()

        # 1. Posbíráme už známé souřadnice z `stops` a `mapLink` a všechny názvy k dohledání.
        known_by_name: dict[str, tuple[float, float]] = {}
        leg_known_endpoints: list[tuple[tuple[float, float] | None, tuple[float, float] | None]] = []
        names_to_lookup: set[str] = set()

        for leg in legs:
            stops_raw = leg.get("stops") or []
            s_coord: tuple[float, float] | None = None
            e_coord: tuple[float, float] | None = None

            if stops_raw:
                first_s, last_s = stops_raw[0], stops_raw[-1]
                if first_s.get("lat") is not None and first_s.get("lon") is not None:
                    s_coord = (float(first_s["lat"]), float(first_s["lon"]))
                if last_s.get("lat") is not None and last_s.get("lon") is not None:
                    e_coord = (float(last_s["lat"]), float(last_s["lon"]))
                for st in stops_raw:
                    if st.get("lat") is not None and st.get("lon") is not None and st.get("name"):
                        known_by_name.setdefault(normalize(str(st["name"])), (float(st["lat"]), float(st["lon"])))

            ml_start, ml_end = _parse_map_link_coords(leg.get("mapLink"))
            if s_coord is None and ml_start is not None:
                s_coord = ml_start
            if e_coord is None and ml_end is not None:
                e_coord = ml_end

            orig_name = str(leg.get("from") or "").strip()
            dest_name = str(leg.get("to") or "").strip()
            if s_coord is not None and orig_name:
                known_by_name.setdefault(normalize(orig_name), s_coord)
            elif orig_name:
                names_to_lookup.add(orig_name)
            if e_coord is not None and dest_name:
                known_by_name.setdefault(normalize(dest_name), e_coord)
            elif dest_name:
                names_to_lookup.add(dest_name)

            for mid in _sample_mid_stops(stops_raw):
                mname = str(mid.get("name") or "").strip()
                if mname and (mid.get("lat") is None or mid.get("lon") is None):
                    if normalize(mname) not in known_by_name:
                        names_to_lookup.add(mname)

            leg_known_endpoints.append((s_coord, e_coord))

        # 2. Souběžně stáhneme kandidáty souřadnic pro všechny neznámé zastávky.
        lookup_list = sorted(names_to_lookup)
        cand_lists = await asyncio.gather(*(
            _fetch_stop_candidates(
                name, mapy_client=client, http_client=http_client, cache=cache_obj, sem=sem
            )
            for name in lookup_list
        ))
        candidates_by_norm: dict[str, list[dict[str, Any]]] = {
            normalize(name): cands for name, cands in zip(lookup_list, cand_lists)
        }

        # 3. Vybereme souřadnice hlavních koncových bodů (s postupným šířením proximity hintu).
        resolved_endpoints: list[list[tuple[float, float] | None]] = [
            [s, e] for s, e in leg_known_endpoints
        ]
        # První průchod: pevně známé nebo jednoznačné koncové body.
        anchor_hint: tuple[float, float] | None = next(
            (pt for pair in resolved_endpoints for pt in pair if pt is not None),
            None,
        )
        for i, leg in enumerate(legs):
            orig_name = str(leg.get("from") or "").strip()
            dest_name = str(leg.get("to") or "").strip()
            # Návaznost na konec předchozího úseku.
            if resolved_endpoints[i][0] is None and i > 0 and resolved_endpoints[i - 1][1] is not None:
                prev_dest = normalize(str(legs[i - 1].get("to") or ""))
                if prev_dest and prev_dest == normalize(orig_name):
                    resolved_endpoints[i][0] = resolved_endpoints[i - 1][1]
            if resolved_endpoints[i][0] is None:
                hint = resolved_endpoints[i - 1][1] if i > 0 and resolved_endpoints[i - 1][1] else anchor_hint
                pt = known_by_name.get(normalize(orig_name)) or _pick_best_candidate(
                    orig_name, candidates_by_norm.get(normalize(orig_name), []), hint=hint
                )
                resolved_endpoints[i][0] = pt
                if pt is not None:
                    anchor_hint = pt
            else:
                anchor_hint = resolved_endpoints[i][0]

            if resolved_endpoints[i][1] is None:
                # Pokud další úsek má známý začátek stejného jména, převezmeme ho!
                if i + 1 < len(legs) and resolved_endpoints[i + 1][0] is not None:
                    next_orig = normalize(str(legs[i + 1].get("from") or ""))
                    if next_orig and next_orig == normalize(dest_name):
                        resolved_endpoints[i][1] = resolved_endpoints[i + 1][0]
            if resolved_endpoints[i][1] is None:
                hint = resolved_endpoints[i][0] or anchor_hint
                pt = known_by_name.get(normalize(dest_name)) or _pick_best_candidate(
                    dest_name, candidates_by_norm.get(normalize(dest_name), []), hint=hint
                )
                resolved_endpoints[i][1] = pt
                if pt is not None:
                    anchor_hint = pt
            else:
                anchor_hint = resolved_endpoints[i][1]

        # 4. Sestavíme pro každý úsek zastávky a případně přesnou geometrii trasy.
        async def build_leg_geom(i: int, leg: dict[str, Any]) -> dict[str, Any]:
            mode = str(leg.get("mode") or "unknown").lower()
            orig_name = str(leg.get("from") or "").strip()
            dest_name = str(leg.get("to") or "").strip()
            s_pt, e_pt = resolved_endpoints[i]
            stops_raw = leg.get("stops") or []

            leg_stops: list[dict[str, Any]] = []
            if s_pt is not None:
                leg_stops.append({
                    "name": orig_name,
                    "lat": round(s_pt[0], 5),
                    "lon": round(s_pt[1], 5),
                    "time": _hhmm(leg.get("dep")),
                    "kind": "endpoint",
                })

            # Nácestné zastávky (s kontrolou proti jmenovcům mimo koridor úseku).
            chord_km = geo.km(s_pt, e_pt) if (s_pt and e_pt) else 0.0
            max_detour_sum = max(chord_km * 2.25 + 25.0, 60.0)
            prev_pt = s_pt
            for mid in _sample_mid_stops(stops_raw):
                mname = str(mid.get("name") or "").strip()
                if not mname:
                    continue
                if mid.get("lat") is not None and mid.get("lon") is not None:
                    mpt: tuple[float, float] | None = (float(mid["lat"]), float(mid["lon"]))
                else:
                    hint = prev_pt or e_pt
                    mpt = known_by_name.get(normalize(mname)) or _pick_best_candidate(
                        mname, candidates_by_norm.get(normalize(mname), []), hint=hint
                    )
                if mpt is None:
                    continue
                if s_pt and e_pt:
                    if geo.km(s_pt, mpt) + geo.km(mpt, e_pt) > max_detour_sum:
                        continue
                leg_stops.append({
                    "name": mname,
                    "lat": round(mpt[0], 5),
                    "lon": round(mpt[1], 5),
                    "time": _hhmm(mid.get("arr") or mid.get("dep")),
                    "kind": "mid",
                })
                prev_pt = mpt

            if e_pt is not None:
                leg_stops.append({
                    "name": dest_name,
                    "lat": round(e_pt[0], 5),
                    "lon": round(e_pt[1], 5),
                    "time": _hhmm(leg.get("arr")),
                    "kind": "endpoint",
                })

            stop_points = [(s["lat"], s["lon"]) for s in leg_stops]
            points: list[tuple[float, float]] = list(stop_points)
            geom_source = "stops"

            if s_pt is not None and e_pt is not None and geo.km(s_pt, e_pt) >= 0.03:
                if mode in ACCESS_MODES and client.api_key:
                    exact = await client.route_geometry(s_pt, e_pt, mode)
                    if exact:
                        points = exact
                        geom_source = "mapy"
                elif mode == "bus" and client.api_key and chord_km <= 250.0 and len(stop_points) <= 16:
                    exact = await client.route_geometry(
                        s_pt, e_pt, "car_fast", waypoints=stop_points[1:-1]
                    )
                    if exact:
                        points = exact
                        geom_source = "mapy"

            return {
                "index": i,
                "mode": mode,
                "line": str(leg.get("line") or ""),
                "carrier": str(leg.get("carrier") or ""),
                "from": orig_name,
                "to": dest_name,
                "dep": leg.get("dep"),
                "arr": leg.get("arr"),
                "distanceM": leg.get("distanceM"),
                "mapLink": leg.get("mapLink") or (
                    mapy.route_url(s_pt[0], s_pt[1], e_pt[0], e_pt[1], mode)
                    if (mode in ACCESS_MODES and s_pt and e_pt)
                    else None
                ),
                "points": [[round(la, 5), round(lo, 5)] for la, lo in points],
                "stops": leg_stops,
                "geometrySource": geom_source,
            }

        built_legs = list(await asyncio.gather(*(build_leg_geom(i, leg) for i, leg in enumerate(legs))))

        # 5. Sestavíme přehledné body (start, nástup, přestupy, výstup, cíl).
        markers: list[dict[str, Any]] = []
        valid_legs = [bl for bl in built_legs if bl["points"]]
        if valid_legs:
            first_leg = valid_legs[0]
            first_pt = first_leg["points"][0]
            markers.append({
                "kind": "start",
                "lat": first_pt[0],
                "lon": first_pt[1],
                "name": first_leg["from"],
                "time": _hhmm(first_leg.get("dep")),
                "detail": f"Start · {_hhmm(first_leg.get('dep'))}".strip(" ·"),
            })

            for idx in range(len(built_legs) - 1):
                cur = built_legs[idx]
                nxt = built_legs[idx + 1]
                cur_pts = cur["points"]
                nxt_pts = nxt["points"]
                pt = cur_pts[-1] if cur_pts else (nxt_pts[0] if nxt_pts else None)
                if pt is None:
                    continue
                cur_acc = cur["mode"] in ACCESS_MODES
                nxt_acc = nxt["mode"] in ACCESS_MODES
                gap = _minutes_diff(nxt.get("dep"), cur.get("arr"))
                nxt_label = nxt["line"] or nxt["mode"]
                cur_label = cur["line"] or cur["mode"]

                if cur_acc and not nxt_acc:
                    markers.append({
                        "kind": "board",
                        "lat": pt[0],
                        "lon": pt[1],
                        "name": nxt["from"] or cur["to"],
                        "time": _hhmm(nxt.get("dep")),
                        "detail": f"Nástup na {nxt_label} ({_hhmm(nxt.get('dep'))})",
                    })
                elif not cur_acc and nxt_acc:
                    # Pokud za pěším přesunem uvnitř města následuje ještě další spoj, jde o přestup.
                    if idx + 2 < len(built_legs) and built_legs[idx + 2]["mode"] not in ACCESS_MODES:
                        after = built_legs[idx + 2]
                        total_gap = _minutes_diff(after.get("dep"), cur.get("arr"))
                        gap_txt = f"{total_gap} min" if total_gap and total_gap > 0 else ""
                        markers.append({
                            "kind": "transfer",
                            "lat": pt[0],
                            "lon": pt[1],
                            "name": cur["to"],
                            "time": _hhmm(cur.get("arr")),
                            "detail": f"Přestup {gap_txt} → {after['line'] or after['mode']}".strip(),
                        })
                    else:
                        markers.append({
                            "kind": "alight",
                            "lat": pt[0],
                            "lon": pt[1],
                            "name": cur["to"],
                            "time": _hhmm(cur.get("arr")),
                            "detail": f"Výstup z {cur_label} ({_hhmm(cur.get('arr'))})",
                        })
                elif not cur_acc and not nxt_acc:
                    gap_txt = f"{gap} min" if gap is not None and gap >= 0 else ""
                    markers.append({
                        "kind": "transfer",
                        "lat": pt[0],
                        "lon": pt[1],
                        "name": nxt["from"] or cur["to"],
                        "time": _hhmm(cur.get("arr")),
                        "detail": f"Přestup {gap_txt} ({_hhmm(cur.get('arr'))}–{_hhmm(nxt.get('dep'))}) → {nxt_label}".strip(),
                    })

            last_leg = valid_legs[-1]
            last_pt = last_leg["points"][-1]
            markers.append({
                "kind": "end",
                "lat": last_pt[0],
                "lon": last_pt[1],
                "name": last_leg["to"],
                "time": _hhmm(last_leg.get("arr")),
                "detail": f"Cíl · {_hhmm(last_leg.get('arr'))}".strip(" ·"),
            })

        # 6. Bounding box celé trasy
        all_pts = [pt for bl in built_legs for pt in bl["points"]]
        bounds: list[float] | None = None
        if all_pts:
            lats = [p[0] for p in all_pts]
            lons = [p[1] for p in all_pts]
            bounds = [min(lats), min(lons), max(lats), max(lons)]

        return {
            "bounds": bounds,
            "legs": built_legs,
            "markers": markers,
            "tileMode": "mapy" if client.api_key else "osm",
            "exactGeometry": any(bl["geometrySource"] == "mapy" for bl in built_legs),
        }
    finally:
        if owns_client:
            await client.aclose()
