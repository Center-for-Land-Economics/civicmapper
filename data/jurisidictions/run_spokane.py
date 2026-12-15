#!/usr/bin/env python3
"""
Build the City of Spokane, WA canonical parcel parquet (ported from spokane.ipynb +
augment_spokane_regions.py).

Spokane is in Spokane County (FIPS 53063). Spokane County's hosted "Parcels" layer carries the
assessor's assessed (= market, WA assesses at 100%) value, land value, taxable amount, property-use
description and tax code area for every parcel in the county, so this is fully automated.

Sources (public, no token):
- Parcels: https://services1.arcgis.com/ozNll27nt9ZtPWOn/ArcGIS/rest/services/Parcels/FeatureServer/0
  (~215k rows countywide, native EPSG:3857). Fields used: PID_NUM, prop_use_desc, assessed_amt,
  taxable_amt, land_value, tax_code_area, Shape__Area.
- Neighborhoods (city-only auxiliary input, from augment_spokane_regions.py): City of Spokane
  https://services.arcgis.com/3PDwyTturHqnGCu0/arcgis/rest/services/Neighborhood/FeatureServer/6 (Name)

Pipeline (faithful to the notebook):
1. City mode: tax_code_area IN the 19 "Spokane General" levy codes (server-side WHERE; this IS the
   city clip — the levy is the City of Spokane's general levy). County mode: where 1=1.
2. prop_use_desc -> category via the notebook's exact-match table (unmatched -> "Other").
3. exemption_flag = taxable_amt <= 0 (the layer has no full_exmp column, so the notebook's
   fallback applied).
4. improvement = max(assessed_amt - land_value, 0); full market = assessed_amt.
5. Refined: "Vacant" in category -> Vacant, "Parking" -> Parking Lot, improvement < 50% of total
   -> Underdeveloped, else None.
6. Area = Shape__Area * 10.7639 (see USE_SHAPE_AREA below), 0 -> NaN; per-sqft rates.
7. link = SCOUT Summary.aspx?PID=<PID_NUM>.
8. neighborhood (augment_spokane_regions.py): parcel centroid within a City of Spokane neighborhood
   -> its Name, else "(None)". In county mode every parcel outside the city reads "(None)".

Deviations from the published parquet:
- Exempt parcels (taxable_amt <= 0) are DROPPED here, per the canonical-frame contract. The
  notebook only flagged them, so the published spokane-wa-parcels.parquet carries 3,976 rows with
  exemption_flag=1 (legacy_frames drops them on the county path anyway).
- augment_spokane_regions.py also writes viz/public/spokane-neighborhood-overlay.geojson; build()
  does not (run the augment script for that).

Known quirk kept for fidelity (USE_SHAPE_AREA):
- Shape__Area is in the layer's native Web Mercator m², which at Spokane's latitude (47.7 N)
  overstates true area by 1/cos^2(lat) ~= 2.21x. The notebook treated it as true m², so every
  published Spokane *_per_sqft rate is ~2.2x too LOW (verified: published implied area / UTM area
  median 2.207). Set USE_SHAPE_AREA = False to use geodesic area instead.

Outputs:
- city:   data/jurisidictions/data/spokane/spokane-wa-parcels.parquet (+ _YYYY_MM_DD)
- county: data/jurisidictions/data/spokane/spokane-wa-county-parcels.parquet (+ _YYYY_MM_DD)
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

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import add_improvement_ratio_fields, gis_area_sqft  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "spokane"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "spokane-wa-geometry.parquet"
# County mode (all of Spokane County, no levy filter) caches separately.
COUNTY_GEOM_CACHE = DATA_DIR / "spokane-wa-county-geometry.parquet"
NBHD_CACHE = DATA_DIR / "spokane-neighborhoods.geojson"

PARCELS_URL = ("https://services1.arcgis.com/ozNll27nt9ZtPWOn/ArcGIS/rest/services/"
               "Parcels/FeatureServer/0/query")
NBHD_URL = ("https://services.arcgis.com/3PDwyTturHqnGCu0/arcgis/rest/services/"
            "Neighborhood/FeatureServer/6/query")
OUT_FIELDS = "PID_NUM,prop_use_desc,assessed_amt,taxable_amt,land_value,tax_code_area,Shape__Area"
# Tax code areas carrying the "Spokane General" (City of Spokane) levy.
SPOKANE_GENERAL_TAX_CODES = [
    "0010", "0011", "0012", "0013", "0014", "0015", "0016", "0017",
    "0030", "0031", "0040", "0050", "0055", "0057", "0070", "0075", "0076",
    "0085", "0086",
]
WHERE = "tax_code_area IN (" + ",".join(f"'{c}'" for c in SPOKANE_GENERAL_TAX_CODES) + ")"
HEADERS = {"User-Agent": "civicmapper-etl/1.0",
           "Accept": "application/json, text/plain, */*"}
PAGE = 2000   # layer maxRecordCount
SQFT_PER_M2 = 10.7639
USE_SHAPE_AREA = True   # notebook fidelity; see module docstring (Web Mercator area, ~2.2x)
NONE = "(None)"
SCOUT = "https://cp.spokanecounty.org/SCOUT/propertyinformation/Summary.aspx?PID="

CATEGORY_MAPPING = {
    "Single Family": ["Single Unit"],
    "Small Multi-Family (2-4 units)": ["Two-to-Four Unit"],
    "Large Multi-Family (5+ units)": ["Five-Plus Unit"],
    "Other Residential": ["Other Residential", "Vacation Home"],
    "Mobile Home Park": ["Mobile Home Park"],
    "Vacant Land": ["Vacant Land"],
    "Agricultural": ["Cur - Use - Ag", "Agricultural Not Classified", "Agricultural"],
    "Retail/Service/Commercial": [
        "Retail - General Mrchds", "Retail - Other", "Retail - Hardware", "Retail - Food",
        "Retail - Eating", "Retail - Auto", "Retail - Furniture", "Service - Finance",
        "Service - Professional", "Service - Repair", "Service - Education",
        "Service - Governmental", "Service - Construction", "Service - Personal",
        "Service - Business", "Wholesale", "Hotel/Motel", "Hotel/Condo", "Inst Lodging",
        "Recreational", "Resort - Camping", "Public Assembly", "Churches", "Park", "Other Cultural",
    ],
    "Manufacturing/Industrial": [
        "Manf - Other", "Manf - Fabricated Material", "Manf - Petroleum", "Manf - Printed Material",
        "Manf - Stone/Glass", "Manf - Printing", "Manf - Instrumentation", "Manf - Leather",
        "Manf - Paper", "Manufacturing - Food", "Manufacturing - Lumber", "Mining", "Utilities",
        "Communication",
    ],
    "Transportation - Parking": ["Trans - Parking"],
    "Transportation/Other": ["Trans - Highway", "Trans - Railroad", "Trans - Aircraft",
                             "Trans - Motor", "Trans - Other"],
    "Designated Forest": ["Designated Forest Lnd"],
    "Water Areas": ["Water Area"],
    "Marijuana": ["Marijuana Growing"],
    "Current Use Open": ["Cur - Use - Open"],
}
DESC_TO_CATEGORY = {d: cat for cat, descs in CATEGORY_MAPPING.items() for d in descs}


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def categorize(prop_use_desc) -> str:
    return DESC_TO_CATEGORY.get(prop_use_desc, "Other")


# ── fetch ─────────────────────────────────────────────────────────────────────
def fetch_parcels(county: bool = False) -> gpd.GeoDataFrame:
    """City mode: the Spokane General levy tax code areas. County mode: every Spokane County
    parcel. Paginated GeoJSON ordered by OBJECTID, cached per mode."""
    cache = COUNTY_GEOM_CACHE if county else GEOM_CACHE
    where = "1=1" if county else WHERE
    if cache.exists():
        log(f"Using cached geometry: {cache.name}")
        return gpd.read_parquet(cache)
    total = requests.get(PARCELS_URL, params={"where": where, "returnCountOnly": "true",
                         "f": "json"}, headers=HEADERS, timeout=120).json()["count"]
    log(f"Pulling {total:,} {'Spokane County' if county else 'City of Spokane'} parcels "
        f"(paginated GeoJSON)...")
    pages, off = [], 0
    while off < total:
        gdf = None
        for attempt in range(6):
            try:
                r = requests.get(PARCELS_URL, params={
                    "where": where, "outFields": OUT_FIELDS, "returnGeometry": "true",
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


def fetch_neighborhoods() -> gpd.GeoDataFrame:
    """City of Spokane official neighborhoods (29), as in augment_spokane_regions.py."""
    if not NBHD_CACHE.exists():
        r = requests.get(NBHD_URL, params={"where": "1=1", "outFields": "Name",
                                           "returnGeometry": "true", "outSR": 4326, "f": "geojson"},
                         headers=HEADERS, timeout=120)
        r.raise_for_status()
        NBHD_CACHE.write_bytes(r.content)
    g = gpd.read_file(NBHD_CACHE)
    g = g.set_crs("EPSG:4326") if g.crs is None else g.to_crs("EPSG:4326")
    g = g[g.geometry.notnull()].rename(columns={"Name": "name"})
    g["name"] = g["name"].map(lambda v: str(v).strip() if v is not None else v)
    inv = ~g.geometry.is_valid
    if inv.any():
        g.loc[inv, "geometry"] = g.loc[inv, "geometry"].buffer(0)
    return g[g.geometry.notnull() & ~g.geometry.is_empty][["name", "geometry"]].copy()


def tag_neighborhoods(parcel: gpd.GeoDataFrame) -> pd.Series:
    nbhd = fetch_neighborhoods()
    cent = parcel.geometry.to_crs(3857).centroid.to_crs(4326)
    pts = gpd.GeoDataFrame({"_row": range(len(parcel))}, geometry=cent.values, crs="EPSG:4326")
    tagged = gpd.sjoin(pts, nbhd, how="left", predicate="within")
    tagged = tagged[~tagged.index.duplicated(keep="first")]
    vals = tagged["name"].reindex(range(len(parcel)))
    return pd.Series(vals.map(lambda v: str(v) if pd.notna(v) else NONE).values, index=parcel.index)


def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """City of Spokane parcels (Spokane General levy tax code areas); county=True pulls all of
    Spokane County (53063; no levy filter, separate cache). write=False returns without saving."""
    parcel = fetch_parcels(county=county)
    if parcel.crs is None:
        parcel = parcel.set_crs("EPSG:4326")
    elif parcel.crs.to_epsg() != 4326:
        parcel = parcel.to_crs("EPSG:4326")
    parcel = parcel[parcel.geometry.notnull() & ~parcel.geometry.is_empty].copy()
    log(f"Rows with geometry: {len(parcel):,}")
    for c in ["assessed_amt", "taxable_amt", "land_value", "Shape__Area"]:
        parcel[c] = pd.to_numeric(parcel[c], errors="coerce")

    # ── category + exemption (notebook cells 4-5) ─────────────────────────────────
    parcel["PROPERTY_CATEGORY"] = parcel["prop_use_desc"].apply(categorize)
    parcel["exemption_flag"] = (parcel["taxable_amt"] <= 0).astype(int)
    parcel["improvement_value"] = (parcel["assessed_amt"] - parcel["land_value"]).clip(lower=0)
    parcel["property_land_use_category"] = parcel["PROPERTY_CATEGORY"]
    cat = parcel["PROPERTY_CATEGORY"].astype(str)
    under = parcel["improvement_value"] < 0.5 * (parcel["land_value"] + parcel["improvement_value"])
    parcel["property_land_use_refined"] = np.select(
        [cat.str.contains("Vacant"), cat.str.contains("Parking"), under],
        ["Vacant", "Parking Lot", "Underdeveloped"], default=None)

    # ── area + per-sqft ───────────────────────────────────────────────────────────
    # County mode always uses geodesic area: the Web Mercator quirk stays only for city fidelity.
    if USE_SHAPE_AREA and not county:
        parcel["area_sqft"] = parcel["Shape__Area"] * SQFT_PER_M2
    else:
        parcel["area_sqft"] = parcel.geometry.apply(gis_area_sqft)
    parcel["area_sqft"] = parcel["area_sqft"].replace(0, np.nan)
    parcel["full_market_value"] = parcel["assessed_amt"]
    parcel["full_market_value_per_sqft"] = parcel["full_market_value"] / parcel["area_sqft"]
    parcel["land_value_per_sqft"] = parcel["land_value"] / parcel["area_sqft"]
    parcel["improvement_value_per_sqft"] = parcel["improvement_value"] / parcel["area_sqft"]
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value",
                                          improvement_col="improvement_value")
    parcel["link"] = SCOUT + parcel["PID_NUM"].astype(str)

    # ── neighborhood tag (augment_spokane_regions.py) ─────────────────────────────
    parcel["neighborhood"] = tag_neighborhoods(parcel)
    log(f"neighborhood: {int((parcel['neighborhood'] != NONE).sum()):,} tagged, "
        f"{int((parcel['neighborhood'] == NONE).sum()):,} -> {NONE}")

    # ── drop exempt ───────────────────────────────────────────────────────────────
    log(f"Dropping {int(parcel['exemption_flag'].sum()):,} exempt (taxable_amt <= 0) parcels")
    ex = parcel[parcel["exemption_flag"] == 0].copy()

    # ── export ────────────────────────────────────────────────────────────────────
    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "neighborhood"]
    final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final["geometry"] = final["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326")
    if write:
        stem = "spokane-wa-county-parcels" if county else "spokane-wa-parcels"
        out = DATA_DIR / f"{stem}.parquet"
        final.to_parquet(out, index=False)
        final.to_parquet(DATA_DIR / f"{stem}_{datetime.now().strftime('%Y_%m_%d')}.parquet", index=False)
        log(f"SAVED {out} | rows {len(final):,}")
    log(f"rows: {len(final):,}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"land value total: ${final['current_full_land_value'].sum() / 1e9:,.2f}B")
    log("DONE")
    return final


if __name__ == "__main__":
    build()
