#!/usr/bin/env python3
"""
Build the City of Cincinnati, OH canonical parcel parquet (ported from cincinnati.ipynb).

Cincinnati is in Hamilton County (FIPS 39061). CAGIS (Cincinnati Area GIS) publishes the Hamilton
County Auditor's countywide parcel polygons with the auditor's market land / improvement value and
the 3-digit Ohio land-use CLASS code, so this is fully automated.

Source (CAGIS AGOL org JyZag7oO4NteHGiq, public, no token):
- Parcels: https://services.arcgis.com/JyZag7oO4NteHGiq/ArcGIS/rest/services/Parcel_Polygons/FeatureServer/0
  ("Hamilton County Parcel Polygons", ~420k rows countywide incl. one row per condo unit).
  The notebook pulled CAGIS_Open_Data/FeatureServer/12 (same layer name/fields); that service no
  longer exists ("Invalid URL"), Parcel_Polygons is its current home.
  Fields used: AUDPCLID, GRPPCLID, BOOK, PAGE, PARCEL, CLASS, MKTLND, MKTIMP. Owner fields are not
  requested.
- City boundary: .../Open_Data_Feature_Collection/FeatureServer/28 (Cincinnati_City_Boundary,
  79.7 sq mi). The notebook used osmnx.geocode_to_gdf("Cincinnati, Ohio, USA") (Nominatim), which
  is not reachable here; the CAGIS boundary is the authoritative equivalent.

Pipeline (faithful to the notebook):
1. City mode: pull parcels intersecting the city boundary's envelope, keep VALID geometries that
   lie fully WITHIN the boundary (notebook cell 6: invalid geometries are dropped, edge-crossing
   parcels are dropped). County mode: whole county, no clip; invalid geometries are repaired.
2. parcel_link = https://wedge.hcauditor.org/view/re/<AUDPCLID>/2025/summary (also `link`).
3. Collapse on GRPPCLID (condo units / multi-part parcels): every ALL-CAPS numeric column is
   SUMMED (MKTLND, MKTIMP — and CLASS, see note), others take first, geometries unioned.
4. CLASS -> PROPERTY_CATEGORY via the notebook's code table; "Publicly Owned" (CLASS 600-699:
   government, schools, churches, charities — Ohio's exempt classes) is DROPPED. That is the only
   exemption rule the notebook has (no owner keywords), so county mode uses it unchanged.
5. land = MKTLND, improvement = MKTIMP, full market = land + improvement (the notebook looked for a
   MARKET_TOTAL_VALUE column that the layer does not have, so it always fell back to the sum).
6. Refined: "Vacant" in category -> Vacant, "Parking" in category -> Parking Lot, improvement <
   50% of total -> Underdeveloped, else None.
7. Area = geodesic area of exterior rings (holes ignored, as in the notebook); <1 sqft -> NaN.
8. likely_remnant (not in the notebook; added later by data/scripts/flag_remnants.py) =
   UTM area < 500 sqft.

Known quirks kept for fidelity:
- CLASS is an Integer column, so the GRPPCLID sum ADDS the class codes of a condo group's units
  (e.g. 10 x 550 = 5500), which falls through every bucket to "Other". This is why ~15k published
  Cincinnati parcels are "Other". 5 rows with NULL GRPPCLID collapse into one (dropna=False).
- The published parquet's category vocabulary ("Vacant", "Parking Lot" as categories, no
  "Residential Vacant"/"Commercial Vacant") and likely_remnant (only 1 row flagged, i.e. a
  --remnant-ppsf threshold) came from post-steps not in the notebook; not reproduced.

Outputs:
- city:   data/jurisidictions/data/cincinnati/cincinnati-oh-parcels.parquet (+ _YYYY_MM_DD)
- county: data/jurisidictions/data/cincinnati/hamilton-oh-county-parcels.parquet (+ _YYYY_MM_DD)
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from pyproj import Geod
from shapely.geometry import MultiPolygon
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import add_improvement_ratio_fields  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "cincinnati"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "cincinnati-oh-geometry.parquet"
# County mode (all of Hamilton County, no envelope/clip) caches separately.
COUNTY_GEOM_CACHE = DATA_DIR / "hamilton-oh-county-geometry.parquet"
BOUNDARY_CACHE = DATA_DIR / "cincinnati-boundary.geojson"

CAGIS = "https://services.arcgis.com/JyZag7oO4NteHGiq/ArcGIS/rest/services"
PARCELS_URL = f"{CAGIS}/Parcel_Polygons/FeatureServer/0/query"
BOUNDARY_URL = f"{CAGIS}/Open_Data_Feature_Collection/FeatureServer/28/query"
OUT_FIELDS = "AUDPCLID,GRPPCLID,BOOK,PAGE,PARCEL,CLASS,MKTLND,MKTIMP"
HEADERS = {"User-Agent": "civicmapper-etl/1.0",
           "Accept": "application/json, text/plain, */*"}
PAGE = 2000   # layer maxRecordCount
LINK_YEAR = 2025
SQFT_PER_M2 = 10.763910416709722
REMNANT_SQFT = 500.0
geod = Geod(ellps="WGS84")


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


# ── fetch ─────────────────────────────────────────────────────────────────────
def fetch_boundary() -> gpd.GeoDataFrame:
    if not BOUNDARY_CACHE.exists():
        r = requests.get(BOUNDARY_URL, params={
            "where": "1=1", "outFields": "BND_NAME,SQMI", "returnGeometry": "true",
            "outSR": 4326, "f": "geojson"}, headers=HEADERS, timeout=120)
        r.raise_for_status()
        BOUNDARY_CACHE.write_bytes(r.content)
    b = gpd.read_file(BOUNDARY_CACHE).to_crs("EPSG:4326")
    if not len(b):
        raise RuntimeError("Cincinnati city boundary came back empty")
    return b


def fetch_parcels(county: bool = False, envelope=None) -> gpd.GeoDataFrame:
    """City mode: parcels intersecting `envelope` (minx,miny,maxx,maxy in 4326). County mode: every
    Hamilton County parcel. Paginated GeoJSON ordered by OBJECTID, cached per mode."""
    cache = COUNTY_GEOM_CACHE if county else GEOM_CACHE
    if cache.exists():
        log(f"Using cached geometry: {cache.name}")
        return gpd.read_parquet(cache)
    base = {"where": "1=1"}
    if not county:
        base.update({"geometry": ",".join(str(v) for v in envelope),
                     "geometryType": "esriGeometryEnvelope", "inSR": 4326,
                     "spatialRel": "esriSpatialRelIntersects"})
    total = requests.get(PARCELS_URL, params={**base, "returnCountOnly": "true", "f": "json"},
                         headers=HEADERS, timeout=120).json()["count"]
    log(f"Pulling {total:,} {'Hamilton County' if county else 'Cincinnati-envelope'} parcel rows "
        f"(paginated GeoJSON)...")
    pages, off = [], 0
    while off < total:
        gdf = None
        for attempt in range(6):
            try:
                r = requests.get(PARCELS_URL, params={
                    **base, "outFields": OUT_FIELDS, "returnGeometry": "true",
                    "resultOffset": off, "resultRecordCount": PAGE, "outSR": 4326,
                    "orderByFields": "OBJECTID", "f": "geojson"}, headers=HEADERS, timeout=300)
                r.raise_for_status()
                body = r.json()
                if "error" in body:   # ArcGIS overload = HTTP 200 + {"error": ...}
                    raise RuntimeError(str(body["error"])[:200])
                feats = body.get("features", [])
                gdf = (gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326")
                       if feats else gpd.GeoDataFrame(geometry=[], crs="EPSG:4326"))
                break
            except Exception as e:  # noqa: BLE001
                log(f"  retry {attempt + 1} @off {off}: {type(e).__name__}: {e}")
                time.sleep(5 * (attempt + 1))
        if gdf is None:
            raise RuntimeError(f"Parcel pull failed at offset {off}")
        if not len(gdf):
            break
        pages.append(gdf)
        off += len(gdf)
        if off % 20000 < PAGE:
            log(f"  fetched {off:,}/{total:,}")
    geom = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs="EPSG:4326")
    if len(geom) != total:
        raise RuntimeError(f"Pulled {len(geom):,} rows but the layer reports {total:,}")
    geom.to_parquet(cache, index=False)
    log(f"  cached geometry -> {cache.name} ({len(geom):,} rows)")
    return geom


# ── notebook helpers ──────────────────────────────────────────────────────────
def collapse_geoms(geoms):
    """Notebook cell 8: union touching/intersecting geometries; disjoint pieces -> MultiPolygon."""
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
    polygons = []
    for g in out:
        if g.geom_type == "MultiPolygon":
            polygons.extend(g.geoms)
        else:
            polygons.append(g)
    return MultiPolygon(polygons)


RESIDENTIAL = {'500', '501', '502', '503', '504', '505', '507', '508', '510', '517', '520', '530',
               '550', '551', '552', '553', '554', '555', '556', '558', '580', '561D', '569', '599'}
SINGLE_FAMILY = {'510'}
TWO_FAMILY = {'517'}
THREE_FAMILY = {'520'}
CONDO = {'530', '550', '551', '552', '553', '554', '555', '556', '558'}
MANUFACTURED_HOME = {'580', '561D'}
RES_LOW_INCOME = {'569'}
RES_VACANT = {'500', '501', '502', '503', '504', '505', '507'}
COMMERCIAL = {
    '400', '401', '402', '403', '404', '405', '406', '407', '410', '411', '412', '413', '415', '416',
    '417', '418', '419', '420', '421', '422', '424', '425', '427', '428', '429', '430', '431', '432',
    '433', '434', '435', '436', '439', '440', '441', '442', '444', '445', '447', '448', '449', '450',
    '452', '453', '454', '455', '456', '460', '461', '462', '463', '464', '465', '469', '470', '471',
    '480', '482', '488', '489', '490', '495', '498', '499'}
COMM_APT_4_19 = {'401'}
COMM_APT_20_39 = {'402'}
COMM_APT_40_UP = {'403'}
COMM_OFFICE = {'447', '448', '449', '431', '432', '445'}
COMM_RETAIL = {'420', '421', '422', '424', '425', '427', '428', '429', '404', '405', '406', '430',
               '433', '434'}
COMM_PARKING_GARAGE = {'455', '456'}
COMM_LOW_INCOME = {'469'}
COMM_VACANT = {'400'}
COMM_OTHER = {'499'}
INDUSTRIAL = {'300', '307', '310', '317', '320', '330', '340', '350', '351', '352', '360', '370',
              '380', '389', '390', '399'}
INDUSTRIAL_VACANT = {'300'}
WAREHOUSING = {'350', '351', '352'}
MANUFACTURING = {'310', '317', '320', '330', '340', '370'}
INDUSTRIAL_OTHER = {'380', '389', '390', '399'}
AG = {'100', '101', '102', '103', '104', '105', '106', '107', '108', '109', '110', '111', '112',
      '113', '114', '115', '116', '117', '120', '121', '122', '123', '124', '190', '199'}
AG_OTHER = {'190', '199'}
EXTRACTION = {'210', '220', '230', '240', '250', '260'}
EXTRACTION_OTHER = {'250', '260'}
PUBLICLY_OWNED = {'600', '610', '620', '630', '640', '645', '650', '660', '670', '680', '685', '690'}
ABATED = {'700', '710', '720', '730', '740', '750', '760'}
PUBLIC_UTIL = {'800', '810', '820', '830', '840', '850', '860', '870', '880', '881'}


def categorize(class_value) -> str:
    """Notebook cell 9: Hamilton County 3-digit CLASS -> category (verbatim logic)."""
    try:
        class_str = str(class_value).strip().upper()
        if class_str.endswith("D"):
            class_code = class_str
        else:
            class_code = str(int(float(class_value))).zfill(3)
    except Exception:  # noqa: BLE001
        class_code = str(class_value).strip().upper()

    steps = [
        (SINGLE_FAMILY, "Single Family"), (TWO_FAMILY, "Two Family"), (THREE_FAMILY, "Three Family"),
        (CONDO, "Condo/PUD"), (MANUFACTURED_HOME, "Manufactured Home"),
        (RES_LOW_INCOME, "Residential Low-Income Tax Credit"), (RES_VACANT, "Residential Vacant"),
    ]
    for codes, label in steps:
        if class_code in codes:
            return label
    if class_code in RESIDENTIAL or (class_code.endswith('D') and class_code.startswith('561')):
        return "Other Residential"
    steps = [
        (COMM_APT_4_19, "Multifamily (4-19 units)"), (COMM_APT_20_39, "Multifamily (20-39 units)"),
        (COMM_APT_40_UP, "Multifamily (40+ units)"), (COMM_LOW_INCOME, "Commercial Low-Income Tax Credit"),
        (COMM_OFFICE, "Commercial Office"), (COMM_RETAIL, "Commercial Retail"),
        (COMM_PARKING_GARAGE, "Parking Garage"), (COMM_VACANT, "Commercial Vacant"),
        (COMM_OTHER, "Other Commercial"), (COMMERCIAL, "Commercial"),
        (WAREHOUSING, "Industrial Warehouse"), (MANUFACTURING, "Manufacturing"),
        (INDUSTRIAL_VACANT, "Industrial Vacant"), (INDUSTRIAL_OTHER, "Other Industrial"),
        (INDUSTRIAL, "Industrial"), (AG_OTHER, "Other Agriculture"), (AG, "Agriculture"),
        (EXTRACTION_OTHER, "Other Extraction"), (EXTRACTION, "Extraction"),
        (PUBLICLY_OWNED, "Publicly Owned"), (ABATED, "Abated"), (PUBLIC_UTIL, "Public Utility"),
    ]
    for codes, label in steps:
        if class_code in codes:
            return label
    try:
        val = int("".join(c for c in class_code if c.isdigit()))
        for lo, label in ((100, "Agriculture"), (200, "Extraction"), (300, "Industrial"),
                          (400, "Commercial"), (500, "Residential"), (600, "Publicly Owned"),
                          (700, "Abated"), (800, "Public Utility")):
            if lo <= val <= lo + 99:
                return label
    except Exception:  # noqa: BLE001
        pass
    return "Other"


def geodesic_area_sqft(geom):
    """Notebook cell 11: geodesic area of exterior rings (holes not subtracted)."""
    if geom is None or geom.is_empty:
        return np.nan
    if geom.geom_type == "Polygon":
        lon, lat = geom.exterior.coords.xy
        area_m2, _ = geod.polygon_area_perimeter(lon, lat)
        return abs(area_m2) * SQFT_PER_M2
    if geom.geom_type == "MultiPolygon":
        return sum(geodesic_area_sqft(p) for p in geom.geoms)
    return np.nan


def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """City of Cincinnati parcels (CAGIS city-boundary clip); county=True pulls all of Hamilton
    County (39061; no envelope, no clip, separate cache). write=False returns without saving."""
    boundary = None if county else fetch_boundary()
    parcel = fetch_parcels(county=county,
                           envelope=None if county else boundary.total_bounds.tolist())
    if parcel.crs is None:
        parcel = parcel.set_crs("EPSG:4326")
    elif parcel.crs.to_epsg() != 4326:
        parcel = parcel.to_crs("EPSG:4326")
    log(f"Raw rows: {len(parcel):,}")
    for c in ["CLASS", "MKTLND", "MKTIMP"]:
        parcel[c] = pd.to_numeric(parcel[c], errors="coerce")

    # ── parcel link (notebook cell 2, built before the collapse) ───────────────────
    parcel["parcel_link"] = (f"https://wedge.hcauditor.org/view/re/"
                             + parcel["AUDPCLID"].astype(str) + f"/{LINK_YEAR}/summary")
    parcel["link"] = parcel["parcel_link"]

    # ── city clip (notebook cell 6): valid geometries fully within the boundary ────
    if county:
        n_bad = int((parcel.geometry.notnull() & ~parcel.geometry.is_valid).sum())
        parcel["geometry"] = parcel["geometry"].apply(
            lambda g: g if g is None or g.is_valid else g.buffer(0))
        parcel = parcel[parcel.geometry.notnull() & ~parcel.geometry.is_empty].copy()
        log(f"County mode: no city clip; repaired {n_bad:,} invalid geometries -> {len(parcel):,} rows")
    else:
        city = boundary.geometry.iloc[0]
        valid = parcel.geometry.notnull() & parcel.geometry.is_valid
        inside = valid & parcel.geometry.within(city)
        log(f"Invalid geometries dropped: {int((~valid).sum()):,}; "
            f"within the Cincinnati boundary: {int(inside.sum()):,} of {len(parcel):,}")
        parcel = parcel[inside].copy()

    # ── collapse on GRPPCLID (notebook cell 8): sum ALL-CAPS numerics, first others ──
    sum_cols = [c for c in parcel.columns
                if c.isupper() and pd.api.types.is_numeric_dtype(parcel[c])]
    if county:
        # County mode fixes two notebook quirks the city keeps for fidelity: CLASS is a code,
        # not a quantity (summing it sent every merged condo group to "Other"), and each NULL
        # GRPPCLID is its own parcel (one shared NULL group would union unrelated parcels).
        sum_cols = [c for c in sum_cols if c != "CLASS"]
    log(f"GRPPCLID collapse: summing {sum_cols}")
    first_cols = [c for c in parcel.columns if c not in ("geometry", "GRPPCLID") and c not in sum_cols]
    # NULL GRPPCLIDs form one group, as with the notebook's groupby(dropna=False).
    key = (parcel["GRPPCLID"].fillna("__NULL__" + parcel["AUDPCLID"].astype(str)) if county
           else parcel["GRPPCLID"].fillna("__NULL__"))
    g = parcel.groupby(key, sort=True)
    coll = pd.concat([g[sum_cols].sum(), g[first_cols].first()], axis=1)
    sizes = g.size()
    geoms = g["geometry"].first()   # singletons: collapse_geoms([g]) is g itself
    multi = sizes.index[sizes > 1]
    if len(multi):
        sub = parcel[key.isin(multi)]
        geoms.loc[multi] = sub.groupby(key[key.isin(multi)])["geometry"].apply(
            lambda s: collapse_geoms(list(s))).reindex(multi).values
    coll["geometry"] = geoms.reindex(coll.index).values
    coll.index.name = "GRPPCLID"
    coll = coll.reset_index()
    coll["GRPPCLID"] = coll["GRPPCLID"].replace("__NULL__", None)
    parcel = gpd.GeoDataFrame(coll, geometry="geometry", crs="EPSG:4326")
    log(f"After GRPPCLID collapse -> {len(parcel):,} ({int((sizes > 1).sum()):,} multi-row groups)")

    # ── categorize + drop publicly owned (notebook cells 9-10) ────────────────────
    parcel["PROPERTY_CATEGORY"] = parcel["CLASS"].apply(categorize)
    pub = parcel["PROPERTY_CATEGORY"].str.lower() == "publicly owned"
    log(f"Dropping {int(pub.sum()):,} 'Publicly Owned' (CLASS 6xx) parcels")
    ex = parcel[~pub].copy()
    ex["exemption_flag"] = 0

    # ── canonical fields (notebook cell 11) ───────────────────────────────────────
    ex["land_value"] = ex["MKTLND"]
    ex["improvement_value"] = ex["MKTIMP"]
    ex["property_land_use_category"] = ex["PROPERTY_CATEGORY"]
    cat = ex["PROPERTY_CATEGORY"].astype(str)
    under = ex["improvement_value"] < 0.5 * (ex["land_value"] + ex["improvement_value"])
    ex["property_land_use_refined"] = np.select(
        [cat.str.contains("Vacant"), cat.str.contains("Parking"), under],
        ["Vacant", "Parking Lot", "Underdeveloped"], default=None)

    ex["geometry"] = ex["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
    log("Computing geodesic areas...")
    ex["area_sqft"] = ex["geometry"].apply(geodesic_area_sqft)
    ex.loc[ex["area_sqft"] < 1, "area_sqft"] = np.nan

    ex["full_market_value"] = ex["land_value"] + ex["improvement_value"]
    ex["full_market_value_per_sqft"] = ex["full_market_value"] / ex["area_sqft"]
    ex["land_value_per_sqft"] = ex["land_value"] / ex["area_sqft"]
    ex["improvement_value_per_sqft"] = ex["improvement_value"] / ex["area_sqft"]
    ex = add_improvement_ratio_fields(ex, land_col="land_value", improvement_col="improvement_value")

    # likely_remnant: flag_remnants.py's default rule (UTM area < 500 sqft).
    utm_sqft = ex.to_crs(ex.estimate_utm_crs()).geometry.area * 10.7639104
    ex["likely_remnant"] = (utm_sqft < REMNANT_SQFT).astype("int8")

    # ── export ────────────────────────────────────────────────────────────────────
    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "parcel_link", "link", "likely_remnant"]
    for c in COLUMNS:
        if c not in ex.columns:
            ex[c] = np.nan
    final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final["geometry"] = final["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326")
    if write:
        stem = "hamilton-oh-county-parcels" if county else "cincinnati-oh-parcels"
        out = DATA_DIR / f"{stem}.parquet"
        final.to_parquet(out, index=False)
        final.to_parquet(DATA_DIR / f"{stem}_{datetime.now().strftime('%Y_%m_%d')}.parquet", index=False)
        log(f"SAVED {out} | rows {len(final):,}")
    log(f"rows: {len(final):,}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"likely_remnant: {int(final['likely_remnant'].sum()):,}")
    log(f"land value total: ${final['current_full_land_value'].sum() / 1e9:,.2f}B")
    log("DONE")
    return final


if __name__ == "__main__":
    build()
