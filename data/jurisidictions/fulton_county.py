#!/usr/bin/env python3
"""Fulton County, GA (FIPS 13121) canonical parcels for the ``atlantametro`` bake.

County-first (docs/county-primitive.md): Atlanta is a view over this county bake. Atlanta also
extends into DeKalb County, but DeKalb's public IASWorld layer currently publishes total value
while its LNDVALUE field is empty. Until a public land/building split is available, the Atlanta
view is intentionally partial rather than deriving a fictional split.

SOURCE (public, no token): Fulton County's live basemap parcel layer (layer 105), which carries
the fields omitted from the lighter OpenData layer: 2027 appraised land and improvement values,
land use, class, exemption code, acreage, address and geometry.

  https://gismaps.fultoncountyga.gov/arcgispub/rest/services/
      Basemap/FultonStreetBaseMap/MapServer/105

Fulton publishes full appraised (fair-market) values in LandAppr and ImprAppr; the 40% Georgia
assessment fields are deliberately not used. Owner and mailing fields are not requested.

GRAIN: ParcelID and FeatureID are unit-level records. Condominium units have distinct ids and
per-unit values but often repeat an identical polygon. Condo-like land-use codes are grouped by
an exact-geometry digest; values are summed and the footprint is retained once. All other rows
remain one record per ParcelID. E-prefixed ClassCode records and residential/condo common areas
are excluded.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely import make_valid

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "fulton"
GEOM_CACHE = DATA_DIR / "fulton-ga-parcels-2027.parquet"
CHUNK_DIR = DATA_DIR / "gis_chunks"
LAYER = ("https://gismaps.fultoncountyga.gov/arcgispub/rest/services/"
         "Basemap/FultonStreetBaseMap/MapServer/105")
FIELDS = ("OBJECTID,ParcelID,TaxYear,Address,TaxDist,TotAppr,LandAppr,ImprAppr,"
          "LUCode,ClassCode,ExCode,LivUnits,LandAcres,NbrHood,Subdiv,FeatureID")
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json, */*"}
CHUNK = 2000
SQFT_PER_ACRE = 43560.0
UTM = "EPSG:32616"

COMMON_AREA_CODES = {"111", "166", "188"}
CONDO_CODES = {"106", "110", "208", "355", "356"}


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def _request(params, *, timeout=300):
    for attempt in range(6):
        try:
            response = requests.post(f"{LAYER}/query", data=params, headers=HEADERS,
                                     timeout=timeout)
            response.raise_for_status()
            body = response.json()
            if "error" in body:
                raise RuntimeError(str(body["error"])[:300])
            return response, body
        except Exception as exc:  # noqa: BLE001
            log(f"  retry {attempt + 1}: {type(exc).__name__}: {str(exc)[:200]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("Fulton parcel query failed")


def fetch() -> gpd.GeoDataFrame:
    """Pull the whole layer by OBJECTID chunks, with resumable GeoJSON chunk files."""
    if GEOM_CACHE.exists():
        log(f"Using cached Fulton parcel pull: {GEOM_CACHE.name}")
        return gpd.read_parquet(GEOM_CACHE)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CHUNK_DIR.mkdir(parents=True, exist_ok=True)
    _, body = _request({"where": "1=1", "returnIdsOnly": "true", "f": "json"})
    ids = sorted(body["objectIds"])
    chunks = [ids[i:i + CHUNK] for i in range(0, len(ids), CHUNK)]
    log(f"Pulling {len(ids):,} Fulton parcels in {len(chunks):,} chunks...")

    def one(item):
        number, object_ids = item
        out = CHUNK_DIR / f"c{number:04d}.geojson"
        if out.exists():
            return out
        response, body = _request({
            "objectIds": ",".join(map(str, object_ids)), "outFields": FIELDS,
            "returnGeometry": "true", "outSR": 4326, "f": "geojson",
        })
        features = body.get("features", [])
        if len(features) != len(object_ids):
            raise RuntimeError(f"chunk {number}: {len(features)} of {len(object_ids)} rows")
        out.write_bytes(response.content)
        if number % 25 == 0:
            log(f"  chunk {number}/{len(chunks)}")
        return out

    with ThreadPoolExecutor(6) as executor:
        paths = list(executor.map(one, enumerate(chunks)))
    pages = [gpd.read_file(path) for path in paths]
    raw = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs="EPSG:4326")
    assert len(raw) == len(ids), f"pulled {len(raw):,} of {len(ids):,} rows"
    raw.to_parquet(GEOM_CACHE, index=False)
    for path in paths:
        path.unlink()
    CHUNK_DIR.rmdir()
    log(f"  cached -> {GEOM_CACHE.name} ({len(raw):,} rows)")
    return raw


def categorize(code, building_value=0) -> str:
    """Map the assessor's published land-use codes to CivicMapper's vocabulary."""
    code = str(code or "").strip().upper()
    if code in COMMON_AREA_CODES:
        return "Common Area"
    if code in {"100", "200", "300", "400", "700", "800"}:
        return "Vacant Land"
    if code in {"106", "110", "208"}:
        return "Condominium"
    if code == "107":
        return "Townhome"
    if code in {"105", "206"}:
        return "Mixed Use"
    if code in {"102", "103", "104"} or code.startswith("2"):
        if code in {"250", "251", "252", "253", "254", "255", "257"}:
            return "Hotel"
        return "Multifamily"
    if code in {"112", "113"} or code.startswith("5"):
        return "Agricultural / Rural"
    if code in {"338"}:
        return "Parking Garage"
    if code in {"339"}:
        return "Parking Lot"
    if code in {"355", "356"}:
        return "Commercial Condominium"
    if code.startswith("4"):
        return "Industrial"
    if code.startswith("7"):
        return "Utility"
    if code.startswith("6"):
        return "Institutional"
    if code.startswith("3") or code.startswith("8") or code == "999":
        return "Commercial"
    if code.startswith("1"):
        return "Single Family" if float(building_value or 0) > 0 else "Vacant Land"
    return "Other"


def _shape_digest(geometry) -> str:
    return hashlib.blake2b(geometry.wkb, digest_size=16).hexdigest()


def _merge_condos(parcel: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Sum per-unit values for condo records that repeat an exact footprint."""
    is_condo = parcel["LUCode"].fillna("").astype(str).str.upper().isin(CONDO_CODES)
    other = parcel[~is_condo].copy()
    condo = parcel[is_condo].copy()
    if condo.empty:
        other["condo_units"] = np.nan
        return other
    condo["_shape"] = condo.geometry.apply(_shape_digest)
    grouped = condo.groupby("_shape", sort=False, dropna=False)
    merged = grouped.first().reset_index(drop=True)
    for column in ("LandAppr", "ImprAppr", "TotAppr"):
        merged[column] = grouped[column].sum(min_count=1).to_numpy()
    merged["condo_units"] = grouped.size().to_numpy()
    other["condo_units"] = np.nan
    return gpd.GeoDataFrame(pd.concat([other, merged], ignore_index=True),
                            geometry="geometry", crs=parcel.crs)


