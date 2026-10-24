"""Haalt uit OpenStreetMap (Overpass API) per departement:
  - plaatsen (place=city/town/village/hamlet/suburb/locality)
  - busstations (amenity=bus_station, public_transport=station met bus=yes)
en schrijft ze naar dist/osm.json (lijst met id, kind, name, namen, lat, lon, department).

Draait in de workflow 'OSM-kandidaten' (vanuit een sandbox is Overpass vaak niet bereikbaar).

    python scripts/fetch_osm.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

from stopslib import ROOT

ENDPOINTS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
QUERY = """
[out:json][timeout:900];
area["ISO3166-1"="CO"][admin_level=2]->.co;
rel(area.co)[boundary=administrative][admin_level=4];
map_to_area->.deps;
foreach.deps->.d(
  .d out tags;
  (
    node(area.d)[place~"^(city|town|village|hamlet|suburb|locality|isolated_dwelling)$"][name];
    nwr(area.d)[amenity=bus_station];
    nwr(area.d)[public_transport=station][bus=yes];
  );
  out center tags qt;
);
"""
NAME_KEYS = ("name", "official_name", "alt_name", "old_name", "short_name", "name:es", "loc_name")


def fetch() -> dict:
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    last = None
    for attempt in range(4):
        for url in ENDPOINTS:
            try:
                req = urllib.request.Request(url, data=data, headers={"User-Agent": "colombia-stops (studie)"})
                with urllib.request.urlopen(req, timeout=1000) as r:
                    return json.load(r)
            except Exception as e:   # noqa: BLE001 - volgende server/poging
                last = e
                print(f"{url}: {e}", file=sys.stderr)
        time.sleep(60 * (attempt + 1))
    raise SystemExit(f"Overpass niet bereikbaar: {last}")


def main() -> None:
    raw = fetch()
    out, dept, seen = [], "", set()
    for el in raw.get("elements", []):
        tags = el.get("tags", {})
        if el["type"] == "area":
            dept = tags.get("name", "")
            continue
        oid = f"{el['type']}/{el['id']}"
        if oid in seen:
            continue
        seen.add(oid)
        lat = el.get("lat", el.get("center", {}).get("lat"))
        lon = el.get("lon", el.get("center", {}).get("lon"))
        if lat is None:
            continue
        names = []
        for k in NAME_KEYS:
            for v in (tags.get(k) or "").split(";"):
                if v.strip() and v.strip() not in names:
                    names.append(v.strip())
        out.append({"id": oid, "kind": tags.get("place") or "bus_station", "name": tags.get("name", ""),
                    "names": names, "lat": round(lat, 7), "lon": round(lon, 7), "department": dept,
                    "population": tags.get("population", "")})
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    with open(os.path.join(ROOT, "dist", "osm.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    kinds = {}
    for o in out:
        kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
    print(f"{len(out)} OSM-objecten in {len({o['department'] for o in out})} departementen: {kinds}")


if __name__ == "__main__":
    main()
