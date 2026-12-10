#!/usr/bin/env python3
"""
Build the City of South Bend, IN canonical parcel parquet, or all of St. Joseph County (18141).

No build code existed for South Bend (only the published southbend-in-parcels.parquet); this script
is new. St. Joseph County's parcel layer, served by the City of South Bend GIS, carries the
Auditor's assessed values for every parcel in the county, so it is fully automated.

Source (public, no token):
- Parcels_County: https://gis.southbendin.gov/arcgis/rest/services/LandRecords/Parcels_County/MapServer/0
  (~120k rows countywide, native EPSG:2244 Indiana East ftUS, maxRecordCount 1000).
  Fields used: PARCELID, PARCELSTAT (state parcel number 71-..), TAXDIST, CLASSCODE (DLGF property
  class), PROPTYPE (class description), REALLANDVA, REALIMPROV, TaxInfoURL.

Value semantics: Indiana assesses real property at 100% of market value-in-use, so
  land = REALLANDVA (land AV), improvement = REALIMPROV (improvement AV),
  full_market_value = land + improvement.
The layer's TLLDIMPROV (looks like the homestead / 1%-cap improvement AV) is not carried; the
canonical TLLDIMPROV column is the derived land + improvement total, as in every run_*.py.

Exempt: Indiana property classes 600-699 are exempt (government, religious, charitable,
educational...). They are dropped, together with any parcel whose land AND improvement AV are
both 0 (no assessment: road/rail right-of-way, unassessed splits). exemption_flag is kept at 0
on the surviving rows, per the canonical contract.

City mode = TAXDIST is a City of South Bend taxing district ("South Bend - <township>" or
"SB <township>"): the city levy, which IS the city clip (the published file was clipped the same
way). County mode = where 1=1, separate cache, no clip (build_county clips and tags).

Multi-part parcels: ~860 parcels are drawn as several polygons (split by roads/streams), each
repeating the full values; they are merged into one row per PARCELID.

Deviations from the published southbend-in-parcels.parquet (checked 2026-12-10, county run's
TIGER South Bend part vs published: rows +0.9%, land +1.3%, improvement -17%, market -15%):
- The published file kept 2,581 class-6xx rows (Government/Religious/Charitable/Other Exempt;
  land $69M, improvement $738M), 1,457 of them with $0 AV; they are dropped here.
- Value vintage: the live layer (PAYYEAR 2028) differs from the published values on matched
  parcels: single-family median land x1.40, improvement x0.84, total x0.87.
- ~3,500 parcels here are not in the published file (1,469 vacant lots, 1,214 condominium unit
  polygons, ...); published stacked/multi-part rows (~520) collapse onto one parcel here.

Outputs:
- city:  data/jurisidictions/data/southbend/southbend-in-parcels.parquet (+ _YYYY_MM_DD)
- county: data/jurisidictions/data/southbend/southbend-in-county-parcels.parquet (+ _YYYY_MM_DD)
"""
from __future__ import annotations

import argparse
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

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "southbend"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "southbend-in-geometry.parquet"
COUNTY_GEOM_CACHE = DATA_DIR / "southbend-in-county-geometry.parquet"
CITY_STEM = "southbend-in-parcels"
COUNTY_STEM = "southbend-in-county-parcels"

PARCELS_URL = ("https://gis.southbendin.gov/arcgis/rest/services/LandRecords/"
               "Parcels_County/MapServer/0/query")
OUT_FIELDS = ("OBJECTID,PARCELID,PARCELSTAT,TAXTYPE,TAXDIST,CLASSCODE,PROPTYPE,PROP_CITY,"
              "REALLANDVA,REALIMPROV,ACREAGE,TaxInfoURL")
# City of South Bend taxing districts ("South Bend - Portage", "SB Clay", ...).
CITY_WHERE = "(TAXDIST LIKE 'South Bend%' OR TAXDIST LIKE 'SB %')"
HEADERS = {"User-Agent": "civicmapper-etl/1.0",
           "Accept": "application/json, text/plain, */*"}
