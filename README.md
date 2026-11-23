# colombia-stops

Herbruikbare database van bushaltes en terminals in Colombia, met coördinaten en een
koppeling naar de ID's van verschillende bronnen (scrapers). Eerste bron: redbus.co
(repo `gtfs-redbus`). Elke nieuwe scraper koppelt zijn eigen ID's aan dezelfde stops en
krijgt zo meteen de coördinaten.

## Data (`data/`, de bron van waarheid)

| Bestand | Inhoud |
|---|---|
| `stops.csv` | `stop_id` (eigen, vast: `CO000001`), `name`, `kind` (`city`, `terminal`, `stop`, `office`, `airport`), `parent_id` (de city), `department`, `municipality`, `lat`, `lon`, `coord_source` (`manual`, `osm`, `redbus`, `legacy`, `photon`), `verified` (0/1), `url`, `notes` |
| `stop_sources.csv` | koppeling per bron: `source`, `source_stop_id`, `source_name`, `stop_id`, `method` (`exact`, `fuzzy`, `manual`, `import`, `new`), `confidence`, `first_seen`, `last_seen` |
| `aliases.csv` | andere namen voor een stop (helpt bij het koppelen van nieuwe bronnen) |

Een `city` is een plaats om stops onder te groeperen, geen echte halte. Steden en stops
zonder coördinaat mogen; ze worden later aangevuld.

Markeringen aan het begin van `notes`:
- `NAKIJKEN:` coördinaat of koppeling twijfelachtig; staat op `verified=0` en de notitie zegt wat er mis is.
- `NIET EXPORTEREN:` plek niet te vinden (of één bron-ID voor meerdere plekken); blijft zonder
  coördinaat en hoort niet in een GTFS-export. Ritten houden hun andere haltes.

Regels:
- `stop_id` verandert nooit. Twee stops samenvoegen = de koppelingen van de ene naar de
  andere zetten en de overbodige stop verwijderen.
- De CSV's worden gesorteerd weggeschreven, zodat een wijziging een kleine diff is.
- Wijzigingen bij voorkeur via een pull request; de workflow *Controleren* draait dan.

## Scripts

    python scripts/validate.py                    # controles (ID's, parents, coördinaten in Colombia, ...)
    python scripts/build.py                       # dist/stops.sqlite, dist/stops.geojson, dist/map.html
    python scripts/import_redbus.py redbus.db     # nieuwe redbus-locaties opnemen (herhaalbaar)
    python scripts/import_legacy.py Stops.db      # oude stopdatabase (PowerShell-project), eenmalig
    python scripts/import_pinbus.py pinbus.db     # Pinbus-steden en -opstappunten koppelen (herhaalbaar)

