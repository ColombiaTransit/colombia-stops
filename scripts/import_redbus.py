"""Neemt locaties uit de redbus-database (repo gtfs-redbus) op in de stopdatabase.

- Bestaande koppelingen (source 'redbus') blijven staan; alleen source_name en last_seen
  worden bijgewerkt. Handmatige wijzigingen in stops.csv worden nooit overschreven.
- Nieuwe redbus-steden (CITY) worden gekoppeld aan een bestaande city met dezelfde naam
  in hetzelfde departement, anders als nieuwe city aangemaakt.
- Opstappunten (AREA, en TERMINAL uit ritten) worden gekoppeld aan een bestaande stop met
  dezelfde naam onder dezelfde city, anders als nieuwe stop aangemaakt (zonder coördinaat).

    python scripts/import_redbus.py pad/naar/redbus.db
    python scripts/import_redbus.py redbus.db --only-used    # alleen locaties die in ritten voorkomen
"""
from __future__ import annotations

import argparse
import re
import sqlite3

import csv
import os

from stopslib import canonical_department, DATA, distance_km, next_id, norm, read, terminal_key, write

SOURCE = "redbus"
OFFICE_WORDS = ("agencia", "oficina", "taquilla", "punto de venta")


def city_name(raw: str) -> str:
    """'Amalfi (ant) (Todos)' -> 'Amalfi'."""
    s = re.sub(r"\s*\(todos\)\s*$", "", raw or "", flags=re.I)
    s = re.sub(r"\s*\([^()]*\)\s*$", "", s)
    return s.strip()


def stop_kind(name: str) -> str:
    n = norm(name)
    if "terminal" in n:
        return "terminal"
    if any(w in n for w in OFFICE_WORDS):
        return "office"
    return "stop"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("db")
    p.add_argument("--only-used", action="store_true", help="alleen opstappunten die in ritten voorkomen")
    args = p.parse_args()

    stops, sources = read("stops"), read("stop_sources")
    by_id = {s["stop_id"]: s for s in stops}
    mapping = {r["source_stop_id"]: r for r in sources if r["source"] == SOURCE}
    new_id = next_id(stops)
    stats = {"cities_new": 0, "cities_linked": 0, "stops_new": 0, "stops_linked": 0, "updated": 0}

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    depts = {r["department_id"]: r["name"] for r in con.execute("SELECT department_id, name FROM departments")}
    rows = con.execute("SELECT station_id, name, location_name, location_type, city_id, department_id, "
                       "first_seen, last_seen FROM stations WHERE cc = 'COL' OR cc IS NULL").fetchall()
    used = None
    if args.only_used:
        used = {r[0] for r in con.execute("SELECT bp_id FROM trips UNION SELECT dp_id FROM trips "
                                          "UNION SELECT from_id FROM trips UNION SELECT to_id FROM trips")}
    con.close()

    def link(rb, stop_id, method, name):
        sources.append({"source": SOURCE, "source_stop_id": rb["station_id"], "source_name": name,
                        "stop_id": stop_id, "method": method, "confidence": "1.0" if method != "new" else "",
                        "first_seen": (rb["first_seen"] or "")[:10], "last_seen": (rb["last_seen"] or "")[:10]})
        mapping[rb["station_id"]] = sources[-1]

    # index op (genormaliseerde naam, departement) voor cities, (naam, parent) voor stops
    city_index = {(norm(s["name"]), s["department"]): s["stop_id"] for s in stops if s["kind"] == "city"}
    stop_index = {(norm(s["name"]), s["parent_id"]): s["stop_id"] for s in stops if s["kind"] != "city"}
    # Redbus heeft vaak meerdere records voor dezelfde terminal ('Terminal de Duitama',
    # 'Terminal de Transporte Duitama'): die worden één stop.
    term_index = {(terminal_key(s["name"], by_id.get(s["parent_id"], {}).get("name", "")), s["parent_id"]): s["stop_id"]
                  for s in stops if s["kind"] == "terminal" and s["parent_id"]}

    cities = [r for r in rows if r["location_type"] == "CITY"]
    others = [r for r in rows if r["location_type"] != "CITY"]
    for rb in cities + others:            # eerst steden, zodat opstappunten een parent hebben
        sid = rb["station_id"]
        is_city = rb["location_type"] == "CITY"
        name = city_name(rb["location_name"] or rb["name"]) if is_city else (rb["location_name"] or rb["name"])
        if sid in mapping:
            m = mapping[sid]
            if m["source_name"] != name or m["last_seen"] < (rb["last_seen"] or "")[:10]:
                m["source_name"], m["last_seen"] = name, max(m["last_seen"], (rb["last_seen"] or "")[:10])
                stats["updated"] += 1
            continue
        if used is not None and not is_city and sid not in used:
            continue
        dept = canonical_department(depts.get(rb["department_id"], ""), name if is_city else "")
        if is_city:
            key = (norm(name), dept)
            if key in city_index:
                link(rb, city_index[key], "exact", name)
                stats["cities_linked"] += 1
                continue
            stop = {"stop_id": new_id(), "name": name, "kind": "city", "parent_id": "", "department": dept,
                    "municipality": name, "lat": "", "lon": "", "coord_source": "", "verified": "0", "url": "", "notes": ""}
            city_index[key] = stop["stop_id"]
            stats["cities_new"] += 1
        else:
            parent_map = mapping.get(rb["city_id"] or "")
            parent = parent_map["stop_id"] if parent_map else ""
            key = (norm(name), parent)
            pstop = by_id.get(parent, {})
            tkey = (terminal_key(name, pstop.get("name", "")), parent) if stop_kind(name) == "terminal" and parent else None
            if key in stop_index or (tkey and tkey in term_index):
                link(rb, stop_index.get(key) or term_index[tkey], "exact", name)
                stats["stops_linked"] += 1
                continue
            stop = {"stop_id": new_id(), "name": name, "kind": stop_kind(name), "parent_id": parent,
                    "department": dept or pstop.get("department", ""), "municipality": pstop.get("name", ""),
                    "lat": "", "lon": "", "coord_source": "", "verified": "0", "url": "", "notes": ""}
            stop_index[key] = stop["stop_id"]
            if tkey:
                term_index[tkey] = stop["stop_id"]
            stats["stops_new"] += 1
        stops.append(stop)
        by_id[stop["stop_id"]] = stop
        link(rb, stop["stop_id"], "new", name)

    apply_corrections(stops, sources, by_id, mapping, rows, new_id, stats)
    apply_geocodes(args.db, by_id, mapping, stats)
    apply_redbus_coords(args.db, by_id, mapping, stats)
    write("stops", stops)
    write("stop_sources", sources)
    print(stats)


