"""Vult ontbrekende coördinaten aan met OpenStreetMap-kandidaten uit dist/osm.json
(gemaakt door fetch_osm.py uit een Geofabrik-extract; de datum van die data
komt in stop_sources.first_seen/last_seen van de osm-koppelingen). Bestaande coördinaten worden nooit overschreven; alles
krijgt coord_source 'osm' en verified 0. Elke toewijzing komt ook in dist/osm_report.csv
(met afstand tot de stad) om na te kijken.

Volgorde:
  1. steden: plaats in OSM met dezelfde naam in hetzelfde departement
     (bij meerdere: hoogste rang city > town > village ...; twijfel = overslaan)
  2. terminals: OSM-busstation bij de stad (binnen 15 km) met passende naam, of het enige
     busstation binnen 3 km als de stad maar één terminal heeft
  3. haltes ('stop'): OSM-plaats met dezelfde naam (eerst in het departement, anders
     alleen als de naam in heel Colombia uniek is), binnen 150 km van de stad

    python scripts/match_osm.py
"""
from __future__ import annotations

import csv
import json
import os
import re
from collections import defaultdict

from stopslib import ROOT, distance_km, norm, read, terminal_key, write

RANK = {"city": 6, "town": 5, "village": 4, "suburb": 3, "hamlet": 3, "locality": 2, "isolated_dwelling": 1}
PLACE_KINDS = set(RANK)


def dept_key(name: str) -> str:
    n = norm(name)
    if n.startswith("bogota"):
        return "cundinamarca"          # redbus zet Bogotá onder Cundinamarca
    if "san andres" in n:
        return "san andres"
    return n


def clean_stop_name(name: str) -> str:
    """'ARMENIA, QUI' -> 'ARMENIA'; 'Puerres (parque Principal)' -> 'Puerres'."""
    name = re.sub(r",\s*[A-Za-z. ]{2,6}$", "", name)
    return re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()


def main() -> None:
    with open(os.path.join(ROOT, "dist", "osm.json"), encoding="utf-8") as f:
        osm = json.load(f)
    meta_path = os.path.join(ROOT, "dist", "osm_meta.json")
    osm_date = ""
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            osm_date = (json.load(f).get("osm_date") or "")[:10]
    stops, sources = read("stops"), read("stop_sources")
    by_id = {s["stop_id"]: s for s in stops}
    used_osm = {r["source_stop_id"] for r in sources if r["source"] == "osm"}
    src_keys = {(r["source"], r["source_stop_id"]) for r in sources}

    places_by_name = defaultdict(list)      # norm naam -> [plaats]
    stations = []
    for o in osm:
        o["dk"] = dept_key(o["department"])
        if o["kind"] in PLACE_KINDS:
            for n in {norm(x) for x in o["names"]}:
                places_by_name[n].append(o)
        else:
            stations.append(o)

    report, stats = [], defaultdict(int)

    def assign(stop, o, how, parent=None):
        stop["lat"], stop["lon"], stop["coord_source"] = f"{o['lat']:.7f}", f"{o['lon']:.7f}", "osm"
        if (("osm", o["id"]) not in src_keys) and o["id"] not in used_osm:
            sources.append({"source": "osm", "source_stop_id": o["id"], "source_name": o["name"],
                            "stop_id": stop["stop_id"], "method": "fuzzy", "confidence": "",
                            "first_seen": osm_date, "last_seen": osm_date})
            src_keys.add(("osm", o["id"]))
            used_osm.add(o["id"])
        dist = (round(distance_km(o["lat"], o["lon"], parent["lat"], parent["lon"]), 1)
                if parent and parent.get("lat") else "")
        report.append({"stop_id": stop["stop_id"], "name": stop["name"], "kind": stop["kind"],
                       "city": parent["name"] if parent else "", "department": stop["department"],
                       "osm_id": o["id"], "osm_name": o["name"], "osm_kind": o["kind"],
                       "osm_department": o["department"], "how": how, "km_to_city": dist,
                       "lat": o["lat"], "lon": o["lon"]})
        stats[f"{stop['kind']}_{how}"] += 1

    def best_place(cands):
        """Hoogste rang; bij gelijke rang alleen als ze dicht bij elkaar liggen."""
        if not cands:
            return None
        top = max(RANK[c["kind"]] for c in cands)
        tops = [c for c in cands if RANK[c["kind"]] == top]
        if all(distance_km(tops[0]["lat"], tops[0]["lon"], c["lat"], c["lon"]) < 5 for c in tops):
            return tops[0]
        return None

    # 1. steden
    for s in stops:
        if s["kind"] != "city" or s["lat"]:
            continue
        cands = [o for o in places_by_name.get(norm(s["name"]), []) if o["dk"] == dept_key(s["department"])]
        o = best_place(cands)
        if o:
            assign(s, o, "place")
        elif cands:
            stats["city_ambiguous"] += 1
        else:
            stats["city_not_found"] += 1

    # 2. terminals
    terms_per_city = defaultdict(list)
    for s in stops:
        if s["kind"] == "terminal":
            terms_per_city[s["parent_id"]].append(s)
    for s in stops:
        if s["kind"] != "terminal" or s["lat"]:
            continue
        city = by_id.get(s["parent_id"])
        if not city or not city["lat"]:
            stats["terminal_no_city_coord"] += 1
            continue
        near = [(distance_km(city["lat"], city["lon"], o["lat"], o["lon"]), o) for o in stations]
        near = sorted([x for x in near if x[0] <= 15], key=lambda x: x[0])
        key = terminal_key(s["name"], city["name"])
        named = [o for d, o in near if any(terminal_key(n, city["name"]) == key or key <= set(norm(n).split())
                                            for n in o["names"])]
        if named:
            assign(s, named[0], "bus_station_name", city)
        elif len(terms_per_city[s["parent_id"]]) == 1 and len([1 for d, o in near if d <= 3]) == 1:
            assign(s, near[0][1], "bus_station_only", city)
        else:
            stats["terminal_not_found"] += 1

    # 3. haltes
    for s in stops:
        if s["kind"] != "stop" or s["lat"]:
            continue
        city = by_id.get(s["parent_id"])
        cands = places_by_name.get(norm(clean_stop_name(s["name"])), [])
        o = best_place([c for c in cands if c["dk"] == dept_key(s["department"])])
        how = "place_in_dept"
        if not o:
            o = best_place(cands) if len({c["id"] for c in cands}) == 1 else None
            how = "place_unique"
        if o and city and city["lat"] and distance_km(o["lat"], o["lon"], city["lat"], city["lon"]) > 150:
            o = None
            stats["stop_too_far"] += 1
        if o:
            assign(s, o, how, city)
        else:
            stats["stop_not_found"] += 1

    write("stops", stops)
    write("stop_sources", sources)
    with open(os.path.join(ROOT, "dist", "osm_report.csv"), "w", newline="", encoding="utf-8") as f:
        cols = ["stop_id", "name", "kind", "city", "department", "osm_id", "osm_name", "osm_kind",
                "osm_department", "how", "km_to_city", "lat", "lon"]
        w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        w.writerows(report)
    print(json.dumps(dict(sorted(stats.items())), ensure_ascii=False))


if __name__ == "__main__":
    main()
