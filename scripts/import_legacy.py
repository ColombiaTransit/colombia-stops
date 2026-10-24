"""Importeert de oude stopdatabase (PowerShell-project, Stops.db) eenmalig.

Bronnen in die database:
  gtfs_stops            ~380 handmatig geplaatste stops met coördinaat (TDT-* = grote terminals)
  gtfs_stops_converter  koppeling van PINBUS-, REDBUS- en TELETIQUETE-namen naar gtfs_stops
  RedBusStations        oude redbus-locaties (ID + naam)

Per oude stop wordt de bijbehorende stop gezocht:
  1. via de REDBUS-koppeling (naam -> oud redbus-ID -> huidige redbus-koppeling);
  2. anders via de stad (naam + departement), en daaronder de enige terminal of, bij een
     TDT-terminal, de terminal waarvan de naam past;
  3. anders wordt een nieuwe stop (onder de stad) of een nieuwe stad aangemaakt.
Bij een naam die in meerdere departementen voorkomt (Rionegro, Granada, ...) en geen
departement in de oude data, wint het departement van de dichtstbijzijnde bekende stop.
AIR-* (vliegvelden) worden stops van soort 'airport' en geven de stad geen coördinaat.
De coördinaat gaat naar die stop (coord_source 'legacy') als die er nog geen heeft, en ook
naar de stad als die er nog geen heeft. Bestaande coördinaten worden nooit overschreven.
PINBUS- en TELETIQUETE-namen komen als bron 'pinbus'/'teletiquete' in stop_sources.

    python scripts/import_legacy.py pad/naar/Stops.db
"""
from __future__ import annotations

import argparse
import re
import sqlite3
from collections import defaultdict

from stopslib import distance_km, next_id, norm, read, terminal_key, write

