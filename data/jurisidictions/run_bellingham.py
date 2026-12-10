#!/usr/bin/env python3
"""
Build the City of Bellingham, WA canonical parcel parquet, and Whatcom County (FIPS 53073)
whole-county in county mode.

!! UNVERIFIED AGAINST THE SOURCE. Written 2026-12-10 without a single successful request to the
!! Whatcom County GIS server: gis.whatcomcounty.us accepted the proxy tunnel but every TLS
!! handshake was reset after ~11 s, and wcgis.whatcomcounty.us (the URL the county's own ArcGIS
!! Online item "Tax Parcels" points to) is refused by this environment's proxy. The layer's
!! field names are therefore RESOLVED AT RUN TIME from its ?f=json schema (FIELD_CANDIDATES);
!! the run logs the layer's fields and the mapping it chose, and stops if land / improvement /
!! parcel id cannot be resolved. Pin any wrong guess in FIELD_OVERRIDES after the first run.

There was no build script: the published bellingham-wa-parcels.parquet predates this repo (see
ATTRIBUTION.md, "reconstructed"). Its shape, which this script reproduces:
- 41,021 rows, exemption_flag all 0 (exempt rows already dropped), land $13.83B, improvement
  $20.51B, current_tax $264.8M, no full_market_value, no link, neighborhood (augment script).
- property_land_use_category in the WA Department of Revenue land-use vocabulary also used by
  run_spokane.py (Single Family, Small Multi-Family (2-4 units), Condominiums, Mobile Home Park,
  Transportation - Parking, Designated Forest, Water Areas, ...). Here it comes from the WA DOR
  two-digit land-use code (statewide standard, WAC 458-53-030 / DOR "land use codes"), read from
  the layer's land-use field (code, or a description starting with the code).

Sources:
- Parcels: Whatcom County Assessor via Whatcom County GIS, "Tax Parcels":
  https://gis.whatcomcounty.us/arcgis/rest/services/EnterprisePublishing/WhatcomCo_Property/MapServer/1
  (ATTRIBUTION.md; the county's AGOL item lists the same service at wcgis.whatcomcounty.us; set
  WHATCOM_GIS_BASE to switch). WA assesses at 100% of market value (RCW 84.40.030), so the
  assessed land / improvement values are market values.
- City limits (city mode): Whatcom County "City Limits" (NAME = 'BELLINGHAM'),
  https://services1.arcgis.com/6jEyBm2OMIBxuM1E/arcgis/rest/services/City_Limits_Public/FeatureServer/0
- Neighborhoods (augment_bellingham_regions.py): City of Bellingham AGOL
  https://services5.arcgis.com/cuQhNeNcUrgLmYGD/arcgis/rest/services/Bellingham_Neighborhoods/FeatureServer/0
  (NEIGHBORHO, title-cased; parcels outside -> "(None)").

Pipeline:
1. Pull the layer by OBJECTID chunks (returnIdsOnly, then objectIds=... POSTs, f=geojson,
   parsed with GeoDataFrame.from_features), cached per mode. City mode pulls only parcels
   intersecting the city-limits envelope, then keeps parcels whose representative point lies in
   the city limits; county mode pulls everything (no clip: build_county clips and tags).
2. Stacked identical polygons (condo units on their lot) merge onto one lot, values summed.
3. Values: land, improvement; full market = the layer's total/market value when present, else
   land + improvement.
4. Exemption: taxable value <= 0 when the layer has a taxable field (run_spokane's rule), else a
   non-empty exemption code; exempt rows are dropped.
5. Category from the DOR code (DOR_CATEGORY); refined: Vacant / Parking Lot / Underdeveloped
   (improvement < 50% of total) as every WA script.
6. Geodesic area -> land_area_acres and per-sqft rates; link = Whatcom property search by
   parcel id; neighborhood tag.

Outputs:
- city:   data/jurisidictions/data/bellingham/bellingham-wa-parcels.parquet (+ _YYYY_MM_DD)
- county: data/jurisidictions/data/bellingham/whatcom-wa-county-parcels.parquet (+ _YYYY_MM_DD)
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
from data.parcel_calculations import add_improvement_ratio_fields, gis_area_sqft  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "bellingham"
CITY_CACHE = DATA_DIR / "bellingham-wa-raw.parquet"
COUNTY_CACHE = DATA_DIR / "whatcom-wa-county-raw.parquet"
CITY_LIMITS_CACHE = DATA_DIR / "bellingham-city-limits.geojson"
NBHD_CACHE = DATA_DIR / "bellingham-neighborhoods.geojson"
CITY_STEM = "bellingham-wa-parcels"
COUNTY_STEM = "whatcom-wa-county-parcels"

WHATCOM_GIS_BASE = os.environ.get("WHATCOM_GIS_BASE", "https://gis.whatcomcounty.us").rstrip("/")
PARCELS_LAYER = f"{WHATCOM_GIS_BASE}/arcgis/rest/services/EnterprisePublishing/WhatcomCo_Property/MapServer/1"
CITY_LIMITS_URL = ("https://services1.arcgis.com/6jEyBm2OMIBxuM1E/arcgis/rest/services/"
                   "City_Limits_Public/FeatureServer/0/query")
NBHD_URL = ("https://services5.arcgis.com/cuQhNeNcUrgLmYGD/arcgis/rest/services/"
            "Bellingham_Neighborhoods/FeatureServer/0/query")
# Whatcom County property search (parcel detail). Unverified; pin after the first run.
LINK_TEMPLATE = "https://property.whatcomcounty.us/propertyaccess/PropertySearch.aspx?cid=0&search={pid}"
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json"}
CHUNK = 500
SQFT_PER_ACRE = 43560.0
NONE = "(None)"

# Canonical role -> regex candidates for the layer's field names (case-insensitive, full match).
FIELD_CANDIDATES = {
    "pid": [r"PARCEL_?(NUM(BER)?|NO|ID)", r"PARCELNUMB", r"PROP_?ID", r"PID(_NUM)?", r"PARCEL", r"APN"],
    "land": [r"(MKT_?|MARKET_?|APPR_?|ASSESSED_?|ASSD_?)?LAND_?(VAL(UE)?|AMT|MKT)?", r"LANDVAL(UE)?",
             r"LAND_?MARKET(_?VAL(UE)?)?"],
    "improvement": [r"(MKT_?|MARKET_?|APPR_?|ASSESSED_?|ASSD_?)?(IMP(R(OV(EMENT)?S?)?)?|BLDG|BUILDING)_?(VAL(UE)?|AMT|MKT)?",
                    r"IMPVAL(UE)?"],
    "total": [r"(TOTAL|TOT|MKT|MARKET|APPR(AISED)?|ASSESSED|ASSD)_?(MKT_?)?(VAL(UE)?|AMT)(_?TOTAL)?",
              r"TOTALVAL(UE)?", r"MARKET_?TOTAL"],
    "taxable": [r"TAXABLE(_?(VAL(UE)?|AMT))?", r"TAX_?VAL(UE)?"],
    "exempt": [r"EXEMPT(ION)?(_?(CODE|CD|TYPE|FLAG))?", r"EXMP(T)?(_?(CODE|CD))?"],
    "landuse": [r"(DOR_?)?LAND_?USE(_?(CODE|CD|DESC(RIPTION)?))?", r"LUC", r"(PROP(ERTY)?_?)?USE_?(CODE|CD|DESC)",
                r"PRIMARY_?USE"],
    "tax": [r"(CURRENT_?|CURR_?|TOTAL_?)?TAX(ES)?(_?(AMT|AMOUNT|DUE|BILLED|LEVIED))?", r"TAXAMT"],
}
FIELD_OVERRIDES: dict[str, str] = {}   # e.g. {"land": "LandValue"} once the schema is known

# WA DOR two-digit land-use code -> published Bellingham vocabulary (run_spokane's mapping).
DOR_CATEGORY = {
    11: "Single Family", 12: "Small Multi-Family (2-4 units)", 13: "Large Multi-Family (5+ units)",
    14: "Condominiums", 15: "Mobile Home Park", 16: "Retail/Service/Commercial",
    17: "Retail/Service/Commercial", 18: "Other Residential", 19: "Other Residential",
    **{c: "Manufacturing/Industrial" for c in range(21, 40)},
    41: "Transportation/Other", 42: "Transportation/Other", 43: "Transportation/Other",
    44: "Transportation/Other", 45: "Transportation/Other", 46: "Transportation - Parking",
    47: "Manufacturing/Industrial", 48: "Manufacturing/Industrial", 49: "Transportation/Other",
    **{c: "Retail/Service/Commercial" for c in range(50, 80)},
    81: "Agricultural", 82: "Agricultural", 83: "Agricultural", 84: "Manufacturing/Industrial",
    85: "Manufacturing/Industrial", 88: "Designated Forest", 89: "Other",
    91: "Vacant Land", 92: "Designated Forest", 93: "Water Areas", 94: "Current Use Open",
    95: "Designated Forest", 99: "Vacant Land",
}


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def request_json(url: str, params: dict, *, post: bool = False, timeout: int = 300,
                 attempts: int = 6) -> dict:
    """GET/POST with retries and backoff (run_portland.request_json)."""
    for attempt in range(1, attempts + 1):
        try:
            r = (requests.post(url, data=params, headers=HEADERS, timeout=timeout) if post
                 else requests.get(url, params=params, headers=HEADERS, timeout=timeout))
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
            wait = 15 * attempt
            log(f"  request failed ({type(exc).__name__}: {str(exc)[:120]}); retry {attempt} in {wait}s")
            time.sleep(wait)
    raise RuntimeError("unreachable")


# ── schema ────────────────────────────────────────────────────────────────────
def resolve_fields(layer: dict) -> dict[str, str | None]:
    names = [f["name"] for f in layer.get("fields", [])]
    log(f"Layer fields: {names}")
    out: dict[str, str | None] = {}
    taken: set[str] = set()
    for role in ["pid", "total", "taxable", "land", "improvement", "exempt", "landuse", "tax"]:
        if role in FIELD_OVERRIDES:
            out[role] = FIELD_OVERRIDES[role]
            taken.add(out[role])
            continue
        hit = None
        for pat in FIELD_CANDIDATES[role]:
            for n in names:
                if n not in taken and re.fullmatch(pat, n, flags=re.I):
                    hit = n
                    break
            if hit:
                break
        out[role] = hit
        if hit:
            taken.add(hit)
    log(f"Resolved fields: {out}")
    missing = [r for r in ("pid", "land") if not out[r]]
    if not out["improvement"] and not out["total"]:
        missing.append("improvement (or a total value)")
    if missing:
        raise SystemExit(f"Could not resolve {missing} from the Whatcom layer's fields {names}; "
                         f"set FIELD_OVERRIDES in {Path(__file__).name}")
    return out


# ── fetch ─────────────────────────────────────────────────────────────────────
def fetch_city_limits():
    if not CITY_LIMITS_CACHE.exists():
        r = requests.get(CITY_LIMITS_URL, params={"where": "NAME='BELLINGHAM'", "outFields": "NAME",
                                                  "returnGeometry": "true", "outSR": 4326, "f": "geojson"},
                         headers=HEADERS, timeout=120)
        r.raise_for_status()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CITY_LIMITS_CACHE.write_bytes(r.content)
    g = gpd.read_file(CITY_LIMITS_CACHE)
    g = g.set_crs(4326) if g.crs is None else g.to_crs(4326)
    return g.geometry.union_all()


def fetch_parcels(fields: dict, county: bool, envelope=None) -> gpd.GeoDataFrame:
    cache = COUNTY_CACHE if county else CITY_CACHE
    if cache.exists():
        log(f"Using cached parcels: {cache.name}")
        return gpd.read_parquet(cache)
    q = f"{PARCELS_LAYER}/query"
    base = {"where": "1=1", "f": "json"}
    if envelope is not None:
        xmin, ymin, xmax, ymax = envelope
        base.update({"geometry": f"{xmin},{ymin},{xmax},{ymax}", "geometryType": "esriGeometryEnvelope",
                     "inSR": 4326, "spatialRel": "esriSpatialRelIntersects"})
    ids = sorted(request_json(q, {**base, "returnIdsOnly": "true"}, post=True).get("objectIds") or [])
    log(f"Pulling {len(ids):,} {'Whatcom County' if county else 'Bellingham-envelope'} parcels "
        f"in chunks of {CHUNK} ...")
    out_fields = ",".join(sorted({v for v in fields.values() if v}))
    pages = []
    for i in range(0, len(ids), CHUNK):
        body = request_json(q, {"objectIds": ",".join(map(str, ids[i:i + CHUNK])), "outFields": out_fields,
                                "returnGeometry": "true", "outSR": 4326, "f": "geojson"}, post=True)
        feats = body.get("features", [])
        if feats:
            # from_features, not read_file: GDAL 3.12 follows exceededTransferLimit and fails.
            pages.append(gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326"))
        if (i // CHUNK) % 20 == 0:
            log(f"  {min(i + CHUNK, len(ids)):,}/{len(ids):,}")
    raw = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), geometry="geometry", crs="EPSG:4326")
    if len(raw) != len(ids):
        raise RuntimeError(f"Pulled {len(raw):,} rows for {len(ids):,} object ids")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(cache, index=False)
    log(f"  cached -> {cache.name} ({len(raw):,} rows)")
    return raw


def fetch_neighborhoods() -> gpd.GeoDataFrame:
    if not NBHD_CACHE.exists():
        r = requests.get(NBHD_URL, params={"where": "1=1", "outFields": "NEIGHBORHO",
                                           "returnGeometry": "true", "outSR": 4326, "f": "geojson"},
                         headers=HEADERS, timeout=120)
        r.raise_for_status()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        NBHD_CACHE.write_bytes(r.content)
    g = gpd.read_file(NBHD_CACHE)
    g = g.set_crs(4326) if g.crs is None else g.to_crs(4326)
    g = g[g.geometry.notnull()].rename(columns={"NEIGHBORHO": "name"})
    g["name"] = g["name"].map(lambda v: str(v).title() if v is not None else v)
    g["geometry"] = g.geometry.apply(lambda x: x if x.is_valid else x.buffer(0))
    return g[["name", "geometry"]]


def tag_neighborhoods(parcel: gpd.GeoDataFrame) -> pd.Series:
    nbhd = fetch_neighborhoods()
    cent = parcel.geometry.to_crs(3857).centroid.to_crs(4326)
    pts = gpd.GeoDataFrame({"_row": range(len(parcel))}, geometry=cent.values, crs="EPSG:4326")
    tagged = gpd.sjoin(pts, nbhd, how="left", predicate="within")
    tagged = tagged[~tagged.index.duplicated(keep="first")]
    vals = tagged["name"].reindex(range(len(parcel)))
    return pd.Series(vals.map(lambda v: str(v) if pd.notna(v) else NONE).values, index=parcel.index)


# ── transforms ────────────────────────────────────────────────────────────────
def dor_code(v) -> int | None:
    """Two-digit WA DOR land-use code from a code ('11', '111', 11) or a description ('11 - ...')."""
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    m = re.match(r"\s*(\d{2})", str(v))
    return int(m.group(1)) if m else None


def categorize(v) -> str:
    """DOR code first; a bare DOR description falls back to run_spokane's description table."""
    code = dor_code(v)
    if code is not None:
        return DOR_CATEGORY.get(code, "Other")
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "Other"
    from run_spokane import DESC_TO_CATEGORY
    return DESC_TO_CATEGORY.get(str(v).strip(), "Other")


