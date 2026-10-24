"""Haalt plaatsen en busstations uit een OpenStreetMap-extract (Geofabrik) en bepaalt per
punt het departement. Schrijft dist/osm.json (lijst met id, kind, name, names, lat, lon,
department) en dist/osm_meta.json (datum van de OSM-data).

Verwacht een voorgefilterd bestand (zie de workflow 'OSM-kandidaten'):
    osmium tags-filter colombia-latest.osm.pbf n/place r/admin_level=4 \\
        nwr/amenity=bus_station nwr/public_transport=station -o osm-filtered.osm.pbf
    python scripts/fetch_osm.py osm-filtered.osm.pbf
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone

import osmium
from shapely import wkb
from shapely.geometry import Point
from shapely.strtree import STRtree

from stopslib import ROOT

PLACES = {"city", "town", "village", "hamlet", "suburb", "locality", "isolated_dwelling"}
NAME_KEYS = ("name", "official_name", "alt_name", "old_name", "short_name", "name:es", "loc_name")


def names_of(tags) -> list[str]:
    out = []
    for k in NAME_KEYS:
        for v in (tags.get(k) or "").split(";"):
            v = v.strip()
            if v and v not in out:
                out.append(v)
    return out


def kind_of(tags) -> str | None:
    if tags.get("place") in PLACES and tags.get("name"):
        return tags["place"]
    if tags.get("amenity") == "bus_station":
        return "bus_station"
    if tags.get("public_transport") == "station" and tags.get("bus") == "yes":
        return "bus_station"
    return None


class Collector(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.wkb = osmium.geom.WKBFactory()
        self.points = []           # (id, kind, tags-dict, lat, lon)
        self.depts = []            # (naam, shapely-geometrie)

    def node(self, n):
        k = kind_of(n.tags)
        if k and n.location.valid():
            self.points.append((f"node/{n.id}", k, dict(n.tags), n.location.lat, n.location.lon))

    def area(self, a):
        tags = a.tags
        try:
            if tags.get("boundary") == "administrative" and tags.get("admin_level") == "4" and not a.from_way():
                self.depts.append((tags.get("name", ""), wkb.loads(self.wkb.create_multipolygon(a), hex=True)))
                return
            k = kind_of(tags)
            if k == "bus_station":
                c = wkb.loads(self.wkb.create_multipolygon(a), hex=True).representative_point()
                oid = f"way/{a.orig_id()}" if a.from_way() else f"relation/{a.orig_id()}"
                self.points.append((oid, k, dict(tags), c.y, c.x))
        except Exception:          # noqa: BLE001 - kapotte geometrie overslaan
            pass


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pbf")
    args = p.parse_args()

    header = osmium.io.Reader(args.pbf, osmium.osm.osm_entity_bits.NOTHING).header()
    osm_date = header.get("osmosis_replication_timestamp") or \
        datetime.fromtimestamp(os.path.getmtime(args.pbf), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    h = Collector()
    h.apply_file(args.pbf, locations=True)
    if not h.depts:
        raise SystemExit("Geen departementsgrenzen (admin_level=4) gevonden in het bestand")
    tree = STRtree([g for _, g in h.depts])

    out, seen = [], set()
    for oid, kind, tags, lat, lon in h.points:
        if oid in seen:
            continue
        seen.add(oid)
        pt = Point(lon, lat)
        dept = next((h.depts[i][0] for i in tree.query(pt) if h.depts[i][1].covers(pt)), "")
        out.append({"id": oid, "kind": kind, "name": tags.get("name", ""), "names": names_of(tags),
                    "lat": round(lat, 7), "lon": round(lon, 7), "department": dept,
                    "population": tags.get("population", "")})
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    with open(os.path.join(ROOT, "dist", "osm.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    kinds = {}
    for o in out:
        kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
    meta = {"osm_date": osm_date, "objects": len(out), "departments": len(h.depts),
            "without_department": sum(1 for o in out if not o["department"]), "by_kind": kinds}
    with open(os.path.join(ROOT, "dist", "osm_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    main()
