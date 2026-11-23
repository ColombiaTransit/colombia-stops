"""Pinbus-steden en -opstappunten koppelen (repo gtfs-pinbus, data/pinbus.db). Herhaalbaar.

Bron 'pinbus' in stop_sources, met Pinbus-ID's:
  - stad:      source_stop_id = Pinbus-stad-ID, bv. '44' (Montería)
  - halte:     source_stop_id = '<stad-ID>:<terminalnaam>', bv. '44:Terminal de Monteria'
    (Pinbus geeft opstappunten alleen als naam in de zoekresultaten, zonder eigen ID).
De oudere 'pinbus'-rijen met een plaatsnaam als ID (uit de oude koppeltabel, method 'legacy')
blijven staan; ze botsen niet met de nieuwe.

Steden (alleen die in ritten of in de routedirectory voorkomen):
  1. via de redBus-koppeling in pinbus.db (tabel city_map: redBus-stad -> Pinbus-stad);
  2. anders op naam + departement (Pinbus-code is ISO 3166-2:CO, 'COR (Todas)');
     Pinbus zet bij veel plaatsen buiten Bogotá ten onrechte 'DC' (Aguazul, Leticia, Jamundí…):
     daar alleen op naam als die uniek is (method 'fuzzy');
  3. anders een nieuwe city zonder coördinaat (method 'new').
Haltes (stad + terminalnaam uit trips), binnen de gekoppelde stad:
  1. naam gelijk aan de naam, een bronnaam of een alias van een halte daar ('exact');
  2. dezelfde eigen woorden (zonder 'terminal/de/transporte' en zonder de plaatsnaam), bv.
     'Simón Bolívar Barranquilla' = 'Terminal Simón Bolívar' ('exact', 0.9);
  3. generieke naam ('Terminal de X'): de halte uit de redBus-koppeling, de enige terminal of de
     enige halte met de plaatsnaam ('fuzzy');
  4. anders een nieuwe halte zonder coördinaat ('new').
Vliegvelden ('Aeropuerto José María Córdova', 'Aeropuerto Cali') zijn bij Pinbus een stad; ze worden
gekoppeld aan de airport-stop en diens plaats. Bij meerdere kandidaten (dubbele stops) wordt de
beste gekozen (met coördinaat, geverifieerd, meeste koppelingen) en komt het op de nakijklijst.
Twijfelgevallen (fuzzy, meerdere kandidaten, nieuw) -> data/pinbus_review.csv om na te kijken.

    python scripts/import_pinbus.py ../gtfs-pinbus/data/pinbus.db
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date

from stopslib import (DATA, DC_PLACES, DEPARTMENTS, GENERIC, next_id, norm, read, write)

SOURCE = "pinbus"


def stop_kind(name: str) -> str:
    n = norm(name)
    if n.startswith("terminal") or " terminal" in n:
        return "terminal"
    if n.startswith(("aeropuerto", "aerop")):
        return "airport"
    return "stop"


VARIANT_RE = re.compile(r"\s*[-–]?\s*(v[ií]a\s+\S+|conexi[oó]n(\s+\S+)?)\s*$", re.IGNORECASE)


def strip_variant(name: str) -> str:
    """'Salento vía Pereira' -> 'Salento', 'Terminal de Cali - vía Armenia' -> 'Terminal de Cali',
    'Maicao conexión Barranquilla' -> 'Maicao': verkoopvarianten van dezelfde terminal."""
    return VARIANT_RE.sub("", name).strip()


def best(cands: list[dict], n_sources) -> dict:
    """Bij meerdere kandidaten: die met een coördinaat, geverifieerd, met de meeste koppelingen."""
    rank = {"terminal": 3, "airport": 3, "stop": 2, "city": 2, "office": 1}
    return max(cands, key=lambda c: (rank.get(c["kind"], 0), bool(c["lat"]), c["verified"] == "1",
                                      n_sources(c["stop_id"]), c["stop_id"]))


def words_without(name: str, *places: str) -> frozenset:
    """Eigen woorden van een haltenaam: zonder algemene woorden en zonder de plaatsnaam."""
    drop = set(GENERIC)
    for p in places:
        drop |= set(norm(p).split())
    return frozenset(norm(name).split()) - drop


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("db", help="pinbus.db uit gtfs-pinbus")
    args = p.parse_args()

    stops, sources, aliases = read("stops"), read("stop_sources"), read("aliases")
    by_id = {s["stop_id"]: s for s in stops}
    new_id = next_id(stops)
    today = date.today().isoformat()
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    has = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    existing = {(r["source"], r["source_stop_id"]): r for r in sources}
    src_by_stop = defaultdict(set)
    for r in sources:
        if r["source"] != SOURCE or r["method"] == "legacy":   # nieuwe Pinbus-rijen niet als bewijs (kringredenering)
            src_by_stop[r["stop_id"]].add(r["source_name"])
    for a in aliases:
        src_by_stop[a["stop_id"]].add(a["alias"])
    # Stops die deze import zelf eerder aanmaakte (alleen een Pinbus-koppeling): geen kandidaat bij het
    # zoeken, anders vindt een Pinbus-naam zichzelf; wel hergebruiken als er niets beters is.
    only_pinbus = defaultdict(set)
    for r in sources:
        only_pinbus[r["stop_id"]].add(r["source"])
    pinbus_made = {s["stop_id"] for s in stops
           if s["notes"].startswith("NAKIJKEN: nieuw uit Pinbus") and only_pinbus[s["stop_id"]] <= {SOURCE}}
    children = defaultdict(list)
    for s in stops:
        if s["parent_id"] and s["stop_id"] not in pinbus_made:
            children[s["parent_id"]].append(s)
    cities_cs = [s for s in stops if s["kind"] == "city" and s["stop_id"] not in pinbus_made]
    city_by_name_dep = defaultdict(list)
    city_by_name = defaultdict(list)
    for s in cities_cs:
        city_by_name_dep[(norm(s["name"]), s["department"])].append(s)
        city_by_name[norm(s["name"])].append(s)
    redbus = {r["source_stop_id"]: r["stop_id"] for r in sources if r["source"] == "redbus"}

    def city_of(stop_id):
        s = by_id[stop_id]
        return s["stop_id"] if s["kind"] == "city" else s["parent_id"]

    review = []
    stats = Counter()

    def reuse(src_id):
        """Bestaande (niet-oude) koppeling naar een bestaande stop: hergebruiken i.p.v. opnieuw aanmaken."""
        r = existing.get((SOURCE, src_id))
        return r["stop_id"] if r and r["method"] != "legacy" and r["stop_id"] in by_id else None

    def link(src_id, name, stop_id, method, conf):
        key = (SOURCE, src_id)
        if key in existing:
            r = existing[key]
            if r["method"] in ("manual",):          # handmatige keuze niet overschrijven
                return r["stop_id"]
            r.update(stop_id=stop_id, source_name=name, method=method, confidence=conf, last_seen=today)
            return stop_id
        r = {"source": SOURCE, "source_stop_id": src_id, "source_name": name, "stop_id": stop_id,
             "method": method, "confidence": conf, "first_seen": today, "last_seen": today}
        sources.append(r)
        existing[key] = r
        return stop_id

    # --- steden ---
    pcities = {r[0]: (r[1], (r[2] or "").upper()) for r in con.execute("SELECT city_id, name, dept_code FROM cities")}
    used = set()
    for q in ("SELECT origin_city_id FROM trips", "SELECT dest_city_id FROM trips",
              "SELECT origin_id FROM landing_routes", "SELECT destination_id FROM landing_routes"):
        if q.split("FROM ")[1].split()[0] in has:
            used |= {r[0] for r in con.execute(q) if r[0]}
    via_redbus = {}
    via_redbus_stop = {}     # redBus-'stad' die in colombia-stops een halte is (bv. El Reposo onder Cachirá)
    if "city_map" in has:
        for rid, pid in con.execute("SELECT redbus_id, pinbus_id FROM city_map WHERE pinbus_id IS NOT NULL"):
            if rid in redbus and pid not in via_redbus:
                via_redbus[pid] = city_of(redbus[rid])
                if by_id[redbus[rid]]["kind"] != "city":
                    via_redbus_stop[pid] = redbus[rid]
    n_src = Counter(r["stop_id"] for r in sources)
    # oude Pinbus-koppelingen op plaatsnaam (method 'legacy'): naam -> stop
    legacy = {norm(r["source_stop_id"]): r["stop_id"] for r in sources
              if r["source"] == SOURCE and r["method"] == "legacy" and r["stop_id"] in by_id}
    airports = [s for s in stops if s["kind"] == "airport"]
    # namen uit de routedirectory voor ID's die niet in de stedenlijst staan (bv. 192, 203)
    if "landing_routes" in has:
        for oid, on, od, did, dn, dd in con.execute(
                "SELECT origin_id, origin_name, origin_dep_iso, destination_id, destination_name, "
                "destination_dep_iso FROM landing_routes"):
            pcities.setdefault(oid, (on, (od or "").upper()))
            pcities.setdefault(did, (dn, (dd or "").upper()))

    city_map = {}
    for pid in sorted(used, key=lambda x: int(x) if x.isdigit() else 0):
        name, code = pcities.get(pid, (None, ""))
        if (SOURCE, pid) in existing and existing[(SOURCE, pid)]["method"] == "manual":
            city_map[pid] = existing[(SOURCE, pid)]["stop_id"]
            continue
        if not name:
            review.append({"source_stop_id": pid, "pinbus_name": "", "result": "onbekend",
                           "stop_id": "", "note": "Pinbus-ID zonder naam (niet in stedenlijst of directory)"})
            continue
        dep = DEPARTMENTS.get(code, "")
        dc_bogus = code == "DC" and norm(name) not in DC_PLACES
        base = norm(name.split(" - ")[0])
        if pid in via_redbus:
            city_map[pid] = link(pid, name, via_redbus[pid], "exact", "1.0")
            stats["stad via redBus"] += 1
            continue
        if norm(name).startswith("aeropuerto"):
            # Pinbus behandelt vliegvelden als stad; hier zijn het airport-stops onder hun plaats.
            want = words_without(name, "aeropuerto internacional medellin")
            hits = [a for a in airports if want and want <= frozenset(
                w for x in {a["name"]} | src_by_stop[a["stop_id"]] for w in norm(x).split())]
            if len(hits) == 1 and hits[0]["parent_id"]:
                city_map[pid] = link(pid, name, hits[0]["parent_id"], "exact", "0.9")
                via_redbus_stop[pid] = hits[0]["stop_id"]
                stats["stad = vliegveld"] += 1
                continue
        dep_words = norm(dep)
        stripped = norm(name)[:-len(dep_words)].strip() if dep_words and norm(name).endswith(dep_words) else ""
        cands = [] if dc_bogus else (city_by_name_dep.get((norm(name), dep)) or city_by_name_dep.get((base, dep))
                                     or (city_by_name_dep.get((stripped, dep)) if stripped else None) or [])
        if len(cands) == 1:
            city_map[pid] = link(pid, name, cands[0]["stop_id"], "exact", "1.0")
            stats["stad naam+departement"] += 1
            continue
        if len(cands) > 1:
            b = best(cands, lambda x: n_src[x])
            city_map[pid] = link(pid, name, b["stop_id"], "fuzzy", "0.8")
            stats["stad meerdere kandidaten"] += 1
            review.append({"source_stop_id": pid, "pinbus_name": f"{name} ({code})", "result": "fuzzy",
                           "stop_id": b["stop_id"], "note": "meerdere steden in colombia-stops (dubbel?): "
                           + ", ".join(f"{c['stop_id']} {c['name']}" for c in cands) + f"; gekozen {b['stop_id']}"})
            continue
        lg = legacy.get(norm(name)) or legacy.get(base)
        if lg:
            t = by_id[lg]
            tcity = t if t["kind"] == "city" else by_id.get(t["parent_id"])
            if tcity and (tcity["department"] == dep or dc_bogus or not dep):
                city_map[pid] = link(pid, name, tcity["stop_id"], "fuzzy", "0.8")
                review.append({"source_stop_id": pid, "pinbus_name": f"{name} ({code})", "result": "fuzzy",
                               "stop_id": tcity["stop_id"], "note": f"via oude Pinbus-koppeling op naam: {t['name']}"})
                if t["kind"] != "city":
                    via_redbus_stop[pid] = t["stop_id"]
                stats["stad via oude Pinbus-naam"] += 1
                continue
        anyd = city_by_name.get(norm(name)) or city_by_name.get(base) or []
        if dc_bogus and len(anyd) == 1:
            city_map[pid] = link(pid, name, anyd[0]["stop_id"], "fuzzy", "0.8")
            stats["stad naam (DC onbetrouwbaar)"] += 1
            review.append({"source_stop_id": pid, "pinbus_name": f"{name} ({code})", "result": "fuzzy",
                           "stop_id": anyd[0]["stop_id"], "note": f"Pinbus zegt DC; gekoppeld aan "
                           f"{anyd[0]['name']} ({anyd[0]['department']}) op unieke naam"})
            continue
        prev = reuse(pid)
        if prev:
            city_map[pid] = link(pid, name, prev, existing[(SOURCE, pid)]["method"] if prev not in pinbus_made
                                 else "new", existing[(SOURCE, pid)]["confidence"])
            stats["stad eerder gekoppeld"] += 1
            if prev in pinbus_made:
                review.append({"source_stop_id": pid, "pinbus_name": f"{name} ({code})", "result": "nieuw",
                               "stop_id": prev, "note": "eerder nieuw aangemaakt, nog geen bestaande stad gevonden"})
            continue
        s = {"stop_id": new_id(), "name": name.strip().title() if name.isupper() else name.strip(), "kind": "city",
             "parent_id": "", "department": "" if dc_bogus else dep, "municipality": name.strip().title(),
             "lat": "", "lon": "", "coord_source": "", "verified": "0", "url": "",
             "notes": "NAKIJKEN: nieuw uit Pinbus" + (" (Pinbus zegt DC)" if dc_bogus else "")}
        stops.append(s)
        by_id[s["stop_id"]] = s
        city_map[pid] = link(pid, name, s["stop_id"], "new", "")
        stats["stad nieuw"] += 1
        review.append({"source_stop_id": pid, "pinbus_name": f"{name} ({code})", "result": "nieuw",
                       "stop_id": s["stop_id"],
                       "note": "meerdere kandidaten: " + ", ".join(f"{c['stop_id']} {c['name']} ({c['department']})"
                                                                   for c in (cands or anyd)) if (cands or anyd) else
                       "geen stad met deze naam"})

    # --- haltes (stad + terminalnaam uit de zoekresultaten) ---
    terms = Counter()
    if "trips" in has:
        for c, t, n in con.execute("SELECT origin_city_id, origin_terminal, COUNT(*) FROM trips GROUP BY 1, 2"):
            terms[(c, t)] += n
        for c, t, n in con.execute("SELECT dest_city_id, dest_terminal, COUNT(*) FROM trips GROUP BY 1, 2"):
            terms[(c, t)] += n
    for (pid, tname), n in sorted(terms.items()):
        if not tname or pid not in city_map:
            continue
        src_id = f"{pid}:{tname}"
        if (SOURCE, src_id) in existing and existing[(SOURCE, src_id)]["method"] == "manual":
            continue
        city = by_id[city_map[pid]]
        pname = pcities.get(pid, ("", ""))[0] or ""
        kids = [k for k in children[city["stop_id"]] if k["kind"] != "city"]
        names_of = {k["stop_id"]: {k["name"]} | src_by_stop[k["stop_id"]] for k in kids}
        nt = norm(tname)
        exact = [k for k in kids if any(norm(x) == nt for x in names_of[k["stop_id"]])]
        if len(exact) == 1:
            link(src_id, tname, exact[0]["stop_id"], "exact", "1.0")
            stats["halte naam"] += 1
            continue
        if len(exact) > 1:
            b = best(exact, lambda x: n_src[x])
            link(src_id, tname, b["stop_id"], "fuzzy", "0.8")
            stats["halte meerdere kandidaten"] += 1
            review.append({"source_stop_id": src_id, "pinbus_name": tname, "result": "fuzzy", "stop_id": b["stop_id"],
                           "note": "meerdere haltes met deze naam (dubbel?): "
                           + ", ".join(f"{k['stop_id']} {k['name']}" for k in exact) + f"; gekozen {b['stop_id']}"})
            continue
        if pid in via_redbus_stop and by_id[via_redbus_stop[pid]]["kind"] == "airport":
            link(src_id, tname, via_redbus_stop[pid], "exact", "0.9")
            stats["halte vliegveld"] += 1
            continue
        own = words_without(tname, city["name"], pname)
        if not exact and own:
            core = [k for k in kids if any(words_without(x, city["name"], pname) == own for x in names_of[k["stop_id"]])]
            if len(core) == 1:
                link(src_id, tname, core[0]["stop_id"], "exact", "0.9")
                stats["halte eigen woorden"] += 1
                continue
            if len(core) > 1:
                b = best(core, lambda x: n_src[x])
                link(src_id, tname, b["stop_id"], "fuzzy", "0.8")
                stats["halte meerdere kandidaten"] += 1
                review.append({"source_stop_id": src_id, "pinbus_name": tname, "result": "fuzzy", "stop_id": b["stop_id"],
                               "note": "meerdere haltes (dubbel?): " + ", ".join(f"{k['stop_id']} {k['name']}" for k in core)
                               + f"; gekozen {b['stop_id']} ({n} deeltrajecten)"})
                continue
        if not exact and not own:
            # generieke naam ('Terminal de X'): de halte waar redBus naar wijst, de enige terminal,
            # of de enige halte met de naam van de plaats
            terminals = [k for k in kids if k["kind"] in ("terminal", "airport")]
            same_name = [k for k in kids if any(not words_without(x, city["name"], pname) for x in names_of[k["stop_id"]])]
            pick, why = None, ""
            if pid in via_redbus_stop:
                pick, why = by_id[via_redbus_stop[pid]], "halte uit de redBus-koppeling"
            elif len(terminals) == 1:
                pick, why = terminals[0], "enige terminal"
            elif len(same_name) == 1:
                pick, why = same_name[0], "enige halte met de plaatsnaam"
            elif len(terminals) > 1:
                pick, why = best(terminals, lambda x: n_src[x]), "meerdere terminals, beste gekozen"
            if pick:
                link(src_id, tname, pick["stop_id"], "fuzzy", "0.8")
                stats["halte generiek"] += 1
                review.append({"source_stop_id": src_id, "pinbus_name": tname, "result": "fuzzy", "stop_id": pick["stop_id"],
                               "note": f"{why} in {city['name']}: {pick['name']} ({n} deeltrajecten)"})
                continue
        core = []
        multi = exact or core
        base_name = strip_variant(tname)
        if base_name and base_name != tname:
            # verkoopvariant ('Salento vía Pereira'): zelfde halte als de naam zonder de variant,
            # of de hoofdterminal van de plaats
            nb = norm(base_name)
            cand = [k for k in kids if any(norm(x) == nb for x in names_of[k["stop_id"]])]
            if not cand and not words_without(base_name, city["name"], pname):
                cand = ([by_id[via_redbus_stop[pid]]] if pid in via_redbus_stop else
                        [k for k in kids if k["kind"] == "terminal"] or
                        [k for k in kids if any(not words_without(x, city["name"], pname) for x in names_of[k["stop_id"]])])
            if cand:
                b = best(cand, lambda x: n_src[x])
                link(src_id, tname, b["stop_id"], "exact", "0.9")
                stats["halte verkoopvariant"] += 1
                continue
        prev = reuse(src_id)
        if prev and (prev in pinbus_made or by_id[prev]["parent_id"] == city["stop_id"]):
            link(src_id, tname, prev, "new" if prev in pinbus_made else existing[(SOURCE, src_id)]["method"],
                 existing[(SOURCE, src_id)]["confidence"])
            if prev in pinbus_made:
                by_id[prev]["parent_id"] = city["stop_id"]
                stats["halte nieuw (eerder)"] += 1
                review.append({"source_stop_id": src_id, "pinbus_name": tname, "result": "nieuw", "stop_id": prev,
                               "note": f"eerder nieuw aangemaakt in {city['name']}, nog geen bestaande halte "
                               f"gevonden ({n} deeltrajecten)"})
            continue
        s = {"stop_id": new_id(), "name": tname.strip(), "kind": stop_kind(tname), "parent_id": city["stop_id"],
             "department": city["department"], "municipality": city["name"], "lat": "", "lon": "",
             "coord_source": "", "verified": "0", "url": "", "notes": "NAKIJKEN: nieuw uit Pinbus"}
        stops.append(s)
        by_id[s["stop_id"]] = s
        children[city["stop_id"]].append(s)
        link(src_id, tname, s["stop_id"], "new", "")
        stats["halte nieuw"] += 1
        review.append({"source_stop_id": src_id, "pinbus_name": tname, "result": "nieuw", "stop_id": s["stop_id"],
                       "note": (("meerdere kandidaten: " + ", ".join(f"{k['stop_id']} {k['name']}" for k in multi))
                                if multi else f"geen halte met deze naam in {city['name']}") + f" ({n} deeltrajecten)"})

    # Stops die eerder door deze import zijn aangemaakt en nu geen koppeling meer hebben (de Pinbus-
    # halte wijst nu naar een bestaande stop): verwijderen en vastleggen in merged_stops.csv.
    linked = {r["stop_id"] for r in sources}
    has_children = {x["parent_id"] for x in stops}
    orphans = [x for x in stops if x["stop_id"] not in linked and x["stop_id"] not in has_children
               and x["notes"].startswith("NAKIJKEN: nieuw uit Pinbus")]
    if orphans:
        from merge_stops import MERGED, MERGED_COLS, read_merged
        merged = read_merged()
        old_src = {r["stop_id"]: r["source_stop_id"] for r in read("stop_sources") if r["source"] == SOURCE}
        now = {r["source_stop_id"]: r["stop_id"] for r in sources if r["source"] == SOURCE}
        for o in orphans:
            new = now.get(old_src.get(o["stop_id"], ""), "")
            merged.append({"old_stop_id": o["stop_id"], "new_stop_id": new, "old_name": o["name"],
                           "date": today, "note": "nieuw uit Pinbus, bleek te bestaan"})
            stats["opgeruimd"] += 1
        stops = [x for x in stops if x not in orphans]
        with open(MERGED, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=MERGED_COLS, lineterminator="\n")
            w.writeheader()
            for m in sorted(merged, key=lambda m: m["old_stop_id"]):
                w.writerow({c: m.get(c, "") for c in MERGED_COLS})

    write("stops", stops)
    write("stop_sources", sources)
    with open(os.path.join(DATA, "pinbus_review.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["source_stop_id", "pinbus_name", "result", "stop_id", "note"],
                           lineterminator="\n")
        w.writeheader()
        for r in sorted(review, key=lambda r: (r["result"], r["source_stop_id"])):
            w.writerow(r)
    print("Pinbus:", dict(stats))
    print(f"Na te kijken: {len(review)} regels in data/pinbus_review.csv")


if __name__ == "__main__":
    main()