def collapse_stacked(g: gpd.GeoDataFrame, value_cols: list[str]) -> gpd.GeoDataFrame:
    """Condo units stacked on their lot's polygon -> one lot, values summed (add-city rule)."""
    key = g.geometry.to_wkb()
    stacked = key.duplicated(keep=False)
    if not stacked.any():
        g["condo_units"] = 1
        return g
    g = g.assign(_k=key.values)
    solo, multi = g[~stacked].copy(), g[stacked]
    lead = (multi.loc[multi[value_cols].fillna(0).sum(axis=1).sort_values(ascending=False).index]
            .drop_duplicates("_k").set_index("_k"))
    lead[value_cols] = multi.groupby("_k")[value_cols].sum(min_count=1)
    lead["condo_units"] = multi.groupby("_k").size()
    solo["condo_units"] = 1
    out = pd.concat([solo, lead.reset_index()], ignore_index=True).drop(columns="_k")
    log(f"Stacked polygons: {len(multi):,} rows merged onto {len(lead):,} lots")
    return gpd.GeoDataFrame(out, geometry="geometry", crs=g.crs)


# ── build ─────────────────────────────────────────────────────────────────────
def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """City of Bellingham parcels (city-limits clip); county=True pulls all of Whatcom County
    (53073; no clip, separate cache and outputs). write=False returns without saving."""
    layer = request_json(PARCELS_LAYER, {"f": "json"})
    fields = resolve_fields(layer)
    city = None if county else fetch_city_limits()
    raw = fetch_parcels(fields, county, envelope=None if county else city.bounds)
    raw = raw[raw.geometry.notnull() & ~raw.geometry.is_empty].copy()
    raw["geometry"] = raw.geometry.apply(lambda x: x if x.is_valid else x.buffer(0))
    if city is not None:
        inside = raw.geometry.representative_point().within(city)
        log(f"Inside Bellingham city limits (representative point): {int(inside.sum()):,} of {len(raw):,}")
        raw = raw[inside].copy()

    f = fields
    parcel = raw.rename(columns={f["pid"]: "parcel_id"})
    num = lambda c: pd.to_numeric(parcel[c], errors="coerce") if c else pd.Series(np.nan, index=parcel.index)
    parcel["land_value"] = num(f["land"])
    parcel["improvement_value"] = (num(f["improvement"]) if f["improvement"]
                                   else (num(f["total"]) - parcel["land_value"]).clip(lower=0))
    parcel["full_market_value"] = num(f["total"]) if f["total"] else parcel["land_value"] + parcel["improvement_value"]
    parcel["full_market_value"] = parcel["full_market_value"].fillna(
        parcel["land_value"].fillna(0) + parcel["improvement_value"].fillna(0))
    parcel["current_tax"] = num(f["tax"])
    if f["taxable"]:
        parcel["exemption_flag"] = (num(f["taxable"]).fillna(0) <= 0).astype(int)
        rule = f"{f['taxable']} <= 0"
    elif f["exempt"]:
        e = parcel[f["exempt"]].fillna("").astype(str).str.strip()
        parcel["exemption_flag"] = (~e.isin(["", "0", "N", "NO", "NONE", "False"])).astype(int)
        rule = f"{f['exempt']} non-empty"
    else:
        parcel["exemption_flag"] = 0
        rule = "none (no taxable or exemption field on the layer)"
    log(f"Exemption rule: {rule} -> {int(parcel['exemption_flag'].sum()):,} exempt")
    ex = parcel[parcel["exemption_flag"] == 0].copy()

    value_cols = ["land_value", "improvement_value", "full_market_value", "current_tax"]
    ex = collapse_stacked(ex, value_cols)

    landuse = ex[f["landuse"]] if f["landuse"] else pd.Series(None, index=ex.index)
    ex["property_land_use_category"] = landuse.map(categorize)
    cat = ex["property_land_use_category"].astype(str)
    under = ex["improvement_value"] < 0.5 * (ex["land_value"] + ex["improvement_value"])
    ex["property_land_use_refined"] = np.select(
        [cat.str.contains("Vacant"), cat.str.contains("Parking"), under],
        ["Vacant", "Parking Lot", "Underdeveloped"], default=None)

    ex["land_area_sqft"] = ex.geometry.apply(gis_area_sqft)
    ex.loc[ex["land_area_sqft"] < 1, "land_area_sqft"] = np.nan
    ex["land_area_acres"] = ex["land_area_sqft"] / SQFT_PER_ACRE
    den = ex["land_area_sqft"]
    for col in ["land_value", "improvement_value", "full_market_value", "current_tax"]:
        ex[f"{col}_per_sqft"] = ex[col] / den
    ex = add_improvement_ratio_fields(ex, land_col="land_value", improvement_col="improvement_value")
    ex["likely_remnant"] = (ex["land_area_sqft"] < 500).astype("int8")
    pid = ex["parcel_id"].astype(object).where(ex["parcel_id"].notna(), "").astype(str)
    ex["link"] = [LINK_TEMPLATE.format(pid=p) if p else None for p in pid]
    ex["neighborhood"] = tag_neighborhoods(ex)

    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "current_tax", "current_tax_per_sqft",
               "TLLDIMPROV", "IMPR_LAND_RATIO", "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "land_area_acres",
               "parcel_id", "link", "condo_units", "likely_remnant", "neighborhood"]
    final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326").reset_index(drop=True)
    if write:
        stem = COUNTY_STEM if county else CITY_STEM
        out = DATA_DIR / f"{stem}.parquet"
        final.to_parquet(out, index=False)
        final.to_parquet(DATA_DIR / f"{stem}_{datetime.now():%Y_%m_%d}.parquet", index=False)
        log(f"SAVED {out} | rows {len(final):,}")
    log(f"rows: {len(final):,}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"land ${final['current_full_land_value'].sum() / 1e9:,.3f}B | improvement "
        f"${final['improvement_value'].sum() / 1e9:,.3f}B | market ${final['full_market_value'].sum() / 1e9:,.3f}B")
    log("DONE")
    return final


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the Bellingham, WA canonical parcel parquet.")
    ap.add_argument("--county", action="store_true",
                    help=f"All of Whatcom County (53073), no city clip; writes {COUNTY_STEM}.")
    args = ap.parse_args()
    build(county=args.county)


if __name__ == "__main__":
    main()
