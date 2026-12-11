#!/usr/bin/env python3
"""
Build the City of Rochester, NY canonical parcel parquet, or all of Monroe County (FIPS 36055).

New York assesses by city / town at each assessing unit's own level of assessment; values are
equalized to full market value as described in ny_rps.py (shared with run_syracuse.py).

City mode (default): the City of Rochester's own assessment roll as published by the city
(public, no token), the lineage of the shipped rochester parquet:
- Parcels: https://maps.cityofrochester.gov/server/rest/services/Open_Data/Tax_Parcels_Open_Data/FeatureServer/0
  (~64.7k rows; PARCELID = 20-char SBL, CLASSCD = NYS property class, CURRENT_LAND_VALUE /
  CURRENT_TOTAL_VALUE = current roll assessed values; CURRENT_TAXABLE_VALUE equals the total on
  every row, so it does not show exemptions).
- Exemptions: https://maps.cityofrochester.gov/arcgis/rest/services/App_PropertyInformation/Tax_Parcels/MapServer/8
  (TaxExemptions table, one row per parcel x exemption code, ~28k rows). The layer has no roll
  section, so "wholly exempt" (roll section 8) is reconstructed: a parcel carrying an exemption
  whose RPS code is below 40000 (government, IDA / COMIDA, public authority, housing authority,
  nonprofit religious / educational / charitable, cemetery ...; 4xxxx are the partial personal and
  business exemptions: STAR, veterans, seniors, 485-b ...) and whose amount is at least the
  parcel's total AV. Veterans' and STAR amounts apply to one levy each (county / town / school),
  so exemption amounts are never summed across codes.
- Rochester's own layer has no full-market value. Full value = AV / ny_rps.EQ_RATES['261400'].
  That rate is currently a CivicMapper estimate (0.80, from the city's own sales; derivation in
  ny_rps.EQ_RATES; rows carry equalization_source = civicmapper_sales_ratio_2026), because the
  ORPTS rate tables were not reachable. Replace it with the published ORPTS 2026 rate when known.
  Without a rate, city mode stops with an error; `--allow-unequalized` ships bare assessed values
  flagged value_equalized = 0 (not comparable with other jurisdictions; inspection only).
  Sales against the 2026 roll sit near 1.00 in early 2023 and fall to ~0.80 by mid-2025: the
  roll reflects roughly 2023 market levels.

County mode (build(county=True) / --county): every Monroe County parcel from the NYS GIS
Clearinghouse public tax-parcel layer (SWIS 26xxxx; ny_rps.fetch_nys_parcels), with ORPTS's
FULL_MARKET_VAL as market value and ROLL_SECTION 8 as the exempt test. No city clip:
build_county clips to the Census county and tags jurisdictions. The City of Rochester is
SWIS 261400 in that layer.

No per-parcel public detail page with a stable URL exists for either source (Rochester's
property-information app is an Experience Builder app without a parcel parameter), so `link`
is empty.

Outputs:
- city:   data/jurisidictions/data/rochester/rochester-ny-parcels.parquet (+ _YYYY_MM_DD)
- county: data/jurisidictions/data/rochester/monroe-ny-county-parcels.parquet (+ _YYYY_MM_DD)
  geometry caches: rochester-ny-geometry.parquet, monroe-ny-county-geometry.parquet
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ny_rps  # noqa: E402
from ny_rps import log, request_json, features_frame  # noqa: E402

DATA_DIR = HERE / "data" / "rochester"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "rochester-ny-geometry.parquet"
EXEMPT_CACHE = DATA_DIR / "rochester-ny-exemptions.parquet"
COUNTY_GEOM_CACHE = DATA_DIR / "monroe-ny-county-geometry.parquet"
COUNTY_STEM = "monroe-ny-county-parcels"
CITY_STEM = "rochester-ny-parcels"

ROC_SWIS = "261400"
MONROE_SWIS_PREFIX = "26"
PARCELS_URL = ("https://maps.cityofrochester.gov/server/rest/services/Open_Data/"
               "Tax_Parcels_Open_Data/FeatureServer/0/query")
EXEMPTIONS_URL = ("https://maps.cityofrochester.gov/arcgis/rest/services/App_PropertyInformation/"
                  "Tax_Parcels/MapServer/8/query")
OUT_FIELDS = ("OBJECTID,PARCELID,PRINTKEY,SITEADDRESS,CLASSCD,CLASSDSCRP,"
              "CURRENT_LAND_VALUE,CURRENT_TOTAL_VALUE,CURRENT_TAXABLE_VALUE,NORESUNITS,PARCEL_SOURCE")
PAGE = 2000


def _paged(url: str, params: dict, page: int) -> list[dict]:
    out, off = [], 0
    while True:
        doc = request_json(url, {**params, "resultOffset": off, "resultRecordCount": page,
                                 "orderByFields": "OBJECTID"})
        feats = doc.get("features", [])
        out.append(doc)
        off += len(feats)
        more = doc.get("exceededTransferLimit") or (doc.get("properties") or {}).get("exceededTransferLimit")
        if not feats or (not more and len(feats) < page):
            return out
        if off % 20000 < page:
            log(f"  fetched {off:,}")


def fetch_city_parcels() -> gpd.GeoDataFrame:
    if GEOM_CACHE.exists():
        log(f"Using cached geometry: {GEOM_CACHE.name}")
        return gpd.read_parquet(GEOM_CACHE)
    total = request_json(PARCELS_URL, {"where": "1=1", "returnCountOnly": "true", "f": "json"})["count"]
    log(f"Pulling {total:,} City of Rochester parcels (paginated GeoJSON)...")
    docs = _paged(PARCELS_URL, {"where": "1=1", "outFields": OUT_FIELDS, "returnGeometry": "true",
                                "outSR": 4326, "f": "geojson"}, PAGE)
    geom = gpd.GeoDataFrame(pd.concat([features_frame(d) for d in docs], ignore_index=True),
                            geometry="geometry", crs="EPSG:4326")
    if len(geom) < total:
        log(f"  WARNING: pull stopped at {len(geom):,} of {total:,} counted rows")
    geom.to_parquet(GEOM_CACHE, index=False)
    log(f"  cached geometry -> {GEOM_CACHE.name} ({len(geom):,} rows)")
    return geom


def fetch_exemptions() -> pd.DataFrame:
    if EXEMPT_CACHE.exists():
        return pd.read_parquet(EXEMPT_CACHE)
    docs = _paged(EXEMPTIONS_URL, {"where": "1=1", "f": "json", "outFields":
                                   "SBL20,ExemptionCode,ExemptionName,ExemptionAmount,ExemptionPercent"}, 2000)
    ex = pd.DataFrame([f["attributes"] for d in docs for f in d.get("features", [])])
    ex.to_parquet(EXEMPT_CACHE, index=False)
    log(f"  cached exemptions -> {EXEMPT_CACHE.name} ({len(ex):,} rows)")
    return ex


def wholly_exempt_ids(ex: pd.DataFrame, total_av: pd.Series) -> set[str]:
    """SBLs with one non-personal exemption (RPS code < 40000) covering the whole total AV."""
    ex = ex.copy()
    ex["sbl"] = ex["SBL20"].fillna("").astype(str).str.strip()
    ex["code"] = pd.to_numeric(ex["ExemptionCode"], errors="coerce")
    ex["amt"] = pd.to_numeric(ex["ExemptionAmount"], errors="coerce")
    ex["tav"] = ex["sbl"].map(total_av)
    full = (ex["code"] < 40000) & (ex["tav"] > 0) & (ex["amt"] >= ex["tav"])
    names = ex.loc[full, "ExemptionName"].fillna("").str.strip().value_counts().head(12).to_dict()
    log(f"Wholly exempt (non-personal exemption >= total AV): {ex.loc[full, 'sbl'].nunique():,} parcels; "
        f"top codes {names}")
    return set(ex.loc[full, "sbl"])


def normalize_city(raw: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    g = raw
    out = gpd.GeoDataFrame(geometry=g.geometry, crs=g.crs)
    out["parcel_id"] = g["PARCELID"].fillna("").astype(str).str.strip()
    out["swis"] = ROC_SWIS
    out["municipality"] = "Rochester"
    out["prop_class"] = g["CLASSCD"].fillna("").astype(str).str.strip()
    out["roll_section"] = ""
    out["land_av"] = pd.to_numeric(g["CURRENT_LAND_VALUE"], errors="coerce")
    out["total_av"] = pd.to_numeric(g["CURRENT_TOTAL_VALUE"], errors="coerce")
    out["full_market_val"] = np.nan
    out["owner"] = ""  # the open-data layer publishes no owner name
    out["address"] = g["SITEADDRESS"].fillna("").astype(str)
    out["roll_year"] = np.nan
    out["bld_ar"] = np.nan
    out["link"] = None
    tav = out.drop_duplicates("parcel_id").set_index("parcel_id")["total_av"]
    out["wholly_exempt"] = out["parcel_id"].isin(wholly_exempt_ids(fetch_exemptions(), tav))
    return out


def build(county: bool = False, write: bool = True,
          allow_unequalized: bool = False) -> gpd.GeoDataFrame:
    """City of Rochester parcels (the city's own roll); county=True pulls all of Monroe County
    (36055) from the NYS public tax-parcel layer, no city clip. write=False returns the frame.
    City mode needs ny_rps.EQ_RATES['261400'] unless allow_unequalized=True."""
    if county:
        raw = ny_rps.fetch_nys_parcels(MONROE_SWIS_PREFIX, COUNTY_GEOM_CACHE)
        final = ny_rps.canonical_frame(ny_rps.normalize_nys(raw), label="Monroe County",
                                       allow_unequalized=allow_unequalized)
    else:
        final = ny_rps.canonical_frame(normalize_city(fetch_city_parcels()), label="City of Rochester",
                                       allow_unequalized=allow_unequalized)
    if write:
        ny_rps.save(final, DATA_DIR, COUNTY_STEM if county else CITY_STEM)
    log("DONE")
    return final


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the Rochester, NY canonical parcel parquet.")
    ap.add_argument("--county", action="store_true",
                    help=f"All of Monroe County (no city clip); writes {COUNTY_STEM}.")
    ap.add_argument("--allow-unequalized", action="store_true",
                    help="Ship parcels with no equalization rate at bare assessed value "
                         "(value_equalized = 0) instead of stopping.")
    args = ap.parse_args()
    build(county=args.county, allow_unequalized=args.allow_unequalized)


if __name__ == "__main__":
    main()
