"""Gedeelde functies: CSV lezen/schrijven in een vaste volgorde, namen normaliseren."""
from __future__ import annotations

import csv
import os
import re
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

FILES = {
    "stops": ("stops.csv", ["stop_id", "name", "kind", "parent_id", "department", "municipality",
                            "lat", "lon", "coord_source", "verified", "notes"], ["stop_id"]),
    "stop_sources": ("stop_sources.csv", ["source", "source_stop_id", "source_name", "stop_id",
                                          "method", "confidence", "first_seen", "last_seen"],
                     ["source", "source_stop_id"]),
    "aliases": ("aliases.csv", ["stop_id", "alias"], ["stop_id", "alias"]),
}

KINDS = {"city", "terminal", "stop", "office"}   # city = plaats (groepering), geen echte halte
METHODS = {"exact", "fuzzy", "manual", "import", "new"}
COORD_SOURCES = {"", "manual", "osm", "redbus", "legacy"}
# ruime grenzen van Colombia (incl. San Andrés)
BBOX = (-82.0, -4.3, -66.8, 13.6)   # lon_min, lat_min, lon_max, lat_max


def path(name: str) -> str:
    return os.path.join(DATA, FILES[name][0])


def read(name: str) -> list[dict]:
    p = path(name)
    if not os.path.exists(p):
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(name: str, rows: list[dict]) -> None:
    """Schrijft gesorteerd op de sleutel, zodat diffs in git klein blijven."""
    _, cols, key = FILES[name]
    rows = sorted(rows, key=lambda r: tuple(str(r.get(k, "")) for k in key))
    os.makedirs(DATA, exist_ok=True)
    with open(path(name), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") if r.get(c) is not None else "" for c in cols})


def norm(s: str) -> str:
    """Kleine letters, zonder accenten en leestekens: voor vergelijken van namen."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def next_id(stops: list[dict]) -> callable:
    """Geeft een functie die nieuwe stop_id's uitdeelt: CO000001, CO000002, ..."""
    n = max((int(s["stop_id"][2:]) for s in stops if re.fullmatch(r"CO\d{6}", s["stop_id"])), default=0)

    def nxt() -> str:
        nonlocal n
        n += 1
        return f"CO{n:06d}"
    return nxt
