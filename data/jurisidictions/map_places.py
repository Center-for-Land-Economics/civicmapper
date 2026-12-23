#!/usr/bin/env python3
"""
Which places get a dot (and a row) on the city picker map, by one written-down standard.

A city / town inside a county bake is IN when any of these holds:
  1. population >= POP_THRESHOLD (Census Vintage 2024 estimates, sub-est2024.csv);
  2. it is its county's ANCHOR: the county's largest loaded city, holding >= ANCHOR_SHARE of the
     county's population (Bellingham in Whatcom, Lynchburg city);
  3. it is a state capital (CAPITALS);
  4. it is a county seat (SEATS; county-equivalent cities are their own seat);
  5. it is in OVERRIDES (manual decisions).
A city listed in COMBINED is never IN on its own: the combined view named there takes its dot
(twin cities shown as one place, e.g. Bloomington-Normal).
Rules 1 and 2 need at least MIN_LOADED of the city's Census area inside the bake: a city that
mostly lies in counties we haven't loaded (Round Rock, League City) would open a nearly empty view.
A county view, or a whole-bake view, is IN when no IN city lies inside it (Fairfax County,
Arlington County), so every bake stays reachable from the map.

Everything else is OUT: not on the map and not listed on its own, but found by search and
selectable inside its county / region. Legacy cities (no bake) are always IN.

Writes viz/src/map-places.json (read by cities-page.ts), and a view (v-<slug>.json, focus on the
jurisdiction) for every IN city that has none yet. Re-run after adding a bake or a view:
    python3 data/jurisidictions/map_places.py
"""
from __future__ import annotations

import csv
import glob
import json
import re
import unicodedata
import urllib.request
from collections import defaultdict
from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point, shape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
VIZ = ROOT / "viz"
POP_CSV = HERE / "data" / "census" / "sub-est2024.csv"
POP_URL = "https://www2.census.gov/programs-surveys/popest/datasets/2020-2024/cities/totals/sub-est2024.csv"

POP_THRESHOLD = 100_000
ANCHOR_SHARE = 0.25
MIN_LOADED = 0.5

# County seats of the bakes' counties, by county FIPS -> jurisdiction name as the bake spells it.
# None: no incorporated seat to show (CT abolished county government; Arlington VA's seat is an
# unincorporated CDP). County-equivalent cities are their own seat.
SEATS = {
    "02020": "Anchorage", "06037": "Los Angeles", "08031": "Denver", "08059": "Golden", "08069": "Fort Collins",
    "08101": "Pueblo", "09110": None, "11001": "Washington", "13135": "Lawrenceville",
    "17031": "Chicago", "18141": "South Bend", "22071": "New Orleans", "24031": "Rockville",
    "24033": "Upper Marlboro", "24510": "Baltimore", "25017": "Cambridge", "25021": "Dedham",
    "25025": "Boston", "26049": "Flint", "26081": "Grand Rapids", "26163": "Detroit", "27053": "Minneapolis",
    "27123": "St. Paul", "29189": "Clayton", "29510": "St. Louis", "31055": "Omaha",
    "31109": "Lincoln", "34021": "Trenton", "34035": "Somerville", "35001": "Albuquerque",
    "36055": "Rochester", "36067": "Syracuse", "39035": "Cleveland", "39049": "Columbus",
    "39061": "Cincinnati", "40143": "Tulsa", "41051": "Portland", "42003": "Pittsburgh",
    "44007": "Providence", "48029": "San Antonio", "48041": "Bryan", "48061": "Brownsville",
    "48085": "McKinney", "48113": "Dallas", "48121": "Denton", "48141": "El Paso",
    "48201": "Houston", "48303": "Lubbock", "48355": "Corpus Christi", "48375": "Amarillo",
    "48381": "Canyon", "48409": "Sinton", "48439": "Fort Worth", "48453": "Austin",
    "48479": "Laredo", "37183": "Raleigh", "49035": "Salt Lake City", "49049": "Provo", "51013": None, "51059": "Fairfax",
    "51540": "Charlottesville", "51600": "Fairfax", "51660": "Harrisonburg",
    "51680": "Lynchburg", "51700": "Newport News", "51760": "Richmond", "53011": "Vancouver",
    "53033": "Seattle", "53053": "Tacoma", "53063": "Spokane", "53067": "Olympia",
    "53073": "Bellingham", "54061": "Morgantown",
}
# Fairfax County's seat is the independent City of Fairfax, which sits in its own county
# (51600) in the bake; listed under both so either county resolves it.