def transform(raw: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Convert a Fulton layer pull to the finished-frame county contract."""
    from parcel_calculations import add_improvement_ratio_fields, classify_property_refined, gis_area_sqft
    from publish_guard import strip_pii

    parcel = raw.copy()
    for column in ("LandAppr", "ImprAppr", "TotAppr", "LandAcres", "LivUnits", "TaxYear"):
        parcel[column] = pd.to_numeric(parcel[column], errors="coerce")
    parcel = parcel[parcel.geometry.notna() & ~parcel.geometry.is_empty].copy()
    bad = ~parcel.geometry.is_valid
    parcel.loc[bad, "geometry"] = parcel.loc[bad, "geometry"].apply(make_valid)
    assert not parcel["ParcelID"].duplicated().any(), "duplicate ParcelID before condo merge"
    log(f"Fulton GIS rows: {len(parcel):,} ({int(bad.sum()):,} geometries repaired)")

    class_code = parcel["ClassCode"].fillna("").astype(str).str.upper()
    land_use = parcel["LUCode"].fillna("").astype(str).str.upper()
    exempt = class_code.str.startswith("E") | land_use.isin(COMMON_AREA_CODES)
    parcel["exemption_flag"] = exempt.astype(int)
    log(f"Exempt/common-area rows dropped: {int(exempt.sum()):,}")
    parcel = parcel[~exempt].copy()
    parcel = _merge_condos(parcel)

    parcel["land_value"] = parcel["LandAppr"].fillna(0).clip(lower=0)
    parcel["improvement_value"] = parcel["ImprAppr"].fillna(0).clip(lower=0)
    parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]
    no_value = parcel["full_market_value"].le(0)
    log(f"Taxable rows with no appraised value dropped: {int(no_value.sum()):,}")
    parcel = parcel[~no_value].copy()

    parcel["property_land_use_category"] = [categorize(code, building) for code, building in
        zip(parcel["LUCode"], parcel["improvement_value"])]
    parcel = parcel[~parcel["property_land_use_category"].eq("Utility")].copy()
    parcel["geom_area_sqft"] = parcel.geometry.apply(gis_area_sqft)
    parcel.loc[parcel["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    parcel["land_area_sqft"] = parcel["geom_area_sqft"]
    parcel["land_area_acres"] = parcel["land_area_sqft"] / SQFT_PER_ACRE
    parcel["area_source"] = "gis"
    source_area = parcel["LandAcres"] * SQFT_PER_ACRE
    ratio = source_area / parcel["geom_area_sqft"]
    wrong_shape = (ratio >= 20) & source_area.gt(0)
    parcel["likely_remnant"] = ((parcel["land_area_sqft"].fillna(0) < 500) | wrong_shape).astype(int)
    parcel["bld_ar"] = 0
    parcel["property_land_use_refined"] = classify_property_refined(
        parcel, fetch_footprints=False, exclude_state_class_prefixes=(),
        exclude_categories=("Utility", "Agricultural / Rural", "Institutional",
                            "Condominium", "Commercial Condominium"))

    denominator = parcel["land_area_sqft"].replace(0, np.nan)
    parcel["full_market_value_per_sqft"] = parcel["full_market_value"] / denominator
    parcel["land_value_per_sqft"] = parcel["land_value"] / denominator
    parcel["improvement_value_per_sqft"] = parcel["improvement_value"] / denominator
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value",
                                          improvement_col="improvement_value")
    search = ("https://qpublic.schneidercorp.com/Application.aspx?App=FultonCountyGA&"
              "Layer=Parcels&PageType=Search&KeyValue=")
    parcel["link"] = parcel["ParcelID"].astype(str).map(lambda value: search + quote(value))
    parcel["parcel_id"] = parcel["ParcelID"].astype(str).str.strip()
    parcel["address"] = parcel["Address"].fillna("").astype(str).str.strip()
    parcel["exemption_flag"] = 0

    columns = ["geometry", "parcel_id", "exemption_flag", "property_land_use_category",
               "property_land_use_refined", "full_market_value", "full_market_value_per_sqft",
               "land_value", "land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
               "likely_remnant", "address", "condo_units"]
    final = gpd.GeoDataFrame(parcel[columns].rename(
        columns={"land_value": "current_full_land_value"}), geometry="geometry", crs="EPSG:4326")
    final = strip_pii(final, log=log)
    assert not final["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    return final


def build(write: bool = False) -> gpd.GeoDataFrame:
    final = transform(fetch())
    log(f"Parcels: {len(final):,}; land ${final['current_full_land_value'].sum() / 1e9:,.2f}B, "
        f"improvements ${final['improvement_value'].sum() / 1e9:,.2f}B")
    log(f"Category: {final['property_land_use_category'].value_counts().to_dict()}")
    if write:
        out = DATA_DIR / "fulton-ga-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


if __name__ == "__main__":
    build(write=True)