def apply_redbus_coords(db: str, by_id, mapping, stats, max_km: float = 15.0) -> None:
    """Coördinaten die redbus zelf meegeeft (trip_detail_points in gtfs-redbus) voor stops
    die nog geen coördinaat hebben. Die zijn vaak leeg, '0.0' of het centrum van een verkeerd
    gekoppelde stad (bv. Oficina Sevilla -> Sevilla in Valle); daarom alleen als de stad hier
    een coördinaat heeft en het punt binnen max_km daarvan ligt (mediaan over alle ritdetails)."""
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT point_id, lat, lon FROM trip_detail_points WHERE lat BETWEEN -4.3 AND 13.6 "
                           "AND lon BETWEEN -82 AND -66.8").fetchall()
    except sqlite3.OperationalError:
        return
    finally:
        con.close()
    pts = {}
    for pid, lat, lon in rows:
        pts.setdefault(pid, []).append((lat, lon))
    for pid, ll in pts.items():
        m = mapping.get(pid)
        st = by_id.get(m["stop_id"]) if m else None
        if not st or st["lat"] or st["kind"] == "city":
            continue
        city = by_id.get(st["parent_id"])
        lat = sorted(x[0] for x in ll)[len(ll) // 2]
        lon = sorted(x[1] for x in ll)[len(ll) // 2]
        if not city or not city["lat"] or distance_km(lat, lon, city["lat"], city["lon"]) > max_km:
            stats["redbus_coord_rejected"] = stats.get("redbus_coord_rejected", 0) + 1
            continue
        st["lat"], st["lon"], st["coord_source"] = f"{lat:.7f}", f"{lon:.7f}", "redbus"
        stats["redbus_coord"] = stats.get("redbus_coord", 0) + 1


def apply_geocodes(db: str, by_id, mapping, stats) -> None:
    """Coördinaten uit point_geocodes (geocode_points.py in gtfs-redbus, via Photon) voor
    stops die nog geen coördinaat hebben. Alleen kwaliteit poi/house/street binnen 15 km van
    de plaats volgens Photon, en - als de stad hier een coördinaat heeft - binnen 20 km daarvan."""
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT point_id, lat, lon, quality, km_to_city FROM point_geocodes "
                           "WHERE quality IN ('poi', 'house', 'street') AND lat IS NOT NULL").fetchall()
    except sqlite3.OperationalError:
        return                                   # nog niet gegeocodeerd
    finally:
        con.close()
    for pid, lat, lon, quality, kmc in rows:
        m = mapping.get(pid)
        st = by_id.get(m["stop_id"]) if m else None
        if not st or st["lat"] or st["kind"] == "city" or (kmc is not None and kmc > 15):
            continue
        city = by_id.get(st["parent_id"])
        if city and city["lat"] and distance_km(lat, lon, city["lat"], city["lon"]) > 20:
            stats["photon_rejected_far"] = stats.get("photon_rejected_far", 0) + 1
            continue
        st["lat"], st["lon"], st["coord_source"] = f"{lat:.7f}", f"{lon:.7f}", "photon"
        st["notes"] = (st["notes"] + "; " if st["notes"] else "") + f"photon: {quality}"
        stats[f"photon_{quality}"] = stats.get(f"photon_{quality}", 0) + 1


def apply_corrections(stops, sources, by_id, mapping, rows, new_id, stats) -> None:
    """Opstappunten die redbus onder een stad met het verkeerde departement hangt
    (data/redbus_stop_corrections.csv, status 'apply') onder de juiste plaats zetten.
    De redbus-stad zelf blijft staan (die bestaat vaak echt, bv. Bolívar in Cauca).
    Automatisch gevonden coördinaten (OSM, Photon, redbus) die bij de verkeerde plaats horen
    worden gewist; handmatige en legacy-coördinaten blijven staan."""
    path = os.path.join(DATA, "redbus_stop_corrections.csv")
    if not os.path.exists(path):
        return
    with open(path, newline="", encoding="utf-8") as f:
        corr = [r for r in csv.DictReader(f) if r["status"] == "apply" and r["city"] and r["department"]]
    drop_osm = set()
    for c in corr:
        m = mapping.get(c["redbus_stop_id"])
        st = by_id.get(m["stop_id"]) if m else None
        if not st or st["kind"] == "city":
            continue
        target = next((s for s in stops if s["kind"] == "city" and norm(s["name"]) == norm(c["city"])
                       and s["department"] == c["department"]), None)
        if target is None:
            target = {"stop_id": new_id(), "name": c["city"], "kind": "city", "parent_id": "",
                      "department": c["department"], "municipality": c["city"], "lat": "", "lon": "",
                      "coord_source": "", "verified": "0", "url": "",
                      "notes": "aangemaakt via redbus-correctie"}
            stops.append(target)
            by_id[target["stop_id"]] = target
            stats["corr_cities_new"] = stats.get("corr_cities_new", 0) + 1
        if st["parent_id"] == target["stop_id"]:
            continue
        st["parent_id"], st["department"], st["municipality"] = target["stop_id"], target["department"], target["name"]
        st["notes"] = (st["notes"] + "; " if st["notes"] else "") + "stad gecorrigeerd (redbus-correctie)"
        if m["method"] != "manual":
            m["method"] = "manual"
        if st["coord_source"] in ("osm", "photon", "redbus") and (not target["lat"] or distance_km(
                st["lat"], st["lon"], target["lat"], target["lon"]) > 30):
            st["lat"] = st["lon"] = st["coord_source"] = ""
            drop_osm.add(st["stop_id"])
        stats["corr_stops_moved"] = stats.get("corr_stops_moved", 0) + 1
    if drop_osm:
        sources[:] = [r for r in sources if not (r["source"] == "osm" and r["stop_id"] in drop_osm)]
        stats["corr_osm_cleared"] = len(drop_osm)

if __name__ == "__main__":
    main()