# State capitals, by state FIPS (only the states the bakes touch need to match, but all are here).
CAPITALS = {
    "01": "Montgomery", "02": "Juneau", "04": "Phoenix", "05": "Little Rock", "06": "Sacramento",
    "08": "Denver", "09": "Hartford", "10": "Dover", "11": "Washington", "12": "Tallahassee",
    "13": "Atlanta", "15": "Honolulu", "16": "Boise", "17": "Springfield", "18": "Indianapolis",
    "19": "Des Moines", "20": "Topeka", "21": "Frankfort", "22": "Baton Rouge", "23": "Augusta",
    "24": "Annapolis", "25": "Boston", "26": "Lansing", "27": "St. Paul", "28": "Jackson",
    "29": "Jefferson City", "30": "Helena", "31": "Lincoln", "32": "Carson City",
    "33": "Concord", "34": "Trenton", "35": "Santa Fe", "36": "Albany", "37": "Raleigh",
    "38": "Bismarck", "39": "Columbus", "40": "Oklahoma City", "41": "Salem",
    "42": "Harrisburg", "44": "Providence", "45": "Columbia", "46": "Pierre", "47": "Nashville",
    "48": "Austin", "49": "Salt Lake City", "50": "Montpelier", "51": "Richmond",
    "53": "Olympia", "54": "Charleston", "55": "Madison", "56": "Cheyenne",
}

# Populations the Census file doesn't have: non-US units (Statistics Norway / Statistics Estonia,
# 2024) and legacy cities not yet in a bake. Used to order names in the picker's cluster pills.
# Vancouver, Statistics Canada 2021: https://www150.statcan.gc.ca/n1/daily-quotidien/220209/t004a-eng.htm
INTL_POP = {"ca-5915022": 662_248, "no-0301": 717_710, "ee-0784": 457_572}
LEGACY_POP = {"nyc": 8_478_072, "copenhagen": 667_099}

# Manual decisions: (bake, jurisdiction) always IN.
OVERRIDES = {
    ("geneseemetro", "Flint"), ("brazosvalley", "Bryan"), ("olympiametro", "Olympia"),
    ("lacounty", "Culver City"), ("centralnj", "Princeton"), ("gwinnettmetro", "Duluth"),
    ("dcmetro", "Rockville"), ("bostonmetro", "Somerville"), ("bostonmetro", "Brookline"),
}

# A city whose dot keeps opening a view on a frozen bake: (live bake, name) -> view. Flint's own
# roll (flintmetro) has land values; the county-wide geneseemetro has total value only.
FROZEN_VIEWS = {("geneseemetro", "Flint"): "v-flint"}

# Twin cities shown as one place: combined view -> (bake, its member jurisdictions). The members
# get no dot or row of their own (they stay searchable and selectable inside the combined view),
# and the combined view takes the dot, ordered by the members' summed population.
COMBINED = {
    "v-bloomingtonnormal": ("bloomingtonnormal", ("Bloomington", "Normal")),
}

# Townships are the jurisdictions in these states (region_tagging.JURISDICTION_FROM_COUSUB), so
# their populations come from the county-subdivision rows; elsewhere from the place rows.
COUSUB_STATES = {"42", "26", "25", "09", "34", "44"}
LSAD = (r" (city and borough|consolidated government \(balance\)|metro government \(balance\)|"
        r"unified government \(balance\)|urban county|charter township|city|town|village|borough|"
        r"township|municipality|plantation|CDP)$")


def log(*a):
    print(*a, flush=True)


def populations():
    if not POP_CSV.exists():
        POP_CSV.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(POP_URL, headers={"User-Agent": "civicmapper-etl/1.0"})
        POP_CSV.write_bytes(urllib.request.urlopen(req, timeout=300).read())
    places, mcds, counties = defaultdict(dict), defaultdict(dict), {}
    for r in csv.DictReader(open(POP_CSV, encoding="latin-1")):
        p = int(r["POPESTIMATE2024"])
        if r["SUMLEV"] == "050":
            counties[r["STATE"] + r["COUNTY"]] = p
            continue
        if r["SUMLEV"] not in ("162", "061", "170", "172"):
            continue
        d = mcds[r["STATE"] + r["COUNTY"]] if r["SUMLEV"] == "061" else places[r["STATE"]]
        n = r["NAME"]
        for k in {n, re.sub(r" \(balance\)$", "", re.sub(LSAD, "", n)),
                  re.sub(" charter township$", " township", n)}:
            k = k.lower()
            d[k] = max(d.get(k, 0), p)
    return places, mcds, counties


