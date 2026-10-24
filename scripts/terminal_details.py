"""TIJDELIJK / analyse: wat staat er in OpenStreetMap binnen de grote terminals (TDT-*)?

Pas 1 (gefilterd bestand): alle busstations (vlakken en punten) met al hun tags. Per
TDT-terminal uit stop_sources (bron legacy) wordt het OSM-busstation gekozen:
  - een vlak dat de stop bevat of binnen 300 m ligt (dichtstbijzijnde);
  - anders een punt binnen 300 m, met een cirkel van 150 m eromheen;
  - anders een cirkel van 150 m rond onze eigen coördinaat.
Pas 2 (volledig extract): alle getagde punten en lijnen/vlakken binnen (30 m rond) die
vormen, ingedeeld in perrons, ingangen, kaartverkoop/kantoren, voorzieningen, enz.

Schrijft dist/terminal_details.json (alles per terminal) en dist/terminal_details.csv
(één regel per TDT-terminal met tellingen).

    python scripts/terminal_details.py osm-filtered.osm.pbf colombia.osm.pbf
"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from collections import Counter, defaultdict

import osmium
from shapely import wkb
from shapely.geometry import Point
from shapely.prepared import prep
from shapely.strtree import STRtree

from stopslib import ROOT, distance_km, read

BUFFER_DEG = 0.0003     # ~30 m rond de omtrek (ingangen liggen vaak op de rand)


def category(tags: dict) -> str | None:
    g = tags.get
    if g("public_transport") == "platform" or g("highway") == "bus_stop" or g("railway") == "platform":
        return "platform"
    if g("public_transport") == "stop_position":
        return "stop_position"
    if g("entrance") or g("door") or g("barrier") in ("gate", "turnstile", "lift_gate"):
        return "entrance"
    if g("shop") == "ticket" or g("vending") in ("public_transport_tickets", "bus_tickets") \
            or g("office") in ("company", "transport", "travel_agent") or g("shop") == "travel_agency" \
            or "taquilla" in (g("name") or "").lower():
        return "ticket_office"
    if g("amenity") == "bus_station" or g("public_transport") == "station":
        return "station"
    if g("amenity") in ("parking", "taxi", "bicycle_parking", "motorcycle_parking") or g("parking"):
        return "parking_taxi"
    if g("amenity") in ("toilets", "atm", "bank", "pharmacy", "police", "information", "waiting_room",
                        "luggage_locker", "left_luggage") or g("tourism") == "information":
        return "service"
    if g("amenity") in ("restaurant", "fast_food", "cafe", "bar") or g("shop"):
        return "food_shop"
    if g("building") or g("building:part"):
        return "building"
    if g("highway") in ("footway", "service", "corridor", "steps", "pedestrian") or g("indoor"):
        return "path_indoor"
    return "other"


def is_station(t) -> bool:
    return t.get("amenity") == "bus_station" or (t.get("public_transport") == "station" and t.get("bus") == "yes")


class Terminals(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.f = osmium.geom.WKBFactory()
        self.items = []

    def node(self, n):
        if is_station(n.tags) and n.location.valid():
            self.items.append({"id": f"node/{n.id}", "tags": dict(n.tags),
                               "geom": Point(n.location.lon, n.location.lat)})

    def area(self, a):
        t = a.tags
        if not is_station(t):
            return
        try:
            geom = wkb.loads(self.f.create_multipolygon(a), hex=True)
        except Exception:      # noqa: BLE001
            return
        oid = f"way/{a.orig_id()}" if a.from_way() else f"relation/{a.orig_id()}"
        self.items.append({"id": oid, "tags": dict(t), "geom": geom})


class Contents(osmium.SimpleHandler):
    def __init__(self, terminals):
        super().__init__()
        self.terms = terminals
        self.shapes = [t["shape"].buffer(BUFFER_DEG) for t in terminals]
        self.prepared = [prep(s) for s in self.shapes]
        self.tree = STRtree(self.shapes)
        self.found = defaultdict(list)
        self.own = {t["id"] for t in terminals if t["id"]}

    def _add(self, oid, tags, lon, lat):
        if oid in self.own:
            return
        pt = Point(lon, lat)
        for i in self.tree.query(pt):
            if self.prepared[i].contains(pt):
                self.found[i].append({"id": oid, "cat": category(tags), "tags": tags,
                                      "lat": round(lat, 7), "lon": round(lon, 7)})

    def node(self, n):
        if len(n.tags) and n.location.valid():
            self._add(f"node/{n.id}", dict(n.tags), n.location.lon, n.location.lat)

    def way(self, w):
        if not len(w.tags):
            return
        try:
            locs = [(nd.lon, nd.lat) for nd in w.nodes if nd.location.valid()]
        except osmium.InvalidLocationError:
            return
        if locs:
            lon = sum(x for x, _ in locs) / len(locs)
            lat = sum(y for _, y in locs) / len(locs)
            self._add(f"way/{w.id}", dict(w.tags), lon, lat)


def area_m2(geom) -> int:
    lat = geom.centroid.y
    return int(geom.area * (111_320 ** 2) * math.cos(math.radians(lat)))


CIRCLE_DEG = 0.00135    # ~150 m


def main() -> None:
    filtered, full = sys.argv[1], sys.argv[2]
    th = Terminals()
    th.apply_file(filtered, locations=True)
    stations = th.items
    by_id = {s["stop_id"]: s for s in read("stops")}
    tdt = sorted(((r["source_stop_id"], by_id[r["stop_id"]]) for r in read("stop_sources")
                  if r["source"] == "legacy" and r["source_stop_id"].upper().startswith("TDT")
                  and by_id[r["stop_id"]]["lat"]), key=lambda x: x[0])
    terms = []
    for code, stop in tdt:
        lat, lon = float(stop["lat"]), float(stop["lon"])
        pt = Point(lon, lat)

        def dist(st):
            g = st["geom"]
            if g.geom_type != "Point" and g.covers(pt):
                return 0.0
            q = g if g.geom_type == "Point" else g.exterior.interpolate(g.exterior.project(pt)) \
                if g.geom_type == "Polygon" else min((p.exterior.interpolate(p.exterior.project(pt)) for p in g.geoms),
                                                     key=lambda x: x.distance(pt))
            return distance_km(lat, lon, q.y, q.x)
        polys = sorted(((dist(st), st) for st in stations if st["geom"].geom_type != "Point"), key=lambda x: x[0])
        nodes = sorted(((dist(st), st) for st in stations if st["geom"].geom_type == "Point"), key=lambda x: x[0])
        if polys and polys[0][0] <= 0.3:
            d, st = polys[0]
            terms.append({**st, "shape": st["geom"], "how": "polygon", "dist_m": int(d * 1000), "code": code, "stop": stop})
        elif nodes and nodes[0][0] <= 0.3:
            d, st = nodes[0]
            terms.append({**st, "shape": st["geom"].buffer(CIRCLE_DEG), "how": "node+150m", "dist_m": int(d * 1000),
                          "code": code, "stop": stop})
        else:
            terms.append({"id": "", "tags": {}, "geom": pt, "shape": pt.buffer(CIRCLE_DEG), "how": "own+150m",
                          "dist_m": "", "code": code, "stop": stop})
    print(f"{len(terms)} TDT-terminals; {sum(t['how'] == 'polygon' for t in terms)} als vlak in OSM", flush=True)

    ch = Contents(terms)
    ch.apply_file(full, locations=True, idx="flex_mem")

    rows, details = [], []
    for i, t in enumerate(terms):
        items = ch.found.get(i, [])
        cats = Counter(x["cat"] for x in items)
        operators = sorted({x["tags"].get(k) for x in items for k in ("operator", "brand", "name")
                            if x["cat"] in ("ticket_office", "platform") and x["tags"].get(k)})
        tg = t["tags"]
        row = {"tdt": t["code"], "stop_id": t["stop"]["stop_id"], "stop_name": t["stop"]["name"],
               "osm_id": t["id"], "osm_name": tg.get("name", ""), "how": t["how"], "dist_m": t["dist_m"],
               "area_m2": area_m2(t["geom"]) if t["how"] == "polygon" else "",
               "objects": len(items), **{f"n_{k}": cats.get(k, 0) for k in
               ("platform", "stop_position", "entrance", "ticket_office", "service", "food_shop",
                "parking_taxi", "building", "path_indoor", "station", "other")},
               "terminal_tags": ";".join(sorted(k for k in tg if k not in ("name", "amenity", "type"))),
               "website": tg.get("website") or tg.get("contact:website") or "",
               "operator": tg.get("operator", ""), "operators_inside": "; ".join(operators)[:500]}
        rows.append(row)
        details.append({**row, "tags": tg, "objects_inside": items})

    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    with open(os.path.join(ROOT, "dist", "terminal_details.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(ROOT, "dist", "terminal_details.json"), "w", encoding="utf-8") as f:
        json.dump(details, f, ensure_ascii=False)
    tot = Counter()
    for r in rows:
        for k, v in r.items():
            if k.startswith("n_") and v:
                tot[k] += 1
    print(json.dumps({"terminals": len(rows), "by_how": dict(Counter(r["how"] for r in rows)),
                      "terminals_with": dict(tot)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
