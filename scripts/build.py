"""Bouwt uit de CSV-bestanden:
    dist/stops.sqlite   tabellen stops, stop_sources, aliases, operators, operator_sources
                        (+ views v_source_stops, v_source_operators)
    dist/stops.geojson  stops met coördinaat
    dist/map.html       losse kaart (Leaflet + OpenStreetMap), werkt ook als bestand

    python scripts/build.py
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import defaultdict

from stopslib import FILES, ROOT, read

DIST = os.path.join(ROOT, "dist")

SCHEMA = """
CREATE TABLE stops (
    stop_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, parent_id TEXT,
    department TEXT, municipality TEXT, lat REAL, lon REAL, coord_source TEXT,
    verified INTEGER, url TEXT, notes TEXT);
CREATE TABLE stop_sources (
    source TEXT, source_stop_id TEXT, source_name TEXT, stop_id TEXT REFERENCES stops,
    method TEXT, confidence REAL, first_seen TEXT, last_seen TEXT,
    PRIMARY KEY (source, source_stop_id));
CREATE TABLE aliases (stop_id TEXT REFERENCES stops, alias TEXT, PRIMARY KEY (stop_id, alias));
CREATE TABLE operators (
    operator_id TEXT PRIMARY KEY, name TEXT NOT NULL, legal_name TEXT, nit TEXT, url TEXT, phone TEXT,
    phone_source TEXT, ticket_system TEXT, booking_platform TEXT, booking_url TEXT, notes TEXT);
CREATE TABLE operator_sources (
    source TEXT, source_operator_id TEXT, source_name TEXT, operator_id TEXT REFERENCES operators,
    first_seen TEXT, last_seen TEXT, PRIMARY KEY (source, source_operator_id));
-- Opzoeken vanuit een exporter: bron + agency_id -> vervoerder (voor agency.txt)
CREATE VIEW v_source_operators AS
SELECT os.source, os.source_operator_id, o.* FROM operator_sources os JOIN operators o USING (operator_id);
CREATE INDEX stop_sources_stop ON stop_sources (stop_id);
CREATE INDEX stops_parent ON stops (parent_id);
-- Opzoeken vanuit een scraper: bron + bron-ID -> stop met coördinaat (of die van de city)
CREATE VIEW v_source_stops AS
SELECT ss.source, ss.source_stop_id, s.stop_id, s.name, s.kind, s.parent_id,
       p.name AS city, s.department,
       COALESCE(s.lat, p.lat) AS lat, COALESCE(s.lon, p.lon) AS lon,
       CASE WHEN s.lat IS NOT NULL THEN s.coord_source
            WHEN p.lat IS NOT NULL THEN 'city:' || p.coord_source END AS coord_source
FROM stop_sources ss JOIN stops s USING (stop_id) LEFT JOIN stops p ON p.stop_id = s.parent_id;
"""


def num(v):
    return float(v) if v not in ("", None) else None


def main() -> None:
    os.makedirs(DIST, exist_ok=True)
    stops, sources, aliases = read("stops"), read("stop_sources"), read("aliases")
    operators, op_sources = read("operators"), read("operator_sources")

    db = os.path.join(DIST, "stops.sqlite")
    if os.path.exists(db):
        os.remove(db)
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    for name, rows in (("stops", stops), ("stop_sources", sources), ("aliases", aliases),
                       ("operators", operators), ("operator_sources", op_sources)):
        cols = FILES[name][1]
        vals = []
        for r in rows:
            row = {c: (r.get(c) if r.get(c) != "" else None) for c in cols}
            for c in ("lat", "lon", "confidence"):
                if c in row:
                    row[c] = num(row[c])
            if "verified" in row:
                row["verified"] = int(row["verified"] or 0)
            vals.append(tuple(row[c] for c in cols))
        con.executemany(f"INSERT INTO {name} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
    con.commit()
    con.close()

    by_stop = defaultdict(list)
    for r in sources:
        by_stop[r["stop_id"]].append(f"{r['source']}:{r['source_stop_id']}")
    names = {s["stop_id"]: s["name"] for s in stops}
    features = []
    for s in stops:
        if not s["lat"]:
            continue
        features.append({"type": "Feature",
                         "geometry": {"type": "Point", "coordinates": [float(s["lon"]), float(s["lat"])]},
                         "properties": {"id": s["stop_id"], "name": s["name"], "kind": s["kind"],
                                        "city": names.get(s["parent_id"], ""), "department": s["department"],
                                        "coord_source": s["coord_source"], "verified": s["verified"] == "1",
                                        "url": s.get("url", ""),
                                        "sources": by_stop.get(s["stop_id"], [])}})
    gj = {"type": "FeatureCollection", "features": features}
    with open(os.path.join(DIST, "stops.geojson"), "w", encoding="utf-8") as f:
        json.dump(gj, f, ensure_ascii=False)

    stats = {"stops": len(stops), "with_coord": len(features),
             "by_kind": {k: sum(1 for s in stops if s["kind"] == k) for k in ("city", "terminal", "stop", "office", "airport")},
             "sources": sorted({r["source"] for r in sources})}
    with open(os.path.join(ROOT, "site", "map.html"), encoding="utf-8") as f:
        html = f.read()
    html = html.replace("/*GEOJSON*/null", json.dumps(gj, ensure_ascii=False)) \
               .replace("/*STATS*/null", json.dumps(stats, ensure_ascii=False))
    with open(os.path.join(DIST, "map.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
