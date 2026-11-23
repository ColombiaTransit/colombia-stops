"""Twee (of meer) stops samenvoegen zonder koppelingen te breken.

    python scripts/merge_stops.py KEEP DROP [DROP ...] --note "reden"

Voor elke DROP:
  - alle koppelingen in stop_sources (redbus, legacy, osm, pinbus, …) gaan naar KEEP;
  - aliassen gaan naar KEEP, en de naam van DROP wordt een alias van KEEP;
  - haltes met DROP als parent krijgen KEEP als parent (bij het samenvoegen van steden);
  - ontbrekende velden van KEEP (coördinaat, departement, url) worden met die van DROP aangevuld;
  - DROP wordt verwijderd en vastgelegd in data/merged_stops.csv (oude stop_id -> nieuwe), zodat
    wie nog een oude stop_id heeft (GTFS-export, config van gtfs-redbus) die kan omzetten.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import date

from stopslib import DATA, read, write

MERGED = os.path.join(DATA, "merged_stops.csv")
MERGED_COLS = ["old_stop_id", "new_stop_id", "old_name", "date", "note"]


def read_merged() -> list[dict]:
    if not os.path.exists(MERGED):
        return []
    with open(MERGED, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def merge(keep: str, drops: list[str], note: str = "") -> None:
    stops, sources, aliases = read("stops"), read("stop_sources"), read("aliases")
    by_id = {s["stop_id"]: s for s in stops}
    if keep not in by_id:
        sys.exit(f"onbekende stop {keep}")
    k = by_id[keep]
    merged = read_merged()
    for d in drops:
        if d not in by_id or d == keep:
            sys.exit(f"onbekende of gelijke stop {d}")
        s = by_id[d]
        if s["kind"] == "city" and k["kind"] != "city" and any(x["parent_id"] == d for x in stops):
            sys.exit(f"{d} is een city met haltes, {keep} niet: eerst de haltes omhangen")
        for r in sources:
            if r["stop_id"] == d:
                r["stop_id"] = keep
        for a in aliases:
            if a["stop_id"] == d:
                a["stop_id"] = keep
        if s["name"] and s["name"] != k["name"]:
            aliases.append({"stop_id": keep, "alias": s["name"]})
        for c in stops:
            if c["parent_id"] == d:
                c["parent_id"] = keep
        if not k["lat"] and s["lat"]:
            k.update(lat=s["lat"], lon=s["lon"], coord_source=s["coord_source"])
        for f in ("department", "municipality", "url"):
            if not k[f] and s[f]:
                k[f] = s[f]
        stops = [x for x in stops if x["stop_id"] != d]
        # eerdere samenvoegingen naar d doorverwijzen naar keep
        for m in merged:
            if m["new_stop_id"] == d:
                m["new_stop_id"] = keep
        merged.append({"old_stop_id": d, "new_stop_id": keep, "old_name": s["name"],
                       "date": date.today().isoformat(), "note": note})
        print(f"{d} ({s['name']}) -> {keep} ({k['name']})")
    seen, uniq = set(), []
    for a in aliases:
        key = (a["stop_id"], a["alias"])
        if key not in seen:
            seen.add(key)
            uniq.append(a)
    write("stops", stops)
    write("stop_sources", sources)
    write("aliases", uniq)
    with open(MERGED, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MERGED_COLS, lineterminator="\n")
        w.writeheader()
        for m in sorted(merged, key=lambda m: m["old_stop_id"]):
            w.writerow({c: m.get(c, "") for c in MERGED_COLS})


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("keep")
    p.add_argument("drop", nargs="+")
    p.add_argument("--note", default="")
    a = p.parse_args()
    merge(a.keep, a.drop, a.note)


if __name__ == "__main__":
    main()
