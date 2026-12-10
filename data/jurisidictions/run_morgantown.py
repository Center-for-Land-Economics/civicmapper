#!/usr/bin/env python3
"""
Build the City of Morgantown, WV canonical parcel parquet (ported from morgantown.ipynb), and
Monongalia County (FIPS 54061) whole-county in county mode.

Sources:
- Parcels: Monongalia County GIS, Monongalia_AGOL layer 6 "Parcels" (public, no token):
  https://services3.arcgis.com/MGBEQZtkTlJin8UB/arcgis/rest/services/Monongalia_AGOL/FeatureServer/6
  ~56k rows countywide (one row per polygon; a dmp/parid can carry several). Fields used: dmp,
  parid, own1, own2, aprland, aprbldg, PRC. aprland / aprbldg are the county's APPRAISED land and
  building values (100% of market). West Virginia assesses at 60% of appraisal; the notebook used
  the appraised fields directly and so does this script, so values here are market (100%), not
  assessed. PRC is the WV IAS property-record-card URL (https://wvias.io/prc/Monongalia/<year>/<parid>).
- Land use ("LandUse"): the WV IAS property-record API, https://api.wvias.io/v1/prc/Monongalia/
  <year>/<parid>?apiKey=..., data[0].parcel.luc (notebook cells 2-3). It needs WVIAS_API_KEY
  (environment or data/.env); the notebook notes the key is the one wvias.io's own front end
  sends, not an issued credential. Results are cached per parid in
  data/morgantown/morgantown-wv-landuse.parquet so the ~56k lookups happen once.
- City boundary: Monongalia_AGOL layer 16 "IncorporatedPlace" (NAME10 = 'Morgantown'). The
  notebook used osmnx.geocode_to_gdf("Morgantown, West Virginia, USA") (Nominatim), which is not
  reachable here; the county's own incorporated-place layer stands in for it (as run_cincinnati
  uses the CAGIS boundary for its OSM boundary).

Pipeline (faithful to the notebook):
1. Pull the whole layer (the notebook did too; city mode clips afterwards). Raw pull cached.
2. LandUse per parid (WV IAS; see LAND-USE FALLBACK below when it is unavailable).
3. Collapse on dmp: every column "first" (values included, never summed), geometries unioned
   where they touch, else MultiPolygon. groupby(dropna=False): every NULL dmp falls in ONE group
   in city mode (notebook quirk); county mode keys NULL dmps by parid / OBJECTID instead.
4. LandUse -> PROPERTY_CATEGORY via the notebook table; anything containing "exempt" -> "Exempt /
   Misc"; unmapped -> "Other"; missing LandUse -> "Other".
5. City mode: keep valid geometries fully WITHIN the city boundary.
6. Drop PROPERTY_CATEGORY containing "Exempt" (the notebook's only exemption rule: "Vacant Exempt
   Land", "Other Miscellaneous Exempt", also "Auxiliary Improvements", "Unsound ... Structure",
   "Ice House", which its table maps to "Exempt / Misc").
7. Refined: "Vacant" in category -> Vacant, "Parking" -> Parking Lot, total > 0 and aprbldg < 50%
   of total -> Underdeveloped, else None.
8. Area in EPSG:26853 (NAD83 / West Virginia North, US ft; see FEET_CRS); per-sqft = value / area (0 when
   area is 0). land = aprland, improvement = aprbldg, link = PRC.
9. smooth_land_value_per_sqft (k=10) and smooth_full_land_value (notebook cell 5). The published
   parquet's smooth_* columns equal the unsmoothed values exactly (a post-step not in the notebook);
   this script smooths as the notebook does.
Canonical additions (not in the notebook): full_market_value = aprland + aprbldg, exemption_flag
(0 after the drop), land_area_acres (from the same area), improvement-ratio fields, likely_remnant
(UTM area < 500 sqft, flag_remnants.py's rule).

County mode (build(county=True) / --county): no city clip (build_county clips to the Census
county and tags jurisdictions), invalid geometries repaired, separate output names. Exemption
additionally drops PUBLIC OWNERS by owner keyword (OWNER_EXEMPT_KW: WVU, state / city / town /
county bodies, boards of education, public service districts, the US, churches, cemeteries,
volunteer fire companies). The notebook's LandUse rule keeps most of them (it kept 203 WVU and 169
City of Morgantown parcels inside the city at full appraisal), while the state exempts them.

LAND-USE FALLBACK (api.wvias.io unreachable or no WVIAS_API_KEY; the case on 2026-12-10, when the
host was refused by this environment's proxy):
- Category for a parid that the published city parquet (morgantown-wv-parcels.parquet, the
  notebook's output, via legacy_frames) carries is that published category, i.e. the notebook's
  own LandUse result. Those parcels were non-exempt under the notebook rule.
- Any other parcel: "Vacant Land" when aprbldg == 0 (in the published file 90% of improvement-free
  parcels are Vacant Land, and 99% of Vacant Land has aprbldg <= 100), else "Other"; exemption by
  owner keyword (in city mode only for these unseeded parcels, so city mode keeps the notebook's
  kept parcels; in county mode for every parcel).
- The output column landuse_source says which rule categorised each parcel
  (wvias / published / value).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

import geopandas as gpd
import html
import numpy as np
import pandas as pd
import requests
from shapely.geometry import MultiPolygon
from shapely.ops import unary_union

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
from data.parcel_calculations import add_improvement_ratio_fields, smooth_land_value_per_sqft  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "morgantown"
RAW_CACHE = DATA_DIR / "monongalia-wv-parcels-raw.parquet"        # whole layer, both modes
LANDUSE_CACHE = DATA_DIR / "morgantown-wv-landuse.parquet"         # parid -> LandUse (WV IAS)
BOUNDARY_CACHE = DATA_DIR / "morgantown-boundary.geojson"
CITY_STEM = "morgantown-wv-parcels"
COUNTY_STEM = "monongalia-wv-county-parcels"

SERVICE = "https://services3.arcgis.com/MGBEQZtkTlJin8UB/arcgis/rest/services/Monongalia_AGOL/FeatureServer"
PARCELS_URL = f"{SERVICE}/6/query"
PLACES_URL = f"{SERVICE}/16/query"
WVIAS_API = "https://api.wvias.io/v1/prc"
OUT_FIELDS = "OBJECTID,dmp,parid,own1,own2,aprland,aprbldg,acres,PRC"
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json"}
PAGE = 1000          # layer maxRecordCount
# NAD83 / West Virginia North (ftUS), the layer's native CRS. The notebook named "EPSG:6448" as
# "NAD83(WV North), US Survey Feet", but EPSG:6448 is NAD83(2011) / Idaho Central (metres), which
# gives areas ~0.114x the true sqft; the published parquet's area_sqft is true WV North sqft
# (0.9994x geodesic), so the notebook's stated intent is what shipped.
FEET_CRS = "EPSG:26853"
SQFT_PER_ACRE = 43560.0
REMNANT_SQFT = 500

MORGANTOWN_LANDUSE_TO_CATEGORY = {
    # --- Residential ---
    "Residential 1 Family": "Single Family Residential",
    "Residential 2 Family": "Small Multi-Family (2–4 units)",
    "Residential 3 Family": "Small Multi-Family (2–4 units)",
    "Residential 4 Family": "Small Multi-Family (2–4 units)",
    "Apartments Garden (1-3 stories": "Large Multi-Family (5+ units)",
    "High Rise-Apartments": "Large Multi-Family (5+ units)",
    "Boarding/Rooming House": "Large Multi-Family (5+ units)",
    "Condominium (Fee simple)": "Other Residential",
    "Condominium (Common element)": "Other Residential",
    "Downtown Row Type": "Other Residential",
    "Residental Bldg. On Comm. Land": "Other Residential",
    "Res. Structure on Apt. Value L": "Other Residential",
    "Mixed Residental/Commercial": "Mixed Use",
    "Mixed Residential/Commercial": "Mixed Use",
    "Mobile Home": "Mobile Homes",
    "Mobile Home Park": "Mobile Homes",
    # --- Vacant land ---
    "Residential Vacant Land": "Vacant Land",
    "General Commerical Vacant Land": "Vacant Land",
    "Apartment Vacant Land": "Vacant Land",
    "Utility Vacant Land": "Vacant Land",
    "Lg. Vacant Tracts w/unknown": "Vacant Land",
    "Vacant Land": "Vacant Land",
    "Vacant Exempt Land": "Vacant Land",
    # --- Agriculture ---
    "Active Farm": "Agricultural",
    "Inactive Farm": "Agricultural",
    # --- Retail / service commercial ---
    "Retial - Single Occupancy": "Retail / Commercial",
    "Retail - Multiple Occupancy": "Retail / Commercial",
    "Restaurant": "Retail / Commercial",
    "Fast Food": "Retail / Commercial",
    "Convenience Food Market": "Retail / Commercial",
    "Supermarket": "Retail / Commercial",
    "Food Stand": "Retail / Commercial",
    "Strip Shopping Center": "Retail / Commercial",
    "Regional Shopping Mall": "Retail / Commercial",
    "Community Shopping Center": "Retail / Commercial",
    "Neighborhood Shopping Center": "Retail / Commercial",
    "Discount Department Store": "Retail / Commercial",
    "Department Store": "Retail / Commercial",
    "Hotel/Motel - Low Rise": "Retail / Commercial",
    "Hotel/Motel - High Rise": "Retail / Commercial",
    "Bar/Lounge": "Retail / Commercial",
    "Bank": "Retail / Commercial",
    "Savings Institution": "Retail / Commercial",
    "Auto Dealer - Full Service": "Retail / Commercial",
    "Auto Service Garage": "Retail / Commercial",
    "Service Station with Bays": "Retail / Commercial",
    "Service Station without Bays": "Retail / Commercial",
    "Car Wash - Automatic": "Retail / Commercial",
    "Car Wash - Manual": "Retail / Commercial",
    "Truck Stop": "Retail / Commercial",
    # --- Office ---
    "Office Bldg. - Low Rise (1-4 s": "Office",
    "Office Bldg. - High Rise (>4 s": "Office",
    "Office Condominium": "Office",
    "Medical Office": "Office",
    "Vetrinary Clinic": "Office",
    # --- Industrial / manufacturing ---
    "Warehouse": "Industrial / Manufacturing",
    "Mini Warehouse": "Industrial / Manufacturing",
    "Warehouse Prefabricated": "Industrial / Manufacturing",
    "Office/Warehouse": "Industrial / Manufacturing",
    "Manufacturing": "Industrial / Manufacturing",
    "Machinery & Equipment Mfg.": "Industrial / Manufacturing",
    "Newspaper Plant": "Industrial / Manufacturing",
    "Steam Generating Plant": "Industrial / Manufacturing",
    "Concrete Mfg.": "Industrial / Manufacturing",
    "Research & Development": "Industrial / Manufacturing",
    "Metal Working": "Industrial / Manufacturing",
    "Chemical Plant": "Industrial / Manufacturing",
    "Petroleum Refinery": "Industrial / Manufacturing",
    "Electronic Equipment Mfg.": "Industrial / Manufacturing",
    "Meat Packing & Slaughterhouse": "Industrial / Manufacturing",
    "Cold Storage Facility": "Industrial / Manufacturing",
    "Natural Gas Extracting Facilit": "Industrial / Manufacturing",
    "Glass Mfg.": "Industrial / Manufacturing",
    "Woodworking Shop": "Industrial / Manufacturing",
    "Saw Mills - Temporary": "Industrial / Manufacturing",
    "Mining, Deep": "Industrial / Manufacturing",
    "Mining, Strip": "Industrial / Manufacturing",
    "Compressor Station (not Public": "Industrial / Manufacturing",
    "Oil & Gas Pipeline (not Public": "Industrial / Manufacturing",
    # --- Parking (split lots vs structures) ---
    "Parking Miscellaneous": "Parking Lots",
    "Parking Garage/Deck": "Parking Structures",
    # --- Utilities / infrastructure ---
    "Telephone Equipment Bldg.": "Utilities / Infrastructure",
    "Radio/TV Transmitter Building": "Utilities / Infrastructure",
    "Rail/Bus/Air Terminal": "Utilities / Infrastructure",
    "Truck Terminal": "Utilities / Infrastructure",
    "Hangar": "Utilities / Infrastructure",
    # --- Institutional / civic ---
    "Religious": "Institutional / Civic",
    "College & University": "Institutional / Civic",
    "School": "Institutional / Civic",
    "Library": "Institutional / Civic",
    "Cemetery": "Institutional / Civic",
    "Police or Fire Station": "Institutional / Civic",
    "Post Office": "Institutional / Civic",
    "Federal/State Building": "Institutional / Civic",
    "Hospital": "Institutional / Civic",
    "Nursing Home": "Institutional / Civic",
    "Day Care Center": "Institutional / Civic",
    "Funeral Home": "Institutional / Civic",
    # --- Recreation / cultural ---
    "Recreational/Health": "Recreation / Cultural",
    "Health Spa": "Recreation / Cultural",
    "Tennis Club - Indoor": "Recreation / Cultural",
    "Racquet Club - Indoor": "Recreation / Cultural",
    "Country Club (with Golf Course": "Recreation / Cultural",
    "Country Club (w/o Golf Course)": "Recreation / Cultural",
    "Club House": "Recreation / Cultural",
    "Amusement Park": "Recreation / Cultural",
    "Auditorium": "Recreation / Cultural",
    "Cultural": "Recreation / Cultural",
    "Bowling Alley": "Recreation / Cultural",
    "Motion Picture Theater": "Recreation / Cultural",
    "Legitimate Theater": "Recreation / Cultural",
    "Radio TV or Motion Picture Stu": "Recreation / Cultural",
    # --- Exempt / misc / odd codes ---
    "Auxiliary Improvements": "Exempt / Misc",
    "Auxiliary Improvement": "Exempt / Misc",
    "Other Miscellaneous Exempt": "Exempt / Misc",
    "Unsound Residential Structure": "Exempt / Misc",
    "Unsound Commercial Structure": "Exempt / Misc",
    "Ice House": "Exempt / Misc",
    "None": "Other",
    "A": "Other",
    "F": "Other",
    "S": "Other",
    "Socla/Fraternal Hall": "Institutional / Civic",
}

# Public / exempt owners (WV Code §11-3-9: state, county, municipal, school, church, cemetery and
# charitable property). Matched on own1 + own2, upper case.
OWNER_EXEMPT_KW = (
    r"WEST VIRGINIA UNIVERSITY|\bWVU\b|BOARD OF GOVERN|\bCITY OF\b|MORGANTOWN CITY OF|WESTOVER CITY OF"
    r"|\bTOWN OF\b|\bVILLAGE OF\b|\bWV DEP|WEST VIRGINIA DEP|DEPT OF (?:TRANSPORTATION|HIGHWAYS)"
    r"|DIVISION OF HIGHWAYS|STATE ROAD COMMISSION|STATE OF WEST VIRGINIA|BOARD OF EDUCATION"
    r"|COUNTY COMMISSION|COUNTY COURT|MONONGALIA COUNTY|\bMON COUNTY\b|BUILDING COMMISSION"
    r"|DEVELOPMENT AUTHORITY|HOUSING AUTHORITY|PARKING AUTHORITY|UTILITY BOARD"
    r"|PUBLIC SERVICE DIST|\bPSD\b|UNITED STATES|\bUSA\b|CHURCH|CHAPEL|CONGREGATION|DIOCESE"
    r"|METHODIST|BAPTIST|PRESBYTERIAN|LUTHERAN|EPISCOPAL|CATHOLIC|MINISTR|CEMETERY"
    r"|PARKS? (?:AND|&) REC|BOPARC|LIBRARY|VOL(?:UNTEER)? FIRE|FIRE (?:DEPARTMENT|COMPANY)"
)
# Private owners those keywords would otherwise catch.
OWNER_EXEMPT_NOT = (r"\bLLC\b|\bINC\b|INCORPORATED|\bCORP|HOMEOWNERS|CONDO|CREDIT UNION"
                    r"|ENTERPRISES|HABITAT|FOUNDATION")


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def request_json(url: str, params: dict, *, timeout: int = 300, attempts: int = 6) -> dict:
    """GET with retries and backoff; ArcGIS overload = HTTP 200 + {"error": ...}."""
    for attempt in range(1, attempts + 1):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()
            body = r.json()
            if isinstance(body, dict) and "error" in body:
                raise RuntimeError(str(body["error"])[:200])
            return body
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError, ValueError,
                RuntimeError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if attempt == attempts or (status is not None and status < 500):
                raise
            wait = 10 * attempt
            log(f"  request failed ({type(exc).__name__}: {str(exc)[:120]}); retry {attempt} in {wait}s")
            time.sleep(wait)
    raise RuntimeError("unreachable")


# ── fetch ─────────────────────────────────────────────────────────────────────
def fetch_parcels() -> gpd.GeoDataFrame:
    """The whole Monongalia parcel layer (both modes: the notebook pulled it all too)."""
    if RAW_CACHE.exists():
        log(f"Using cached parcels: {RAW_CACHE.name}")
        return gpd.read_parquet(RAW_CACHE)
    total = request_json(PARCELS_URL, {"where": "1=1", "returnCountOnly": "true", "f": "json"})["count"]
    log(f"Pulling {total:,} Monongalia County parcels (paginated GeoJSON)...")
    pages, off = [], 0
    while off < total:
        body = request_json(PARCELS_URL, {
            "where": "1=1", "outFields": OUT_FIELDS, "returnGeometry": "true", "outSR": 4326,
            "orderByFields": "OBJECTID", "resultOffset": off, "resultRecordCount": PAGE,
            "f": "geojson"})
        feats = body.get("features", [])
        if not feats:
            break
        # from_features, not read_file: GDAL 3.12 follows exceededTransferLimit and fails.
        pages.append(gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326"))
        off += len(feats)
        if off % 10000 < PAGE:
            log(f"  fetched {off:,}/{total:,}")
    raw = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), geometry="geometry", crs="EPSG:4326")
    if len(raw) != total:
        raise RuntimeError(f"Pulled {len(raw):,} rows but the layer reports {total:,}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(RAW_CACHE, index=False)
    log(f"  cached -> {RAW_CACHE.name} ({len(raw):,} rows)")
    return raw


def fetch_boundary():
    if not BOUNDARY_CACHE.exists():
        r = requests.get(PLACES_URL, params={"where": "NAME10='Morgantown'", "outFields": "NAME10",
                                             "returnGeometry": "true", "outSR": 4326, "f": "geojson"},
                         headers=HEADERS, timeout=120)
        r.raise_for_status()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        BOUNDARY_CACHE.write_bytes(r.content)
    b = gpd.read_file(BOUNDARY_CACHE)
    b = b.set_crs(4326) if b.crs is None else b.to_crs(4326)
    return b.geometry.union_all()


# ── land use (WV IAS) ─────────────────────────────────────────────────────────
def wvias_api_key() -> str | None:
    key = os.environ.get("WVIAS_API_KEY", "").strip()
    if key:
        return key
    env_path = ROOT / "data" / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*WVIAS_API_KEY\s*=\s*(.+?)\s*$", line)
            if m:
                return m.group(1)
    return None


def _prc_parts(prc: str):
    m = re.match(r"^/prc/([^/]+)/([^/]+)/(.+)$", urlparse(prc or "").path)
    return m.groups() if m else None


def _fetch_luc(session: requests.Session, prc: str, key: str):
    parts = _prc_parts(prc)
    if not parts:
        return None
    county, year, pid = parts
    url = f"{WVIAS_API}/{county}/{year}/{pid}"
    for attempt in range(3):
        try:
            r = session.get(url, params={"apiKey": key}, headers=HEADERS, timeout=30)
            if r.status_code in (429,) or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            if r.status_code != 200:
                return None
            data = r.json().get("data") or []
            if not data:
                return None
            d0 = data[0]
            luc = (d0.get("parcel") or {}).get("luc")
            if not luc and isinstance(d0.get("land"), list) and d0["land"]:
                luc = d0["land"][0].get("luc") or d0["land"][0].get("ltype")
            if not luc and isinstance(d0.get("asmt"), list) and d0["asmt"]:
                luc = d0["asmt"][0].get("luc")
            return luc
        except (requests.RequestException, ValueError):
            time.sleep(5 * (attempt + 1))
    return None


def load_landuse(raw: gpd.GeoDataFrame) -> pd.Series:
    """parid -> LandUse from the cache, topped up from the WV IAS API when a key is available."""
    cache = (pd.read_parquet(LANDUSE_CACHE) if LANDUSE_CACHE.exists()
             else pd.DataFrame({"parid": pd.Series(dtype=str), "LandUse": pd.Series(dtype=str)}))
    have = dict(zip(cache["parid"], cache["LandUse"]))
    todo = (raw.dropna(subset=["parid"]).drop_duplicates("parid")
            .loc[lambda d: ~d["parid"].isin(have.keys()), ["parid", "PRC"]])
    key = wvias_api_key()
    if len(todo) and key:
        log(f"WV IAS land use: {len(have):,} cached, fetching {len(todo):,} ...")
        session = requests.Session()
        try:
            got = []
            with ThreadPoolExecutor(max_workers=4) as pool:
                for i, luc in enumerate(pool.map(lambda p: _fetch_luc(session, p, key), todo["PRC"])):
                    got.append(luc)
                    if (i + 1) % 2000 == 0:
                        log(f"  {i + 1:,}/{len(todo):,}")
            new = pd.DataFrame({"parid": todo["parid"].values, "LandUse": got}).dropna(subset=["LandUse"])
            if len(new):
                cache = pd.concat([cache, new], ignore_index=True).drop_duplicates("parid", keep="last")
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                cache.to_parquet(LANDUSE_CACHE, index=False)
                have.update(zip(new["parid"], new["LandUse"]))
            log(f"  WV IAS returned land use for {len(new):,} of {len(todo):,}")
        except Exception as exc:  # noqa: BLE001 - host refused / unreachable: use the fallback
            log(f"  WV IAS unavailable ({type(exc).__name__}: {str(exc)[:160]}); using the fallback")
    elif len(todo):
        log(f"WV IAS land use: no WVIAS_API_KEY; {len(have):,} cached, {len(todo):,} parids without "
            f"land use (fallback categories)")
    return pd.Series(have, dtype=object)


def published_seed() -> pd.Series:
    """parid -> category from the published city parquet (the notebook's own LandUse result)."""
    try:
        import legacy_frames
        pub = legacy_frames.fetch("morgantown")
    except Exception as exc:  # noqa: BLE001
        log(f"  published Morgantown parquet unavailable ({type(exc).__name__}); no seed")
        return pd.Series(dtype=object)
    pid = pub["link"].map(lambda u: unquote(_prc_parts(u)[2]) if _prc_parts(u) else None)
    seed = pd.Series(pub["property_land_use_category"].values, index=pid.values)
    seed = seed[seed.index.notna()]
    return seed[~seed.index.duplicated(keep="first")]


def category_from_landuse(x) -> str:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "Other"
    s = html.unescape(str(x)).strip()
    if "exempt" in s.lower():
        return "Exempt / Misc"
    return MORGANTOWN_LANDUSE_TO_CATEGORY.get(s, "Other")


# ── dmp collapse (notebook cell 3) ────────────────────────────────────────────
def collapse_geometries(geoms):
    geoms = [g for g in geoms if g is not None]
    if not geoms:
        return None
    out = []
    while geoms:
        ref = geoms.pop(0)
        group, rest = [ref], []
        for g in geoms:
            if ref.intersects(g) or ref.touches(g) or ref.equals(g):
                group.append(g)
            else:
                rest.append(g)
        out.append(unary_union(group))
        geoms = rest
    if len(out) == 1:
        return out[0]
    polys = []
    for g in out:
        polys.extend(g.geoms if g.geom_type == "MultiPolygon" else [g])
    return MultiPolygon([p for p in polys if p.geom_type == "Polygon"])


def collapse_on_dmp(parcel: gpd.GeoDataFrame, county: bool) -> gpd.GeoDataFrame:
    if county:  # each NULL dmp is its own parcel (not one shared group)
        key = parcel["dmp"].fillna("__NULL__" + parcel["parid"].fillna(parcel["OBJECTID"].astype(str)))
    else:
        key = parcel["dmp"].fillna("__NULL__")
    cols = [c for c in parcel.columns if c not in ("dmp", "geometry")]
    g = parcel.groupby(key, sort=True, dropna=False)
    coll = g[cols].first()
    sizes = g.size()
    geoms = g["geometry"].first()
    multi = sizes.index[sizes > 1]
    if len(multi):
        sub = parcel[key.isin(multi)]
        geoms.loc[multi] = sub.groupby(key[key.isin(multi)])["geometry"].apply(
            lambda s: collapse_geometries(list(s))).reindex(multi).values
    coll["geometry"] = geoms.reindex(coll.index).values
    coll.index.name = "dmp"
    coll = coll.reset_index()
    coll["dmp"] = coll["dmp"].where(~coll["dmp"].astype(str).str.startswith("__NULL__"), None)
    out = gpd.GeoDataFrame(coll, geometry="geometry", crs="EPSG:4326")
    log(f"dmp collapse: {len(parcel):,} -> {len(out):,} ({int((sizes > 1).sum()):,} multi-row groups)")
    return out


def owner_exempt(df: pd.DataFrame) -> pd.Series:
    own = (df["own1"].fillna("").astype(str) + " " + df["own2"].fillna("").astype(str)).str.upper()
    return own.str.contains(OWNER_EXEMPT_KW) & ~own.str.contains(OWNER_EXEMPT_NOT)


# ── build ─────────────────────────────────────────────────────────────────────
def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """City of Morgantown parcels (within the city boundary); county=True keeps all of
    Monongalia County (54061; no clip, owner-keyword exemptions, separate outputs)."""
    raw = fetch_parcels()
    raw = raw[raw.geometry.notnull() & ~raw.geometry.is_empty].copy()
    for c in ["aprland", "aprbldg"]:
        raw[c] = pd.to_numeric(raw[c], errors="coerce")
    for c in ["dmp", "parid", "own1", "own2", "PRC"]:
        raw[c] = raw[c].astype(object).where(raw[c].notna(), None)
    log(f"Rows with geometry: {len(raw):,} | aprland ${raw['aprland'].sum() / 1e9:,.3f}B, "
        f"aprbldg ${raw['aprbldg'].sum() / 1e9:,.3f}B")

    # ── land use ──────────────────────────────────────────────────────────────
    lu = load_landuse(raw)
    raw["LandUse"] = raw["parid"].map(lu)
    raw["landuse_source"] = np.where(raw["LandUse"].notna(), "wvias", None)
    if county:
        raw["geometry"] = raw["geometry"].apply(lambda g: g if g.is_valid else g.buffer(0))

    parcel = collapse_on_dmp(raw, county)
    parcel["PROPERTY_CATEGORY"] = parcel["LandUse"].apply(category_from_landuse)
    exempt = parcel["PROPERTY_CATEGORY"].str.contains("Exempt", na=False)

    missing = parcel["landuse_source"].isna()
    if missing.any():
        seed = published_seed()
        seeded = missing & parcel["parid"].isin(seed.index)
        parcel.loc[seeded, "PROPERTY_CATEGORY"] = parcel.loc[seeded, "parid"].map(seed)
        parcel.loc[seeded, "landuse_source"] = "published"
        rest = missing & ~seeded
        parcel.loc[rest, "PROPERTY_CATEGORY"] = np.where(
            parcel.loc[rest, "aprbldg"].fillna(0) <= 0, "Vacant Land", "Other")
        parcel.loc[rest, "landuse_source"] = "value"
        log(f"Land use fallback: {int(seeded.sum()):,} parcels from the published city parquet, "
            f"{int(rest.sum()):,} from values (aprbldg == 0 -> Vacant Land, else Other)")
    by_owner = owner_exempt(parcel)
    if not county:   # city fidelity: owner keywords only where the notebook's LandUse is unknown
        by_owner &= parcel["landuse_source"].eq("value")
    log(f"Exempt: {int(exempt.sum()):,} by land use, {int((by_owner & ~exempt).sum()):,} more by owner")
    parcel["exemption_flag"] = (exempt | by_owner).astype(int)

    # ── city clip (notebook cell 4): valid geometries fully within the boundary ─
    if not county:
        city = fetch_boundary()
        valid = parcel.geometry.is_valid
        inside = valid & parcel.geometry.within(city)
        log(f"Within the Morgantown boundary: {int(inside.sum()):,} of {len(parcel):,} "
            f"({int((~valid).sum()):,} invalid geometries dropped)")
        parcel = parcel[inside].copy()

    log(f"Dropping {int(parcel['exemption_flag'].sum()):,} exempt parcels")
    ex = parcel[parcel["exemption_flag"] == 0].copy()

    # ── canonical fields (notebook cell 4) ────────────────────────────────────
    ex["property_land_use_category"] = ex["PROPERTY_CATEGORY"]
    cat = ex["PROPERTY_CATEGORY"].astype(str)
    total = ex["aprbldg"] + ex["aprland"]
    under = (total > 0) & (ex["aprbldg"] < 0.5 * total)
    ex["property_land_use_refined"] = np.select(
        [cat.str.contains("Vacant"), cat.str.contains("Parking"), under],
        ["Vacant", "Parking Lot", "Underdeveloped"], default=None)
    ex["geometry"] = ex["geometry"].apply(lambda g: g if g is None or g.is_valid else g.buffer(0))
    ex["area_sqft"] = ex.to_crs(FEET_CRS).geometry.area
    ex["land_value"] = ex["aprland"]
    ex["improvement_value"] = ex["aprbldg"]
    ex["full_market_value"] = ex["aprland"] + ex["aprbldg"]
    pos = ex["area_sqft"] > 0
    for col in ["land_value", "improvement_value", "full_market_value"]:
        ex[f"{col}_per_sqft"] = np.where(pos, ex[col] / ex["area_sqft"].where(pos), 0)
    ex["land_area_acres"] = ex["area_sqft"] / SQFT_PER_ACRE
    ex["link"] = ex["PRC"]
    ex = add_improvement_ratio_fields(ex, land_col="land_value", improvement_col="improvement_value")
    utm_sqft = ex.to_crs(ex.estimate_utm_crs()).geometry.area * 10.7639104
    ex["likely_remnant"] = (utm_sqft < REMNANT_SQFT).astype("int8")

    # ── smoothed land value (notebook cell 5) ─────────────────────────────────
    ex["smooth_land_value_per_sqft"] = smooth_land_value_per_sqft(
        ex, land_value_col="land_value", area_sqft_col="area_sqft", distance_crs=FEET_CRS, k=10)
    ex["smooth_full_land_value"] = ex["smooth_land_value_per_sqft"] * ex["area_sqft"]

    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "smooth_full_land_value", "smooth_land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO", "IMPR_LAND_PCT",
               "IMPR_PCT_TOTAL", "area_sqft", "land_area_acres", "link", "parid", "landuse_source",
               "likely_remnant"]
    final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326").reset_index(drop=True)
    if write:
        stem = COUNTY_STEM if county else CITY_STEM
        out = DATA_DIR / f"{stem}.parquet"
        final.to_parquet(out, index=False)
        final.to_parquet(DATA_DIR / f"{stem}_{datetime.now():%Y_%m_%d}.parquet", index=False)
        log(f"SAVED {out} | rows {len(final):,}")
    log(f"rows: {len(final):,}")
    log(f"landuse_source: {final['landuse_source'].value_counts(dropna=False).to_dict()}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"land ${final['current_full_land_value'].sum() / 1e9:,.3f}B | improvement "
        f"${final['improvement_value'].sum() / 1e9:,.3f}B | market ${final['full_market_value'].sum() / 1e9:,.3f}B")
    log("DONE")
    return final


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the Morgantown, WV canonical parcel parquet.")
    ap.add_argument("--county", action="store_true",
                    help=f"All of Monongalia County (54061), no city clip; writes {COUNTY_STEM}.")
    args = ap.parse_args()
    build(county=args.county)


if __name__ == "__main__":
    main()
