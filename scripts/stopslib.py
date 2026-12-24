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
                            "lat", "lon", "coord_source", "verified", "url", "notes"], ["stop_id"]),
    "stop_sources": ("stop_sources.csv", ["source", "source_stop_id", "source_name", "stop_id",
                                          "method", "confidence", "first_seen", "last_seen"],
                     ["source", "source_stop_id"]),
    "aliases": ("aliases.csv", ["stop_id", "alias"], ["stop_id", "alias"]),
    # Vervoerders (maatschappijen). operator_id = naam-sleutel (zoals compare_sources.key in
    # gtfs-pinbus), zodat redBus en Pinbus dezelfde maatschappij vinden.
    "operators": ("operators.csv", ["operator_id", "name", "legal_name", "nit", "url", "phone",
                                    "phone_source", "ticket_system", "booking_platform", "booking_url", "notes"],
                  ["operator_id"]),
    "operator_sources": ("operator_sources.csv", ["source", "source_operator_id", "source_name",
                                                  "operator_id", "first_seen", "last_seen"],
                         ["source", "source_operator_id"]),
}
BOOKING_PLATFORMS = {"", "reserhub", "plm", "own", "other"}

KINDS = {"city", "terminal", "stop", "office", "airport"}   # city = plaats (groepering), geen echte halte
METHODS = {"exact", "fuzzy", "manual", "import", "new", "legacy"}
COORD_SOURCES = {"", "manual", "osm", "redbus", "legacy", "photon"}
# Departementen volgens ISO 3166-2:CO (code -> naam zoals in stops.csv). Bogotá is een eigen
# Distrito Capital (CO-DC), geen deel van Cundinamarca. Pinbus gebruikt deze codes ('COR (Todas)').
DEPARTMENTS = {
    "AMA": "Amazonas", "ANT": "Antioquia", "ARA": "Arauca", "ATL": "Atlántico", "BOL": "Bolívar",
    "BOY": "Boyacá", "CAL": "Caldas", "CAQ": "Caquetá", "CAS": "Casanare", "CAU": "Cauca", "CES": "Cesar",
    "CHO": "Chocó", "COR": "Córdoba", "CUN": "Cundinamarca", "DC": "Bogotá D.C.", "GUA": "Guainía",
    "GUV": "Guaviare", "HUI": "Huila", "LAG": "La Guajira", "MAG": "Magdalena", "MET": "Meta",
    "NAR": "Nariño", "NSA": "Norte de Santander", "PUT": "Putumayo", "QUI": "Quindío", "RIS": "Risaralda",
    "SAP": "San Andrés y Providencia", "SAN": "Santander", "SUC": "Sucre", "TOL": "Tolima",
    "VAC": "Valle del Cauca", "VAU": "Vaupés", "VID": "Vichada",
}
# Plaatsen binnen het Distrito Capital (departement 'Bogotá D.C.').
DC_PLACES = {"bogota", "bogota d c", "fontibon", "yomasa", "usme", "suba", "bosa", "kennedy", "engativa", "usaquen"}


def canonical_department(dept: str, place: str = "") -> str:
    """Bogotá en zijn localidades horen bij 'Bogotá D.C.', niet bij Cundinamarca (zoals redBus doet)."""
    if norm(place) in DC_PLACES:
        return DEPARTMENTS["DC"]
    return dept


# ruime grenzen van Colombia (incl. San Andrés)
BBOX = (-82.0, -4.3, -66.8, 13.6)   # lon_min, lat_min, lon_max, lat_max


def path(name: str) -> str:
    return os.path.join(DATA, FILES[name][0])


def read(name: str) -> list[dict]:
    p = path(name)
    if not os.path.exists(p):
        return []
    cols = FILES[name][1]
    with open(p, newline="", encoding="utf-8") as f:
        # ontbrekende (nieuwe) kolommen als leeg aanvullen
        return [{c: (r.get(c) or "") for c in cols} | {k: v for k, v in r.items() if k not in cols}
                for r in csv.DictReader(f)]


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
    ids = [s["stop_id"] for s in stops]
    # Merged (removed) stop_ids are never reused.
    merged = os.path.join(DATA, "merged_stops.csv")
    if os.path.exists(merged):
        with open(merged, newline="", encoding="utf-8") as f:
            ids += [r["old_stop_id"] for r in csv.DictReader(f)]
    n = max((int(i[2:]) for i in ids if re.fullmatch(r"CO\d{6}", i)), default=0)

    def nxt() -> str:
        nonlocal n
        n += 1
        return f"CO{n:06d}"
    return nxt


GENERIC = {"terminal", "terminales", "de", "del", "la", "el", "los", "las", "y", "transporte", "transportes",
           "transport", "central", "pasajeros"}


def terminal_key(name: str, city: str = "") -> frozenset:
    """Kern van een terminalnaam: 'Terminal de Transporte Duitama' en 'Terminal de Duitama'
    geven allebei {'duitama'}. Zonder eigen woorden ('Terminal de Transporte') telt de stad."""
    words = frozenset(norm(name).split()) - GENERIC
    return words or frozenset(norm(city).split()) - GENERIC


def distance_km(lat1, lon1, lat2, lon2) -> float:
    import math
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dl = math.radians(float(lon2) - float(lon1))
    x = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)
    return 6371 * math.acos(max(-1.0, min(1.0, x)))
