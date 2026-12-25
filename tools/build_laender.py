"""Sestaví data pro určení německé spolkové země podle souřadnic
(``vyhledavac/data/de_laender.json.gz``).

Spouští se ručně (spolkové země se nemění)::

    python tools/build_laender.py            # stáhne cities500.zip a sestaví
    python tools/build_laender.py --txt F    # použije stažený cities500.txt

Zdroj: GeoNames (download.geonames.org, CC BY 4.0) – ``cities500.zip``, německá
sídla nad 500 obyvatel a jejich ``admin1`` (spolková země). Ukládají se jen
souřadnice zaokrouhlené na 0,01° (asi 1 km); zemi stanice pak určí nejbližší
sídla (``geo.land_of``).
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import zipfile
from pathlib import Path

URL = "https://download.geonames.org/export/dump/cities500.zip"
TARGET = Path(__file__).resolve().parent.parent / "vyhledavac" / "data" / "de_laender.json.gz"

#: Kód ``admin1`` v GeoNames -> zkratka spolkové země (ISO 3166-2:DE).
ADMIN1 = {"01": "BW", "02": "BY", "03": "HB", "04": "HH", "05": "HE", "06": "NI", "07": "NW", "08": "RP",
          "09": "SL", "10": "SH", "11": "BB", "12": "MV", "13": "SN", "14": "ST", "15": "TH", "16": "BE"}


def rows(text: str):
    """(šířka, délka, admin1) německých sídel ze souboru ``cities500.txt``."""
    for line in text.splitlines():
        col = line.split("\t")
        if len(col) > 10 and col[8] == "DE":
            yield float(col[4]), float(col[5]), col[10]


def build(places) -> dict:
    points: dict[str, set] = {land: set() for land in sorted(ADMIN1.values())}
    for lat, lon, admin1 in places:
        land = ADMIN1.get(admin1)
        if land:
            points[land].add((round(lat * 100), round(lon * 100)))
    return {"meta": {"source": "GeoNames cities500 (CC BY 4.0)"},
            "points": {land: [n for point in sorted(found) for n in point] for land, found in points.items()}}


def write(data: dict, target: Path = TARGET) -> None:
    raw = json.dumps(data, separators=(",", ":")).encode()
    target.write_bytes(gzip.compress(raw, 9, mtime=0))
    print(f"{target}: {sum(len(p) for p in data['points'].values()) // 2} sídel, {target.stat().st_size} B")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--txt", type=Path, help="stažený cities500.txt")
    args = parser.parse_args()
    if args.txt:
        text = args.txt.read_text(encoding="utf-8")
    else:
        import httpx

        reply = httpx.get(URL, timeout=120, follow_redirects=True)
        reply.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
            text = archive.read("cities500.txt").decode("utf-8")
    write(build(rows(text)))


if __name__ == "__main__":
    main()