PAGE = 1000   # layer maxRecordCount
SQFT_PER_ACRE = 43560.0
LINK = "https://lowtaxinfo.com/sjcounty?parcelNumber="


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def request_json(params: dict, *, timeout: int = 300, attempts: int = 6) -> dict:
    """GET with retries and backoff; ArcGIS overload comes back as HTTP 200 + {"error": ...}."""
    for attempt in range(1, attempts + 1):
        try:
            r = requests.get(PARCELS_URL, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()
            body = r.json()
            if "error" in body:
                raise RuntimeError(f"ArcGIS error: {str(body['error'])[:200]}")
            return body
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError,
                ValueError, RuntimeError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if attempt == attempts or (status is not None and status < 500):
                raise
            wait = 10 * attempt
            log(f"  request failed ({type(exc).__name__}: {exc}); retry {attempt}/{attempts - 1} in {wait}s")
            time.sleep(wait)
    raise RuntimeError("unreachable")


# ── fetch ─────────────────────────────────────────────────────────────────────
def fetch_parcels(county: bool = False) -> gpd.GeoDataFrame:
    """City mode: South Bend taxing districts. County mode: every St. Joseph County parcel.
    Paginated GeoJSON ordered by OBJECTID, parsed with from_features (GDAL 3.12 chokes on
    exceededTransferLimit), cached per mode."""
    cache = COUNTY_GEOM_CACHE if county else GEOM_CACHE
    where = "1=1" if county else CITY_WHERE
    if cache.exists():
        log(f"Using cached geometry: {cache.name}")
        return gpd.read_parquet(cache)
    total = request_json({"where": where, "returnCountOnly": "true", "f": "json"})["count"]
    log(f"Pulling {total:,} {'St. Joseph County' if county else 'City of South Bend'} parcels "
        f"(paginated GeoJSON)...")
    pages, off = [], 0
    while off < total:
        body = request_json({
            "where": where, "outFields": OUT_FIELDS, "returnGeometry": "true",
            "resultOffset": off, "resultRecordCount": PAGE, "outSR": 4326,
            "orderByFields": "OBJECTID", "f": "geojson"})
        feats = body.get("features", [])
        if not feats:
            break
        pages.append(gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326"))
        off += len(feats)
        if off % 20000 < PAGE:
            log(f"  fetched {off:,}/{total:,}")
    geom = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs="EPSG:4326")
    if len(geom) != total:
        raise RuntimeError(f"Pulled {len(geom):,} rows but the layer reports {total:,}")
    if geom["OBJECTID"].duplicated().any():
        raise RuntimeError("Duplicate OBJECTIDs across pages (paging not stable)")
    geom.to_parquet(cache, index=False)
    log(f"  cached geometry -> {cache.name} ({len(geom):,} rows)")
    return geom


# ── categories (DLGF property class -> the published file's labels) ──────────
# Reverse-engineered from the published southbend-in-parcels.parquet (crosstab of its
# PROPERTY_CATEGORY against this layer's CLASSCODE, parcel by parcel); classes absent from the
# city follow the DLGF class groups. 6xx is categorised for logging only: those rows are dropped.
CLASS_CATEGORY = {
    **{c: "Agricultural" for c in range(101, 200)},
    100: "Vacant Land", 300: "Vacant Land", 309: "Vacant Land", 400: "Vacant Land",
    409: "Vacant Land", 500: "Vacant Land", 501: "Vacant Land", 502: "Vacant Land",
    503: "Vacant Land", 504: "Vacant Land",
    **{c: "Industrial" for c in range(310, 400)},
    345: "Office Commercial", 370: "Retail Commercial",
    401: "Small Multi-Family (2-19 units)", 402: "Large Multi-Family (20+ units)",
    403: "Large Multi-Family (20+ units)",
    410: "Food/Hospitality", 411: "Food/Hospitality", 430: "Food/Hospitality",
    431: "Food/Hospitality", 435: "Food/Hospitality", 439: "Food/Hospitality",
    412: "Health/Institutional", 441: "Health/Institutional",
    415: "Mobile/Manufactured Homes", 540: "Mobile/Manufactured Homes",
    **{c: "Retail Commercial" for c in range(420, 430)},
    450: "Retail Commercial", 451: "Retail Commercial",
    **{c: "Office Commercial" for c in range(442, 450)},
    455: "Other Commercial", 456: "Parking",
    480: "Industrial", 481: "Industrial", 482: "Industrial",
    **{c: "Other Commercial" for c in range(490, 500)},
    510: "Single Family",
    511: "Single Family - Unplatted Small Acreage",
    512: "Single Family - Unplatted Medium Acreage",
    513: "Single Family - Unplatted Large Acreage", 514: "Single Family - Unplatted Large Acreage",
    515: "Single Family - Unplatted Large Acreage",
    **{c: "Small Multi-Family (2-19 units)" for c in range(520, 540)},
    550: "Condominium", 551: "Condominium", 552: "Condominium", 556: "Condominium",
    557: "Other Residential", 558: "Other Residential", 509: "Other Residential",
    599: "Other Residential",
    **{c: "Government" for c in range(600, 670)},
    622: "Other Exempt", 670: "Other Exempt", 680: "Charitable",
    685: "Religious", 686: "Religious", 690: "Religious", 699: "Other Exempt",
    **{c: "Utility/Infrastructure" for c in range(800, 900)},
}
# Anything else (416 camp ground, 440 laundry, 452-454 service/car wash/auto, 460-467
# recreation, class 0 / blank) -> "Other", as in the published file.


def class_code(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.fillna("").astype(str).str.strip(), errors="coerce")


def dissolve_multipart(g: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """A parcel split by a road or stream is drawn as several polygons, each repeating the
    parcel's full values (~860 parcels countywide; summing them would double-count ~$150M land
    and ~$530M improvements). Merge each PARCELID's polygons into one row, values once."""
    key = g["PARCELID"].fillna("").astype(str).str.strip()
    multi = key.duplicated(keep=False) & ~key.isin(["", "0"])
    if not multi.any():
        return g
    parts = g[multi].assign(_k=key[multi])
    geom = parts.groupby("_k").geometry.apply(lambda s: s.union_all())
    first = parts.drop_duplicates("_k").set_index("_k")
    first["geometry"] = geom
    merged = gpd.GeoDataFrame(first.reset_index(drop=True), geometry="geometry", crs=g.crs)
    log(f"Merged {int(multi.sum()):,} polygons of {len(merged):,} multi-part parcels")
    return gpd.GeoDataFrame(pd.concat([g[~multi], merged], ignore_index=True),
                            geometry="geometry", crs=g.crs)


def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """City of South Bend parcels (South Bend taxing districts); county=True pulls all of
    St. Joseph County (18141; no clip, separate cache). write=False returns without saving."""
    parcel = fetch_parcels(county=county)
    if parcel.crs is None:
        parcel = parcel.set_crs("EPSG:4326")
    elif parcel.crs.to_epsg() != 4326:
        parcel = parcel.to_crs("EPSG:4326")
    parcel = parcel[parcel.geometry.notnull() & ~parcel.geometry.is_empty].copy()
    log(f"Rows with geometry: {len(parcel):,}")
    parcel = dissolve_multipart(parcel)
    for c in ["REALLANDVA", "REALIMPROV"]:
        parcel[c] = pd.to_numeric(parcel[c], errors="coerce").fillna(0)
    parcel["land_value"] = parcel["REALLANDVA"]
    parcel["improvement_value"] = parcel["REALIMPROV"]
    parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]

    # ── category + exemption ──────────────────────────────────────────────────────
    cls = class_code(parcel["CLASSCODE"])
    parcel["property_land_use_category"] = cls.map(CLASS_CATEGORY).fillna("Other")
    exempt_class = cls.between(600, 699)
    no_value = parcel["full_market_value"] <= 0
    parcel["exemption_flag"] = (exempt_class | no_value).astype(int)
    log(f"Exempt: {int(exempt_class.sum()):,} class 6xx "
        f"(land ${parcel.loc[exempt_class, 'land_value'].sum() / 1e6:,.1f}M, "
        f"impr ${parcel.loc[exempt_class, 'improvement_value'].sum() / 1e6:,.1f}M) + "
        f"{int((no_value & ~exempt_class).sum()):,} other rows with no land or improvement AV")
    cat = parcel["property_land_use_category"]
    share = parcel["improvement_value"] / parcel["full_market_value"].replace(0, np.nan)
    # Published file's rule: improvements under 20% of total AV -> Underdeveloped.
    parcel["property_land_use_refined"] = np.select(
        [cat.eq("Vacant Land"), cat.eq("Parking"), share < 0.2],
        ["Vacant", "Parking Lot", "Underdeveloped"], default=None)

    ex = parcel[parcel["exemption_flag"] == 0].copy()
    log(f"After exempt filter -> {len(ex):,}")

    # ── area + per-sqft (geodesic; ACREAGE is the GIS polygon area too, per polygon) ──
    ex["geometry"] = ex["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
    ex["land_area_sqft"] = ex["geometry"].apply(gis_area_sqft)
    ex.loc[ex["land_area_sqft"] < 1, "land_area_sqft"] = np.nan
    ex["area_source"] = "gis"
    ex["land_area_acres"] = ex["land_area_sqft"] / SQFT_PER_ACRE
    ex["likely_remnant"] = (ex["land_area_sqft"] < 500).astype(int)
    den = ex["land_area_sqft"]
    ex["full_market_value_per_sqft"] = ex["full_market_value"] / den
    ex["land_value_per_sqft"] = ex["land_value"] / den
    ex["improvement_value_per_sqft"] = ex["improvement_value"] / den
    # The layer's own TLLDIMPROV (homestead-cap improvement AV) is not carried; the canonical
    # TLLDIMPROV is land + improvement.
    ex = ex.drop(columns=["TLLDIMPROV"], errors="ignore")
    ex = add_improvement_ratio_fields(ex, land_col="land_value", improvement_col="improvement_value")

    url = ex["TaxInfoURL"].fillna("").astype(str).str.strip()
    ex["link"] = np.where(url.str.startswith("http"), url,
                          LINK + ex["PARCELSTAT"].fillna("").astype(str).str.strip())
    ex["parcel_id"] = ex["PARCELSTAT"].fillna("").astype(str).str.strip()

    # ── export ────────────────────────────────────────────────────────────────────
    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "parcel_id", "land_area_acres",
               "area_source", "likely_remnant"]
    final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final = gpd.GeoDataFrame(final.reset_index(drop=True), geometry="geometry", crs="EPSG:4326")
    if write:
        stem = COUNTY_STEM if county else CITY_STEM
        out = DATA_DIR / f"{stem}.parquet"
        final.to_parquet(out, index=False)
        final.to_parquet(DATA_DIR / f"{stem}_{datetime.now().strftime('%Y_%m_%d')}.parquet", index=False)
        log(f"SAVED {out} | rows {len(final):,}")
    log(f"rows: {len(final):,}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"land ${final['current_full_land_value'].sum() / 1e9:,.3f}B | "
        f"improvement ${final['improvement_value'].sum() / 1e9:,.3f}B | "
        f"market ${final['full_market_value'].sum() / 1e9:,.3f}B | "
        f"acres {final['land_area_acres'].sum():,.0f}")
    log("DONE")
    return final


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the South Bend, IN canonical parcel parquet.")
    parser.add_argument("--county", action="store_true",
                        help=f"All of St. Joseph County (no city clip); writes {COUNTY_STEM}.")
    args = parser.parse_args()
    build(county=args.county)


if __name__ == "__main__":
    main()
