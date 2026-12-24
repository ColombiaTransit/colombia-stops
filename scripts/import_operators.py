"""Vervoerders bijwerken uit de agency.txt van GTFS-feeds (gtfs-redbus, gtfs-pinbus).

Koppelt per bron de agency_id aan een operator_id (de naam-sleutel, dezelfde als compare_sources.key
in gtfs-pinbus). Nieuwe maatschappijen krijgen een rij in operators.csv; bestaande rijen worden
alleen aangevuld (lege velden), nooit overschreven, zodat handmatige gegevens (officiële site,
NIT, telefoon) blijven staan. Een koppeling die al bestaat houdt haar operator_id, ook als de
naam bij de bron verandert.

    python scripts/import_operators.py --feed redbus=redbus.zip --feed pinbus=pinbus.zip
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import unicodedata
import zipfile
from datetime import date

from stopslib import read, write


def opkey(name: str | None) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(s\.?a\.?s?|ltda|expreso|flota|transportes?|empresa|cooperativa|de|la|el|del|sa|bus)\b", " ", s)
    return re.sub(r"[^a-z]", "", s)


def key(name: str | None) -> str:
    """Zelfde als compare_sources.key (gtfs-pinbus): zonder 'S.C.A.' aan het eind."""
    return re.sub(r"sca$", "", opkey(name)) or opkey(name)


def agencies(path: str) -> list[dict]:
    with zipfile.ZipFile(path) as z, z.open("agency.txt") as f:
        return list(csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--feed", action="append", required=True, help="bron=pad/naar/gtfs.zip (mag vaker)")
    a = p.parse_args()

    ops = {r["operator_id"]: r for r in read("operators")}
    links = {(r["source"], r["source_operator_id"]): r for r in read("operator_sources")}
    today = date.today().isoformat()
    new_ops = new_links = filled = 0

    for spec in a.feed:
        source, path = spec.split("=", 1)
        for ag in agencies(path):
            sid, name = ag["agency_id"], ag["agency_name"].strip()
            link = links.get((source, sid))
            oid = link["operator_id"] if link else key(name)
            if not oid:
                continue
            if oid not in ops:
                ops[oid] = {"operator_id": oid, "name": name}
                new_ops += 1
            op = ops[oid]
            phone = (ag.get("agency_phone") or "").strip()
            if phone and not op.get("phone"):
                op["phone"], op["phone_source"] = phone, source
                filled += 1
            if link:
                link["source_name"], link["last_seen"] = name, today
            else:
                links[(source, sid)] = {"source": source, "source_operator_id": sid, "source_name": name,
                                        "operator_id": oid, "first_seen": today, "last_seen": today}
                new_links += 1

    write("operators", list(ops.values()))
    write("operator_sources", list(links.values()))
    print(f"{len(ops)} vervoerders ({new_ops} nieuw), {len(links)} koppelingen ({new_links} nieuw), "
          f"{filled} telefoonnummers aangevuld")


if __name__ == "__main__":
    main()