_overlays: dict = {}


def loaded_share(j, bakes) -> float:
    """Share of a city's Census area inside its bake (1.0 unless the bake marks it partial)."""
    b = bakes[j["bake"]]
    if j["name"] not in (b.get("partial", {}).get("jurisdiction") or []):
        return 1.0
    import region_tagging as rt
    if j["bake"] not in _overlays:
        _overlays[j["bake"]] = gpd.read_file(VIZ / "public" / f"{j['bake']}-jurisdiction-overlay.geojson").to_crs(5070)
    ov = _overlays[j["bake"]]
    loaded = ov[ov["name"] == j["name"]].area.sum()
    for st in sorted({c["fips"][:2] for c in b["counties"]}):
        t = rt.tiger("jurisdiction", st)
        t = t[t["name"] == j["name"]]
        if len(t):
            return float(loaded / t.to_crs(5070).area.sum())
    return 1.0


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s.lower())


def main():
    places, mcds, county_pop = populations()
    bakes = {Path(p).stem: json.load(open(p)) for p in glob.glob(str(VIZ / "src/bakes/*.json"))}
    views = {Path(p).stem: json.load(open(p)) for p in glob.glob(str(VIZ / "src/cities/*.json"))}
    index = json.load(open(VIZ / "public/county-index.geojson"))["features"]
    live = {f["properties"]["bake"] for f in index}  # superseded bakes (denvermetro) are not indexed
    cpoly = {f["properties"]["fips"]: (f["properties"]["bake"], shape(f["geometry"])) for f in index}

    city_view = {(v["bake"], v["focus"]["value"]): k for k, v in views.items()
                 if v.get("bake") and v.get("kind") == "city" and v.get("focus", {}).get("field") == "jurisdiction"}
    city_view.update(FROZEN_VIEWS)

    # Every jurisdiction of every live bake, with a point (view coords, else the overlay
    # polygon's representative point), population, and the county it sits in.
    juris = []
    for bk, b in bakes.items():
        if bk not in live or "jurisdiction" not in b["bounds"]:
            continue
        ov = VIZ / "public" / f"{bk}-jurisdiction-overlay.geojson"
        pts = {}
        if ov.exists():
            g = gpd.read_file(ov)
            pts = {n: geom.representative_point() for n, geom in zip(g["name"], g.geometry)}
        fips = [c["fips"] for c in b["counties"]]
        for name in b["bounds"]["jurisdiction"]:
            if name.startswith("Unincorporated") or name == "County subdivisions not defined":
                continue
            view = city_view.get((bk, name))
            pt = Point(*views[view]["coords"]) if view else pts.get(name)
            if pt is None:
                w, s, e, n = b["bounds"]["jurisdiction"][name]
                pt = Point((w + e) / 2, (s + n) / 2)
            county = next((f for f in fips if f in cpoly and cpoly[f][1].contains(pt)), None)
            key = name.lower()
            pop = next((mcds[f][key] for f in fips if f[:2] in COUSUB_STATES and key in mcds.get(f, {})), None)
            if pop is None:
                pop = max((places[f[:2]].get(key, 0) for f in fips), default=0) or None
            juris.append(dict(bake=bk, name=name, view=view, pt=pt, county=county, pop=pop,
                              state=(county or fips[0])[:2]))

    # Rules.
    largest = {}
    for j in juris:
        c = j["county"]
        if c and (c not in largest or (j["pop"] or 0) > (largest[c]["pop"] or 0)):
            largest[c] = j
    seats = {(cpoly[f][0], n) for f, n in SEATS.items() if n and f in cpoly}
    for j in juris:
        why = []
        size_ok = loaded_share(j, bakes) >= MIN_LOADED
        if (j["pop"] or 0) >= POP_THRESHOLD and size_ok:
            why.append("population")
        c = j["county"]
        if size_ok and c and largest.get(c) is j and county_pop.get(c) and (j["pop"] or 0) >= ANCHOR_SHARE * county_pop[c]:
            why.append("anchor")
        if CAPITALS.get(j["state"]) == j["name"]:
            why.append("capital")
        if (j["bake"], j["name"]) in seats:
            why.append("seat")
        if (j["bake"], j["name"]) in OVERRIDES:
            why.append("override")
        j["why"] = why
    combined_members = {(bk, n): k for k, (bk, names) in COMBINED.items() for n in names}
    for j in juris:
        if (j["bake"], j["name"]) in combined_members:
            j["why"] = []

    for f, n in SEATS.items():
        if n and f in cpoly and not any(j["bake"] == cpoly[f][0] and j["name"] == n for j in juris):
            log(f"  WARNING seat {n} ({f}) is not a jurisdiction of {cpoly[f][0]}")
    for bk, n in OVERRIDES:
        if not any(j["bake"] == bk and j["name"] == n for j in juris):
            log(f"  WARNING override {n} ({bk}) is not a jurisdiction of that bake")
    for k, (bk, names) in COMBINED.items():
        if k not in views:
            log(f"  WARNING combined view {k} does not exist")
        for n in names:
            if not any(j["bake"] == bk and j["name"] == n for j in juris):
                log(f"  WARNING combined member {n} ({bk}) is not a jurisdiction of that bake")

    # Views for IN cities that have none.
    taken = set(views)
    created = []
    for j in juris:
        if not j["why"] or j["view"]:
            continue
        key = "v-" + slug(j["name"])
        if key in taken or key[2:] in taken:
            key = f"v-{slug(j['name'])}{bakes[j['bake']]['state']}"
        b = bakes[j["bake"]]
        v = {
            "notes": [f"View over the {j['bake']} county bake (docs/county-primitive.md), generated by "
                      f"data/jurisidictions/map_places.py because {j['name']} is on the map "
                      f"({', '.join(j['why'])}). stage 'dev' while the rollout runs."],
            "displayName": j["name"], "state": b["state"], "kind": "city", "bake": j["bake"],
            "focus": {"field": "jurisdiction", "value": j["name"]}, "stage": "dev",
            "hideUnderutilized": True, "hideRemnants": True,
            "coords": [round(j["pt"].x, 4), round(j["pt"].y, 4)],
        }
        (VIZ / "src/cities" / f"{key}.json").write_text(json.dumps(v, indent=2, ensure_ascii=False) + "\n")
        j["view"] = key
        taken.add(key)
        views[key] = v
        created.append(key)

    # County / whole-bake views: IN when no IN city lies inside them.
    in_pts = [j["pt"] for j in juris if j["why"]]
    county_dots, dot_pop = [], {}
    for k, v in sorted(views.items()):
        if not v.get("bake") or v["bake"] not in live:
            continue
        kind, focus = v.get("kind"), v.get("focus")
        if kind == "city" and focus and focus["field"] == "county":
            county_dots.append(k)  # county-equivalent city outside the US (Oslo, Tallinn)
            dot_pop[k] = sum(INTL_POP.get(c["fips"], 0) for c in bakes[v["bake"]]["counties"]
                             if c["name"] == focus["value"]) or None
            continue
        if kind not in ("county", None):
            continue
        fips = [c["fips"] for c in bakes[v["bake"]]["counties"]
                if not focus or (focus["field"] == "county" and c["name"] == focus["value"])]
        polys = [cpoly[f][1] for f in fips if f in cpoly]
        if k in COMBINED:
            county_dots.append(k)
            members = COMBINED[k][1]
            dot_pop[k] = sum(j["pop"] or 0 for j in juris if j["bake"] == v["bake"] and j["name"] in members) or None
            continue
        if polys and not any(p.contains(pt) for p in polys for pt in in_pts):
            county_dots.append(k)
            dot_pop[k] = sum(county_pop.get(f, 0) for f in fips) or None

    out = {
        "notes": ["Generated by data/jurisidictions/map_places.py; do not edit by hand (edit the rule "
                  "lists in that script). 'in': view key -> why it is on the map. Views not listed are "
                  "searchable and selectable within their region but get no dot or row of their own."],
        "rule": {"population": POP_THRESHOLD, "anchorShare": ANCHOR_SHARE,
                 "source": "Census Vintage 2024 population estimates (sub-est2024)"},
        "in": {j["view"]: {"name": j["name"], "pop": j["pop"], "why": j["why"]}
               for j in sorted(juris, key=lambda j: -(j["pop"] or 0)) if j["why"]},
        "countyDots": county_dots,
        # Every on-map key -> population (cities, county dots, legacy cities): orders cluster pills.
        "population": {**{j["view"]: j["pop"] for j in juris if j["why"]}, **dot_pop,
                       **LEGACY_POP},
    }
    (VIZ / "src/map-places.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    n_in = len(out["in"])
    log(f"{n_in} cities in ({len(created)} new views), {len(county_dots)} county dots; "
        f"{len(juris) - n_in} jurisdictions out")
    log("new views: " + ", ".join(created))


if __name__ == "__main__":
    main()