Bronnen in `stop_sources`: `redbus` (station-ID), `legacy` (stop_id uit de oude
database), `teletiquete` (plaatsnaam uit de oude koppeltabel) en `pinbus`:
- Pinbus-stad-ID (bv. `44` = Montería) en `<stad-ID>:<opstappunt>` (bv. `44:Terminal de Monteria`),
  uit [gtfs-pinbus](https://github.com/mvanlaar/gtfs-pinbus); Pinbus geeft opstappunten alleen als
  naam, zonder eigen ID;
- de oudere rijen met een plaatsnaam als ID (`ABRIAQUI`, method `legacy`) komen uit de oude
  koppeltabel en botsen daar niet mee.

## Departementen

`department` volgt ISO 3166-2:CO (`DEPARTMENTS` in `scripts/stopslib.py`, gecontroleerd door
`validate.py`). **Bogotá is een eigen Distrito Capital (`DC`, "Bogotá D.C.")**, niet Cundinamarca;
dat geldt ook voor Fontibón en Yomasa. RedBus zet Bogotá onder Cundinamarca;
`import_redbus.py` corrigeert dat (`canonical_department`).

Pinbus gebruikt dezelfde ISO-codes ('COR (Todas)'), maar zet `DC` ook bij veel plaatsen buiten
Bogotá (Aguazul, Leticia, Jamundí, Piendamó…): `DC` telt daar niet als departement.

## Pinbus (`import_pinbus.py`)

Stad via de redBus-koppeling (tabel `city_map` in pinbus.db), anders op naam + departement,
anders nieuw. Opstappunt binnen die stad op naam (ook bronnamen en aliassen), op eigen woorden
('Simón Bolívar Barranquilla' = 'Barranquilla - Simon Bolivar'), of bij een generieke naam
('Terminal de X') de enige terminal of halte daar; anders nieuw (zonder coördinaat, `NAKIJKEN:`).
Vliegvelden zijn bij Pinbus een "stad" en worden aan de airport-stop gekoppeld.
Twijfelgevallen staan in `data/pinbus_review.csv` (wordt elke run opnieuw geschreven); een
correctie zet je in `stop_sources` met method `manual`, die laat het script staan.

Stand 23-11-2026 (week 23–29 nov): 472 steden en 403 opstappunten; gewogen naar deeltrajecten
95,7% exact, 3,1% fuzzy, 1,2% nieuw; 98,2% met eigen coördinaat, 1,3% via de stad.

Redbus heeft voor één terminal vaak meerdere records ('Terminal de Duitama', 'Terminal de
Transporte Duitama'); die worden bij het importeren één stop.

## Correcties op redbus

Redbus hangt sommige opstappunten onder een stad met het verkeerde departement (bv. SINCERIN
onder "Bolivar (cau)", SAN JUAN onder "San Juan (Ces)"). `data/redbus_stop_corrections.csv`
zet ze onder de juiste plaats: regels met status `apply` worden door `import_redbus.py`
toegepast (nieuwe steden worden zo nodig aangemaakt, OSM-coördinaten van de verkeerde plaats
gewist); `review` = nog na te kijken. Kandidaten komen uit `check_city_links.py` in
gtfs-redbus (`data/city_link_candidates.csv`).

## Coördinaten via Photon (adressen)

`geocode_points.py` in gtfs-redbus geocodeert elk opstappunt met Photon (naam van het punt
en de adressen uit de ritdetails) naar tabel `point_geocodes`. `import_redbus.py` neemt die
over voor stops zonder coördinaat (`coord_source = photon`, kwaliteit `poi`/`house`/`street`
in `notes`), alleen binnen 15 km van de plaats en 20 km van de stad hier.

## Coördinaten uit OpenStreetMap

De workflow *OSM-kandidaten* (handmatig starten) downloadt het Colombia-extract van
Geofabrik, filtert met `osmium` plaatsen, busstations en departementsgrenzen, bepaalt per
punt het departement (`fetch_osm.py`) en vult ontbrekende coördinaten aan (`match_osm.py`).
Geen publieke Overpass-server nodig; de datum van de OSM-data staat bij elke osm-koppeling.
Met de variabele `STOPS_RUNNER` kan hij op een eigen runner draaien.
1. steden: OSM-plaats met dezelfde naam in hetzelfde departement;
2. terminals: OSM-busstation binnen 15 km van de stad met passende naam (of het enige
   binnen 3 km als de stad één terminal heeft);
3. haltes: OSM-plaats met dezelfde naam (in het departement, of uniek in Colombia).

Bestaande coördinaten worden nooit overschreven. Het resultaat komt op de branch
`osm-matches`; `osm_report.csv` (in de release `osm`) toont per toewijzing de afstand tot
de stad. Na controle samenvoegen in `main`.

## Publicatie

Bij elke push naar `main` bouwt de workflow *Publiceren* de bestanden en zet ze in de
release `latest`:
- `stops.sqlite`: tabellen `stops`, `stop_sources`, `aliases` en view `v_source_stops`
  (bron + bron-ID -> stop met coördinaat, of die van de stad als de stop er geen heeft);
- `stops.geojson`: alle stops met coördinaat;
- `map.html`: kaart (Leaflet + OpenStreetMap). Downloaden en in de browser openen.

## Gebruik vanuit een scraper

    gh release download latest -R mvanlaar/colombia-stops -p stops.sqlite -D data/

```sql
SELECT stop_id, name, lat, lon, coord_source
FROM v_source_stops WHERE source = 'redbus' AND source_stop_id = '304867';
```

Omdat de repo privé is, heeft een workflow in een andere repo een token met leesrechten
op deze repo nodig (fine-grained PAT met *Contents: read*), als secret.

## Licentie van coördinaten

Coördinaten uit OpenStreetMap vallen onder de ODbL (© OpenStreetMap-bijdragers). Wordt
deze database gedeeld, dan moet dat onder dezelfde licentie, met bronvermelding. Daarom
houdt `coord_source` per stop de herkomst bij.
