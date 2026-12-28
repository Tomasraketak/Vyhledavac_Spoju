"""Příkazová řádka.

    python -m vyhledavac Praha Vídeň --date 01.10.2026 --time 08:00 --isic
    python -m vyhledavac --list-providers
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import sys
from typing import Any, Sequence

from .engine import SearchEngine
from .memory import SHARED
from .models import DEFAULT_TZ, DiscountCard, Mode, Passenger, SearchQuery, SearchResult
from .registry import FILTERS, HACKS, PROVIDERS, load_plugins

DEFAULT_PROVIDERS = ["RegioJet", "FlixBus", "ÖBB", "Bileto", "Arriva", "PKP", "MÁV", "DB", "NS", "Trenitalia",
                     "OUIGO", "SNCF", "Vy", "DSB", "SJ", "BDŽ", "CP", "Srbijavoz", "SBB", "Renfe", "Eurostar", "EuropeanSleeper", "CFR", "SŽ", "HŽPP", "LeoExpress", "IDS", "Plánovač", "MHD", "TCDD",
                     "ČD", "WESTbahn", "LuxExpress", "IrishRail", "Citylink", "ScottishCitylink"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vyhledavac",
        description="Metavyhledávač vlaků a autobusů v Evropě.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Příklady:\n"
            "  python -m vyhledavac Praha Brno\n"
            "  python -m vyhledavac Praha Vídeň --date 01.10.2026 --isic --sort price\n"
            "  python -m vyhledavac Praha Vídeň --hacks split_ticket --max-price 800\n"
            "  python -m vyhledavac Praha Vídeň --date 01.10.2026 --flex\n"
            "  python -m vyhledavac \"Domanín 87\" \"Telč, náměstí\" --na-zastavku bike --ze-zastavky walk\n"
            "  python -m vyhledavac --slevy DE\n"
        ),
    )
    parser.add_argument("origin", nargs="?", help="odkud")
    parser.add_argument("destination", nargs="?", help="kam")
    parser.add_argument("--date", help="datum odjezdu DD.MM.RRRR (výchozí dnes)")
    parser.add_argument("--time", help="čas odjezdu HH:MM (výchozí teď)")
    parser.add_argument("--age", type=int, default=26, help="věk cestujícího")
    parser.add_argument("--isic", action="store_true", help="mám ISIC")
    parser.add_argument("--in-karta", choices=("25", "50", "100"),
                        help="mám In Kartu ČD se slevou 25 nebo 50 %%, nebo síťovou IN 100")
    parser.add_argument("--dticket", action="store_true",
                        help="mám Deutschlandticket (regionální vlaky, bus a MHD v Německu)")
    parser.add_argument("--card", action="append", default=[],
                        help="další slevová karta (lze opakovat)")
    parser.add_argument("--providers", nargs="+", default=DEFAULT_PROVIDERS,
                        help=f"dopravci (výchozí: {' '.join(DEFAULT_PROVIDERS)})")
    parser.add_argument("--hacks", nargs="*", default=["split_ticket", "ids_ticket", "idos_complete", "obb_partial", "hub_transfer",
                                                        "cd_europe_border", "cd_europe_beyond",
                                                        "regional_pass", "night_train"],
                        help="travel hacky; prázdné = vypnuto")
    parser.add_argument("--sort", choices=["departure", "price", "duration"],
                        default="departure", help="řazení výsledků")
    parser.add_argument("--window", type=float, default=12.0,
                        help="kolik hodin za zadaný čas ještě hledat")
    parser.add_argument("--max-price", type=float, help="cenový strop v Kč")
    parser.add_argument("--max-transfers", type=int, help="nejvýše N přestupů")
    parser.add_argument("--max-duration", type=float, help="nejdelší doba jízdy v hodinách")
    parser.add_argument("--limit", type=int, default=25, help="počet výsledků")
    parser.add_argument("--pareto", action="store_true",
                        help="skrýt spoje, které jsou zároveň dražší i pomalejší")
    parser.add_argument("--only-priced", action="store_true",
                        help="zobrazit jen spoje se známou cenou")
    parser.add_argument("--no-backfill", action="store_true",
                        help="nedoplňovat ceny od dopravců, kteří tentýž vlak prodávají")
    parser.add_argument("--json", action="store_true", help="výstup ve formátu JSON")
    parser.add_argument("--list-providers", action="store_true",
                        help="vypsat dostupné dopravce, filtry a hacky")
    parser.add_argument("--slevy", "--eu-discounts", dest="eu_discounts",
                        nargs="?", const="", default=None, metavar="ZEMĚ/TEXT",
                        help="vyhledat v katalogu evropských jízdenek a slev (např. --slevy DE nebo --slevy Halbtax)")
    parser.add_argument("-v", "--verbose", action="count", default=0,
                        help="podrobnější log (-vv pro ladění)")
    parser.add_argument("--trains", action="store_true",
                        help="jen vlaky (čistě vlakové spojení, bez autobusů)")
    parser.add_argument("--regional", action="store_true",
                        help="v Německu a Rakousku jen regionální vlaky (RE, RB, S, REX, R …), "
                             "ve kterých platí Deutschlandticket a Einfach-Raus-Ticket")
    parser.add_argument("--zpet", choices=["day", "24h"], default=None,
                        help="cena i za cestu zpět: day = tentýž den, 24h = do 24 hodin "
                             "(dvě jednosměrné jízdenky, nebo celodenní jízdenka IDS)")
    parser.add_argument("--flex", nargs="?", type=int, const=7, default=None, metavar="DNY",
                        help="cenový kalendář: porovnat nejnižší ceny v okolí data "
                             "(výchozí 7 dní, tj. ±3 dny; max. 14)")
    parser.add_argument("--bez-cen", "--no-prices", dest="connections_only", action="store_true",
                        help="hledat pouze spojení (jízdní řád) bez zjišťování cen a bez travel hacků – rychlejší")
    parser.add_argument("--na-zastavku", "--origin-access", dest="origin_access",
                        choices=["none", "walk", "bike"], default="none",
                        help="doprava z výchozí adresy na zastávku (none = zadána zastávka, walk = pěšky, bike = na kole)")
    parser.add_argument("--ze-zastavky", "--destination-access", dest="destination_access",
                        choices=["none", "walk", "bike"], default="none",
                        help="doprava ze zastávky na cílovou adresu (none = zadána zastávka, walk = pěšky, bike = na kole)")
    parser.add_argument("--max-pristup", "--max-access-minutes", dest="max_access_minutes",
                        type=int, default=None, metavar="MIN",
                        help="max. doba chůze/jízdy na kole na zastávku i ze zastávky v minutách")
    parser.add_argument("--mapy-key", dest="mapy_api_key", default=None,
                        help="Mapy.cz REST API klíč (jinak MAPY_CZ_API_KEY nebo uložený klíč)")
    parser.add_argument("--trace", action="store_true",
                        help="vypisovat úvahy: kde se zkouší lomy jízdenek, u kterých dopravců, co vyšlo")
    return parser


def parse_when(date_text: str | None, time_text: str | None) -> dt.datetime:
    now = dt.datetime.now(DEFAULT_TZ)
    if date_text:
        for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m."):
            try:
                parsed = dt.datetime.strptime(date_text, fmt)
                if fmt == "%d.%m.":
                    parsed = parsed.replace(year=now.year)
                day = parsed.date()
                break
            except ValueError:
                continue
        else:
            raise SystemExit(f"nerozumím datu {date_text!r} (čekám DD.MM.RRRR)")
    else:
        day = now.date()

    if time_text:
        try:
            clock = dt.datetime.strptime(time_text, "%H:%M").time()
        except ValueError:
            raise SystemExit(f"nerozumím času {time_text!r} (čekám HH:MM)") from None
    else:
        clock = now.time().replace(second=0, microsecond=0)

    return dt.datetime.combine(day, clock).replace(tzinfo=DEFAULT_TZ)


def build_filters(args: argparse.Namespace) -> list[Any]:
    connections_only = bool(getattr(args, "connections_only", False))
    spec: list[Any] = [("departure_window", {"hours": args.window})]
    if args.max_price is not None and not connections_only:
        spec.append(("max_price", {"limit": args.max_price}))
    if args.max_transfers is not None:
        spec.append(("max_transfers", {"limit": args.max_transfers}))
    if args.max_duration is not None:
        spec.append(("max_duration", {"hours": args.max_duration}))
    if getattr(args, "trains", False):
        spec.append(("only_modes", {"modes": ["train"]}))
    spec.append("drop_sold_out")
    spec.append("deduplicate")
    if not args.no_backfill and not connections_only:
        # Musí být až za deduplikací – ta spáruje stejné spoje od více
        # dopravců a backfill pak doplní, co po ní zbylo bez ceny.
        spec.append("price_backfill")
    spec.append("same_trip")
    spec.append("regional_only")             # řídí se SearchQuery.regional_only
    if args.only_priced and not connections_only:
        spec.append("require_price")
    if args.pareto and not connections_only:
        spec.append("pareto")
    spec.append(("limit", {"count": args.limit}))
    return spec


def build_passenger(args: argparse.Namespace) -> Passenger:
    cards: list[DiscountCard] = []
    if args.isic:
        cards.append(DiscountCard.ISIC)
    if getattr(args, "in_karta", None):
        cards.append(DiscountCard(f"cz_in_{args.in_karta}"))
    if getattr(args, "dticket", False):
        cards.append(DiscountCard.DE_DEUTSCHLANDTICKET)
    for raw in args.card:
        try:
            cards.append(DiscountCard(raw.lower()))
        except ValueError:
            valid = ", ".join(c.value for c in DiscountCard)
            raise SystemExit(f"neznámá karta {raw!r}. Platné: {valid}") from None
    return Passenger(age=args.age, cards=tuple(cards))


def print_listing() -> None:
    load_plugins()
    print("Dopravci:")
    for name, cls in PROVIDERS.items():
        flags = []
        if getattr(cls, "needs_browser", False):
            flags.append("vyžaduje prohlížeč")
        if not getattr(cls, "provides_prices", True):
            flags.append("bez cen")
        suffix = f"  [{', '.join(flags)}]" if flags else ""
        print(f"  {name:<12} {getattr(cls, 'label', '')}{suffix}")
    print("\nFiltry:")
    for name, cls in FILTERS.items():
        print(f"  {name:<20} {getattr(cls, 'label', '')}")
    print("\nTravel hacky:")
    for name, cls in HACKS.items():
        print(f"  {name:<20} {getattr(cls, 'label', '')}")


def print_eu_discounts(args: argparse.Namespace) -> None:
    """Vypíše evropské jízdenky a slevy z katalogu (pro ``--slevy``)."""
    import json
    from . import eu_tickets

    raw = (getattr(args, "eu_discounts", "") or "").strip()
    summary = eu_tickets.catalog_summary()
    country_codes = {c["code"] for c in summary["countries"]}
    country = raw.upper() if len(raw) == 2 and raw.upper() in country_codes else None
    query_text = None if country else (raw or None)
    when = parse_when(args.date, args.time) if (args.date or args.time) else None
    items = eu_tickets.search_catalog(
        country=country,
        query_text=query_text,
        origin=args.origin or None,
        destination=args.destination or None,
        age=args.age if args.age != 26 else None,
        when=when,
        limit=max(1, min(200, args.limit)),
    )
    if args.json:
        print(json.dumps({"summary": summary, "items": items}, ensure_ascii=False, indent=2))
        return

    header = f"EVROPSKÉ JÍZDENKY A SLEVY ({len(items)} z {summary['total']})"
    if country:
        header += f" – {country}"
    elif query_text:
        header += f" – „{query_text}“"
    print(header)
    if not raw and not args.origin:
        top = ", ".join(f"{c['code']} ({c['count']})" for c in summary["countries"][:12])
        print(f"Země: {top} … (použijte např. --slevy DE, --slevy CZ nebo --slevy Halbtax)")
    print("─" * min(78, max(len(header), 40)))
    if not items:
        print("Žádná sleva ani jízdenka neodpovídá filtru.")
        return
    for it in items:
        price = it["priceLabel"]
        if it.get("priceCzk") is not None and it.get("currency") != "CZK" and it.get("price") not in (None, 0):
            price += f" (≈ {int(round(it['priceCzk']))} Kč)"
        print(f"  [{it['country']}] {it['name']} — {price}  ({it['typeLabel']})")
        if it.get("note"):
            print(f"       {it['note']}")
        if it.get("url"):
            print(f"       {it['url']}")


def _print_offers(result: SearchResult, limit: int = 5) -> None:
    if not result.offers or result.query.connections_only:
        return
    print("\nEVROPSKÉ SLEVY A JÍZDENKY PRO TUTO TRASU")
    for it in result.offers[:limit]:
        price = it["priceLabel"]
        if it.get("priceCzk") is not None and it.get("currency") != "CZK" and it.get("price") not in (None, 0):
            price += f" (≈ {int(round(it['priceCzk']))} Kč)"
        extra: list[str] = []
        if it.get("paysBackNow"):
            extra.append("vyplatí se už na této cestě")
        elif it.get("estimatedSavingCzk") and it["estimatedSavingCzk"] > 0:
            extra.append(f"možná úspora ≈ {int(round(it['estimatedSavingCzk']))} Kč")
        tag = f"  [{', '.join(extra)}]" if extra else ""
        print(f"  • [{it['country']}] {it['name']} — {price} ({it['typeLabel']}){tag}")
        if it.get("note"):
            print(f"      {it['note']}")
        if it.get("url"):
            print(f"      {it['url']}")
    if len(result.offers) > limit:
        print(f"  … a dalších {len(result.offers) - limit} možností (zkuste --slevy).")


def render(result: SearchResult, as_json: bool) -> None:
    connections_only = result.query.connections_only
    if as_json:
        import json

        payload = [
            {
                "provider": j.provider,
                "departure": j.departure.isoformat(),
                "arrival": j.arrival.isoformat(),
                "duration_minutes": int(j.duration.total_seconds() // 60),
                "transfers": j.transfers,
                "price_czk": float(j.price) if j.price is not None else None,
                "price_label": None if connections_only else j.price_label,
                "legs": [
                    {
                        "from": leg.origin, "to": leg.destination, "line": leg.line,
                        "mode": leg.mode.value,
                        "departure": leg.departure.isoformat(),
                        "arrival": leg.arrival.isoformat(),
                        **({"distance_m": leg.distance_m} if leg.distance_m is not None else {}),
                        **({"map_link": leg.map_link} if leg.map_link else {}),
                    }
                    for leg in j.legs
                ],
                "notes": j.notes,
                "deep_link": j.deep_link,
            }
            for j in result.journeys
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if not result.journeys:
        print("Nenašel jsem žádné spojení.")
    elif connections_only:
        header = f"{'ODJEZD':<7} {'PŘÍJEZD':<8} {'DOBA':<7} {'PŘ.':<4}  DOPRAVCE / SPOJ"
        print(header)
        print("─" * len(header))
        for journey in result.journeys:
            hours, minutes = divmod(int(journey.duration.total_seconds() // 60), 60)
            lines = " ➔ ".join(leg.line for leg in journey.legs if leg.line)
            print(
                f"{journey.departure:%H:%M}   {journey.arrival:%H:%M}    "
                f"{hours}h{minutes:02d}m  {journey.transfers:<4}  {journey.provider}"
            )
            if lines:
                print(f"{'':>29}  {lines}")
            for note in journey.notes:
                print(f"{'':>29}  {note}")
    else:
        header = f"{'ODJEZD':<7} {'PŘÍJEZD':<8} {'DOBA':<7} {'PŘ.':<4} {'CENA':>10}  DOPRAVCE / SPOJ"
        print(header)
        print("─" * len(header))
        for journey in result.journeys:
            hours, minutes = divmod(int(journey.duration.total_seconds() // 60), 60)
            lines = " ➔ ".join(leg.line for leg in journey.legs if leg.line)
            mark = "💡 " if journey.is_hack else ""
            print(
                f"{journey.departure:%H:%M}   {journey.arrival:%H:%M}    "
                f"{hours}h{minutes:02d}m  {journey.transfers:<4} "
                f"{journey.price_label:>10}  {mark}{journey.provider}"
            )
            if lines:
                print(f"{'':>34}  {lines}")
            for note in journey.notes:
                print(f"{'':>34}  {note}")

    if connections_only:
        if result.journeys and result.fastest is not None:
            f = result.fastest
            hours, minutes = divmod(int(f.duration.total_seconds() // 60), 60)
            print(f"\nNalezeno {len(result.journeys)} spojů (režim bez cen). "
                  f"Nejrychlejší: {f.departure:%H:%M}–{f.arrival:%H:%M} ({hours}h{minutes:02d}m, {f.provider})")
    else:
        _print_price_summary(result)
        _print_offers(result)

    noted = [r for r in result.provider_results if r.notes and not r.error]
    if noted:
        print("\nUpozornění:")
        for entry in noted:
            for note in entry.notes:
                print(f"  • {entry.provider}: {note}")

    failed = result.failed_providers
    if failed:
        print("\nNepodařilo se získat data od:")
        for entry in failed:
            tag = " (blokováno ochranou)" if entry.blocked else ""
            print(f"  • {entry.provider}: {entry.error}{tag}")


def _print_price_summary(result: SearchResult) -> None:
    """Cenový přehled – kvůli tomu se celé hledání dělá."""
    if not result.journeys:
        return

    def line(tag: str, journey) -> str:
        hours, minutes = divmod(int(journey.duration.total_seconds() // 60), 60)
        return (f"  {tag:<12} {journey.departure:%H:%M}–{journey.arrival:%H:%M}  "
                f"{hours}h{minutes:02d}m  {journey.price_label:>10}  {journey.provider}")

    print("\nCENOVÝ PŘEHLED")
    cheapest, fastest, value = result.cheapest, result.fastest, result.best_value
    if cheapest is not None:
        print(line("nejlevnější", cheapest))
    if fastest is not None and fastest is not cheapest:
        print(line("nejrychlejší", fastest))
    if value is not None and value not in (cheapest, fastest):
        print(line("nejlepší poměr", value))

    saving = result.savings_vs_fastest()
    if saving is not None:
        print(f"  → nejlevnějším spojem ušetříte {saving:.0f} Kč oproti nejrychlejšímu")

    by_provider = result.provider_prices()
    if len(by_provider) > 1:
        parts = ", ".join(f"{name} od {price:.0f} Kč" for name, price in by_provider.items())
        print(f"  Nejnižší cena podle dopravce: {parts}")

    coverage = result.price_coverage
    if coverage < 1.0:
        missing = len(result.unpriced)
        print(f"  ⚠️ U {missing} z {len(result.journeys)} spojů cenu neznáme "
              f"(pokrytí {coverage:.0%}) – podle ceny je neporovnáváte.")


_WEEKDAYS_SHORT = ("po", "út", "st", "čt", "pá", "so", "ne")


def render_calendar(days: Sequence[Any], query: SearchQuery, as_json: bool) -> None:
    """Vykreslí srovnání nejnižších cen napříč okolními dny."""
    if as_json:
        import json

        payload = {
            "origin": query.origin,
            "destination": query.destination,
            "date": query.date.isoformat(),
            "days": [d.to_dict() for d in days],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print(f"CENOVÝ KALENDÁŘ: {query.origin} → {query.destination} ({len(days)} dní)")
    priced = [d for d in days if d.min_price is not None]
    min_price = min((d.min_price for d in priced), default=None)
    max_price = max((d.min_price for d in priced), default=None)
    selected = next((d for d in days if d.date == query.date), None)
    selected_price = selected.min_price if selected is not None else None

    bar_width = 16
    header = f"  {'DEN':<14} {'NEJNIŽŠÍ':>10}  {'GRAF':<{bar_width}}  SPOJ"
    print(header)
    print("─" * len(header))

    for d in days:
        wd = _WEEKDAYS_SHORT[d.date.weekday()]
        is_selected = d.date == query.date
        is_best = min_price is not None and d.min_price == min_price
        mark = "▸" if is_selected else ("★" if is_best else " ")
        date_str = f"{wd} {d.date:%d.%m.%Y}"
        if d.min_price is not None:
            price_str = f"{d.min_price:.0f} Kč"
            if max_price and max_price > 0:
                filled = max(2, round(float(d.min_price / max_price) * bar_width))
            else:
                filled = bar_width
            bar = "█" * filled + "░" * (bar_width - filled)
            detail_parts = []
            if d.departure is not None:
                detail_parts.append(f"{d.departure:%H:%M}")
            if d.duration_minutes is not None:
                h, m = divmod(d.duration_minutes, 60)
                detail_parts.append(f"{h}h{m:02d}m")
            if d.provider:
                detail_parts.append(d.provider)
            tags = []
            if is_best:
                tags.append("nejlevnější")
            if selected_price is not None and d.min_price < selected_price:
                tags.append(f"−{selected_price - d.min_price:.0f} Kč")
            suffix = f"  [{', '.join(tags)}]" if tags else ""
            detail = " · ".join(detail_parts) + suffix
        else:
            price_str = "—"
            bar = "·" * bar_width
            detail = d.error or "žádné ceny"
        print(f"{mark} {date_str:<14} {price_str:>10}  {bar}  {detail}")

    if priced and min_price is not None:
        best_day = min(priced, key=lambda d: (d.min_price, d.date))
        wd = _WEEKDAYS_SHORT[best_day.date.weekday()]
        msg = f"\nNejnižší cena: {wd} {best_day.date:%d.%m.%Y} od {best_day.min_price:.0f} Kč ({best_day.provider})"
        if selected_price is not None and best_day.min_price < selected_price:
            msg += f" — ušetříte {selected_price - best_day.min_price:.0f} Kč oproti zvolenému dni."
        print(msg)
    else:
        print("\nV žádném ze zvolených dnů se nepodařilo najít spoj se známou cenou.")


async def run(args: argparse.Namespace) -> int:
    connections_only = bool(getattr(args, "connections_only", False))
    max_access = getattr(args, "max_access_minutes", None)
    query = SearchQuery(
        origin=args.origin,
        destination=args.destination,
        departure=parse_when(args.date, args.time),
        passengers=(build_passenger(args),),
        window=dt.timedelta(hours=args.window),
        max_results=args.limit,
        modes=frozenset({Mode.TRAIN}) if args.trains else None,
        round_trip=None if connections_only else args.zpet,
        regional_only=args.regional,
        connections_only=connections_only,
        origin_access=getattr(args, "origin_access", "none") or "none",
        destination_access=getattr(args, "destination_access", "none") or "none",
        max_origin_minutes=max_access,
        max_destination_minutes=max_access,
        mapy_api_key=getattr(args, "mapy_api_key", None),
    )

    if getattr(args, "flex", None) is not None:
        from .calendar_scan import scan_calendar

        days = await scan_calendar(query, args.providers, days=args.flex)
        render_calendar(days, query, args.json)
        return 0 if any(d.min_price is not None for d in days) else 1

    hacks = [] if connections_only else [h for h in (args.hacks or []) if h]
    engine = SearchEngine.build(
        args.providers,
        filter_spec=build_filters(args),
        hack_names=hacks,
        memory=SHARED,
    )
    if not engine.providers:
        print("Nebyl vybrán žádný platný dopravce.", file=sys.stderr)
        return 2

    try:
        result = await engine.search(query, sort_by=args.sort,
                                     enable_hacks=bool(hacks))
    finally:
        await engine.aclose()

    render(result, args.json)
    return 0 if result.journeys else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    level = logging.WARNING
    if args.verbose == 1:
        level = logging.INFO
    elif args.verbose >= 2:
        level = logging.DEBUG
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.trace:
        from .trace import enable_terminal

        enable_terminal()

    if args.list_providers:
        print_listing()
        return 0

    if args.eu_discounts is not None:
        print_eu_discounts(args)
        return 0

    if not args.origin or not args.destination:
        parser.print_help()
        return 2

    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nPřerušeno.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