SUPPLIERS = {"PINBUS": "pinbus", "TELETIQUETE": "teletiquete"}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("db")
    args = p.parse_args()

    stops, sources, aliases = read("stops"), read("stop_sources"), read("aliases")
    by_id = {s["stop_id"]: s for s in stops}
    src = {(r["source"], r["source_stop_id"]): r for r in sources}
    alias_set = {(a["stop_id"], a["alias"]) for a in aliases}
    new_id = next_id(stops)
    depts = {norm(s["department"]): s["department"] for s in stops if s["department"]}
    cities = defaultdict(list)
    children = defaultdict(list)
    for s in stops:
        if s["kind"] == "city":
            cities[norm(s["name"])].append(s)
        elif s["parent_id"]:
            children[s["parent_id"]].append(s)
    stats = defaultdict(int)

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    legacy = {}
    for r in con.execute("SELECT * FROM gtfs_stops"):
        old = legacy.get(r["stop_id"])
        if old is None or (not old["stop_lat"] and r["stop_lat"]):   # dubbele ID: die met coördinaat
            legacy[r["stop_id"]] = r
    rb_old = {r["Name"]: str(r["_id"]) for r in con.execute("SELECT _id, Name FROM RedBusStations")}
    conv = con.execute("SELECT Supplier, Plaats, Terminal, gtfs_stop_id FROM gtfs_stops_converter").fetchall()
    con.close()

    via_redbus = defaultdict(set)
    for c in conv:
        if c["Supplier"] == "REDBUS" and c["gtfs_stop_id"] in legacy:
            m = src.get(("redbus", rb_old.get(c["Plaats"], "")))
            if m:
                via_redbus[c["gtfs_stop_id"]].add(m["stop_id"])

    def add_source(source, sid, name, stop_id, method):
        if (source, sid) in src:
            return
        row = {"source": source, "source_stop_id": sid, "source_name": name, "stop_id": stop_id,
               "method": method, "confidence": "", "first_seen": "", "last_seen": ""}
        sources.append(row)
        src[(source, sid)] = row

    def add_alias(stop_id, name):
        if name and norm(name) != norm(by_id[stop_id]["name"]) and (stop_id, name) not in alias_set:
            alias_set.add((stop_id, name))
            aliases.append({"stop_id": stop_id, "alias": name})

    def set_coord(stop, lat, lon):
        if lat and not stop["lat"]:
            stop["lat"], stop["lon"], stop["coord_source"] = lat, lon, "legacy"
            return True
        return False

    def new_stop(**kw):
        s = {"stop_id": new_id(), "kind": "stop", "parent_id": "", "department": "", "municipality": "",
             "lat": "", "lon": "", "coord_source": "", "verified": "0", "url": "", "notes": ""}
        s.update(kw)
        stops.append(s)
        by_id[s["stop_id"]] = s
        if s["kind"] == "city":
            cities[norm(s["name"])].append(s)
        elif s["parent_id"]:
            children[s["parent_id"]].append(s)
        return s

    def nearest_dept(lat, lon):
        """Departement van de dichtstbijzijnde stop met coördinaat en departement."""
        if not lat:
            return ""
        best = min(((distance_km(lat, lon, s["lat"], s["lon"]), s["department"]) for s in stops
                    if s["lat"] and s["department"]), default=(None, ""))
        return best[1] if best[0] is not None and best[0] < 60 else ""

    def parse(r):
        name = re.sub(r",\s*[^,]+,\s*colombia\s*$", "", (r["stop_name"] or "").strip(), flags=re.I)
        desc = (r["stop_desc"] or "").strip()
        lat = (r["stop_lat"] or "").strip().replace(",", ".")    # soms decimale komma
        lon = (r["stop_lon"] or "").strip().replace(",", ".")
        try:
            if not float(lat) or not float(lon):
                raise ValueError
        except ValueError:
            lat = lon = ""
        dept = norm(desc) if norm(desc) in depts else ""
        city_name = re.sub(r"(?i)^terminal de\s+", "", name)
        return name, desc, lat, lon, dept, city_name

    def find_city(city_name, dept, lat, lon, final):
        cands = cities.get(norm(city_name), [])
        if dept:
            same = [c for c in cands if norm(c["department"]) == dept]
            if same:
                return same[0], True
        if len(cands) <= 1:
            return (cands[0] if cands else None), True
        if not final:
            return None, False                                   # meerduidig: in de tweede ronde
        nd = norm(nearest_dept(lat, lon))
        same = [c for c in cands if norm(c["department"]) == nd]
        return (same[0] if same else None), True

    def process(lid, r, final):
        name, desc, lat, lon, dept, city_name = parse(r)
        kind_of_old = "airport" if lid.upper().startswith("AIR") else ("tdt" if lid.upper().startswith("TDT") else "town")
        method, target, city = "exact", None, None

        hits = sorted((by_id[s] for s in via_redbus.get(lid, ())), key=lambda s: s["kind"] == "city")
        if hits:
            target = hits[0]
            city = target if target["kind"] == "city" else by_id.get(target["parent_id"])
            stats["via_redbus"] += 1
            if target["kind"] == "city":
                target = None
        if not city:
            city, decided = find_city(city_name, dept, lat, lon, final)
            if not decided:
                return False
        if not target and city:
            kids = [k for k in children[city["stop_id"]] if k["kind"] not in ("office", "airport")]
            terms = [k for k in kids if k["kind"] == "terminal"]
            if kind_of_old == "airport":
                target = next((k for k in children[city["stop_id"]] if k["kind"] == "airport"), None) or new_stop(
                    name=desc or f"Aeropuerto de {city['name']}", kind="airport", parent_id=city["stop_id"],
                    department=city["department"], municipality=city["name"], notes="uit oude stopdatabase")
                method = "exact" if target["notes"] != "uit oude stopdatabase" else "new"
            else:
                key = terminal_key(desc if kind_of_old == "tdt" else "", city["name"])
                fit = [k for k in terms if terminal_key(k["name"], city["name"]) == key]
                if fit:
                    target = fit[0]
                elif kind_of_old == "town" and len(terms) == 1:
                    target = terms[0]
                elif kind_of_old == "town" and len(kids) == 1:
                    target = kids[0]
                elif kind_of_old == "tdt":
                    target = new_stop(name=desc if norm(desc) != "terminal de transporte" and desc else f"Terminal de {city['name']}",
                                      kind="terminal", parent_id=city["stop_id"], department=city["department"],
                                      municipality=city["name"], notes="uit oude stopdatabase")
                    method = "new"
                    stats["new_terminal"] += 1
                else:
                    target = city                                # alleen de stad krijgt de coördinaat
                    stats["city_only"] += 1
        if not target:
            target = new_stop(name=city_name, kind="city", department=depts.get(dept, "") or nearest_dept(lat, lon),
                              municipality=city_name, notes="alleen in oude stopdatabase")
            method, city = "new", target
            stats["new_city"] += 1
        stats["linked"] += method == "exact"

        if r["stop_url"] and not target["url"]:
            target["url"] = r["stop_url"]
        stats["coord_set"] += set_coord(target, lat, lon)
        if city and city is not target and kind_of_old != "airport":
            stats["city_coord_set"] += set_coord(city, lat, lon)
        add_source("legacy", lid, f"{name} ({desc})" if desc else name, target["stop_id"], method)
        add_alias(target["stop_id"], name if target["kind"] == "city" else (desc if kind_of_old == "tdt" else ""))
        target_of[lid] = target["stop_id"]
        return True

    target_of = {}
    todo = []
    for lid, r in sorted(legacy.items()):
        if ("legacy", lid) in src:
            target_of[lid] = src[("legacy", lid)]["stop_id"]
        elif not process(lid, r, final=False):
            todo.append((lid, r))
    for lid, r in todo:                                          # meerduidige namen, nu met coördinaten erbij
        process(lid, r, final=True)
    stats["ambiguous"] = len(todo)

    for c in conv:
        source = SUPPLIERS.get(c["Supplier"])
        if source and c["gtfs_stop_id"] in target_of:
            add_source(source, c["Plaats"], c["Terminal"] or c["Plaats"], target_of[c["gtfs_stop_id"]], "legacy")
            stats[f"{source}_linked"] += 1
        elif source:
            stats[f"{source}_skipped"] += 1

    write("stops", stops)
    write("stop_sources", sources)
    write("aliases", aliases)
    print(dict(stats))


if __name__ == "__main__":
    main()
