"""Controleert de CSV-bestanden. Exit 1 bij fouten (gebruikt in de workflow).

    python scripts/validate.py
"""
from __future__ import annotations

import sys
from collections import Counter

from stopslib import BBOX, BOOKING_PLATFORMS, COORD_SOURCES, DEPARTMENTS, KINDS, METHODS, read


def main() -> int:
    stops, sources, aliases = read("stops"), read("stop_sources"), read("aliases")
    errors, warnings = [], []
    ids = Counter(s["stop_id"] for s in stops)
    errors += [f"stops: dubbele stop_id {i}" for i, n in ids.items() if n > 1]
    by_id = {s["stop_id"]: s for s in stops}

    for s in stops:
        sid = s["stop_id"]
        if not sid or not s["name"]:
            errors.append(f"stops: lege stop_id of naam ({sid!r})")
        if s["kind"] not in KINDS:
            errors.append(f"{sid}: onbekend kind {s['kind']!r}")
        if s["parent_id"]:
            parent = by_id.get(s["parent_id"])
            if not parent:
                errors.append(f"{sid}: parent {s['parent_id']} bestaat niet")
            elif parent["kind"] != "city":
                errors.append(f"{sid}: parent {s['parent_id']} is geen city")
            if s["kind"] == "city":
                errors.append(f"{sid}: een city heeft geen parent")
        if bool(s["lat"]) != bool(s["lon"]):
            errors.append(f"{sid}: lat en lon moeten allebei gevuld of allebei leeg zijn")
        if s["lat"]:
            try:
                lat, lon = float(s["lat"]), float(s["lon"])
            except ValueError:
                errors.append(f"{sid}: lat/lon geen getal")
            else:
                if not (BBOX[0] <= lon <= BBOX[2] and BBOX[1] <= lat <= BBOX[3]):
                    errors.append(f"{sid}: coördinaat {lat},{lon} ligt buiten Colombia")
            if not s["coord_source"]:
                errors.append(f"{sid}: coord_source ontbreekt bij coördinaat")
        if s["coord_source"] not in COORD_SOURCES:
            errors.append(f"{sid}: onbekende coord_source {s['coord_source']!r}")
        if s["department"] and s["department"] not in DEPARTMENTS.values():
            errors.append(f"{sid}: onbekend departement {s['department']!r} (zie DEPARTMENTS in stopslib, ISO 3166-2:CO)")
        if s["verified"] not in ("", "0", "1"):
            errors.append(f"{sid}: verified moet 0, 1 of leeg zijn")

    keys = Counter((r["source"], r["source_stop_id"]) for r in sources)
    errors += [f"stop_sources: dubbele koppeling {k}" for k, n in keys.items() if n > 1]
    for r in sources:
        if r["stop_id"] not in by_id:
            errors.append(f"stop_sources: {r['source']}/{r['source_stop_id']} verwijst naar onbekende {r['stop_id']}")
        if r["method"] not in METHODS:
            errors.append(f"stop_sources: {r['source']}/{r['source_stop_id']}: onbekende method {r['method']!r}")
    for a in aliases:
        if a["stop_id"] not in by_id:
            errors.append(f"aliases: onbekende stop_id {a['stop_id']}")

    # Samengevoegde stops mogen niet meer bestaan (data/merged_stops.csv: oude -> nieuwe stop_id).
    import csv, os
    from stopslib import DATA
    mp = os.path.join(DATA, "merged_stops.csv")
    if os.path.exists(mp):
        with open(mp, newline="", encoding="utf-8") as f:
            for m in csv.DictReader(f):
                if m["old_stop_id"] in by_id:
                    errors.append(f"merged_stops: {m['old_stop_id']} is samengevoegd maar bestaat nog")
                if m["new_stop_id"] not in by_id:
                    errors.append(f"merged_stops: {m['old_stop_id']} -> {m['new_stop_id']}, maar die bestaat niet")

    # Vervoerders
    ops, op_src = read("operators"), read("operator_sources")
    op_ids = Counter(o["operator_id"] for o in ops)
    errors += [f"operators: dubbele operator_id {i}" for i, n in op_ids.items() if n > 1]
    for o in ops:
        if not o["operator_id"] or not o["name"]:
            errors.append(f"operators: lege operator_id of naam ({o['operator_id']!r})")
        if o["booking_platform"] not in BOOKING_PLATFORMS:
            errors.append(f"operators: {o['operator_id']}: onbekend booking_platform {o['booking_platform']!r}")
        if o["phone"] and not o["phone"].replace(" ", "").isdigit():
            errors.append(f"operators: {o['operator_id']}: telefoon alleen cijfers ({o['phone']!r})")
        for c in ("url", "booking_url"):
            if o[c] and not o[c].startswith("https://"):
                errors.append(f"operators: {o['operator_id']}: {c} moet met https:// beginnen")
    op_keys = Counter((r["source"], r["source_operator_id"]) for r in op_src)
    errors += [f"operator_sources: dubbele koppeling {k}" for k, n in op_keys.items() if n > 1]
    for r in op_src:
        if r["operator_id"] not in op_ids:
            errors.append(f"operator_sources: {r['source']}/{r['source_operator_id']} verwijst naar onbekende {r['operator_id']}")

    mapped = {r["stop_id"] for r in sources}
    orphans = [s["stop_id"] for s in stops if s["stop_id"] not in mapped and s["kind"] != "city"]
    if orphans:
        warnings.append(f"{len(orphans)} stops zonder koppeling aan een bron")

    n_coord = sum(1 for s in stops if s["lat"])
    print(f"{len(stops)} stops ({n_coord} met coördinaat), {len(sources)} koppelingen, {len(aliases)} aliassen, "
          f"{len(ops)} vervoerders ({len(op_src)} koppelingen)")
    for w in warnings:
        print("waarschuwing:", w)
    for e in errors[:200]:
        print("FOUT:", e)
    if errors:
        print(f"{len(errors)} fouten")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
