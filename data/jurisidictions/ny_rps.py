#!/usr/bin/env python3
"""
Shared New York State (outside NYC) parcel helpers for run_rochester.py and run_syracuse.py.

New York assesses real property by city / town (the "assessing unit", keyed by its 6-digit SWIS
code), each at its OWN level of assessment (LOA). Assessed values (AV) are therefore not
comparable across municipalities until they are equalized:

    full market value = assessed value / equalization rate          (NYS ORPTS, per SWIS, per roll year)

Value semantics used here (the same for every NY county built with this module):
- full_market_value: the roll's FULL_MARKET_VAL when the source publishes one (the NYS tax
  parcel layer carries ORPTS' own full value = TOTAL_AV / that roll's equalization rate);
  otherwise TOTAL_AV / EQ_RATES[swis] when a rate is configured; otherwise the build STOPS
  (canonical_frame raises) unless the caller passes allow_unequalized=True, which ships the bare
  TOTAL_AV flagged value_equalized = 0. Unequalized NY values are fractional assessments that
  cannot be compared with any other jurisdiction, so they are never shipped silently.
- current_full_land_value: ESTIMATED. No source publishes a full-value land figure, so it is
  LAND_AV scaled by the same factor as the parcel's total (LAND_AV * FULL_MARKET_VAL / TOTAL_AV,
  i.e. LAND_AV / equalization rate). `land_value_estimated` = 1 on every row says so.
- improvement_value = full_market_value - current_full_land_value (also derived).
- equalization_rate (per row) = TOTAL_AV / FULL_MARKET_VAL, logged per municipality so it can be
  checked against the ORPTS equalization-rate table.
- assessed_land_value / assessed_total_value keep the roll's own AV figures.

Exempt rule: NY rolls put every WHOLLY exempt parcel in roll section 8 (government, schools,
religious, charitable, IDA / PILOT, public housing authorities, ...). exemption_flag = 1 for
ROLL_SECTION 8 (or, for a source without roll sections, a caller-supplied `wholly_exempt` test);
partially exempt parcels (STAR, veterans, seniors, business-improvement) are kept at full value.
Property class 8xx (public services / utilities, roll sections 5-6 special franchise / utility)
is not shipped either ("Utility / ROW", as in the other run_*.py scripts).

Classification: the statewide NYS ORPTS property type classification codes (3-digit PROP_CLASS:
1xx agricultural, 2xx residential, 3xx vacant, 4xx commercial, 5xx recreation, 6xx community
services, 7xx industrial, 8xx public services, 9xx wild / forest / parks).

Source for county mode: NYS GIS Clearinghouse, "NYS Tax Parcels Public"
(https://gisservices.its.ny.gov/arcgis/rest/services/NYS_Tax_Parcels_Public/MapServer), which
carries the parcels of the counties that share them with the state, with SWIS, PROP_CLASS,
ROLL_SECTION, LAND_AV, TOTAL_AV and FULL_MARKET_VAL. The layer id and the field list are resolved
live and checked (a missing required field raises), because the schema here was written before the
host could be probed from this environment.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import add_improvement_ratio_fields, classify_property_refined, gis_area_sqft  # noqa: E402

HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json, text/plain, */*"}
SQFT_PER_ACRE = 43560.0

NYS_PARCELS_SERVICE = ("https://gisservices.its.ny.gov/arcgis/rest/services/"
                       "NYS_Tax_Parcels_Public/MapServer")
# Fields the county build needs; the first key field found is the parcel id.
NYS_REQUIRED = ("SWIS", "PROP_CLASS", "LAND_AV", "TOTAL_AV")
NYS_KEYS = ("SWIS_SBL_ID", "SWIS_PRINT_KEY_ID", "SBL", "PRINT_KEY")
NYS_OPTIONAL = ("FULL_MARKET_VAL", "ROLL_SECTION", "MUNI_NAME", "CITYTOWN_NAME", "CITYTOWN_SWIS",
                "COUNTY_NAME", "PRINT_KEY", "SBL", "SWIS_SBL_ID", "PARCEL_ADDR", "PRIMARY_OWNER",
                "ROLL_YR", "SQFT_LIV", "GFA", "CALC_ACRES", "ACRES")

# Optional per-SWIS equalization rates (fraction, e.g. 0.85) for sources with no FULL_MARKET_VAL.
# Fill from the NYS ORPTS equalization-rate table for the roll year being built; the county build
# logs the rate implied by FULL_MARKET_VAL for every municipality.
EQ_RATES: dict[str, float] = {
    # City of Rochester, 2026 roll. CIVICMAPPER ESTIMATE, not the ORPTS rate (the ORPTS tables on
    # tax.ny.gov were not reachable when this was set): median current-roll AV / sale price of
    # residential (class 2xx) warranty-deed, single-parcel sales over $30k from the city's own
    # parcel layer, 1.5x IQR trimmed, around the 2026 rate's July 1, 2025 full-value date:
    # Jul 2024-Jun 2025 0.824 (n=1,807, COD 21.4); Jul 2025-Jun 2026 0.791 (n=1,823, COD 23.7).
    # Commercial (4xx) sales run lower (~0.64-0.69, n~150/yr). Replace with the published ORPTS
    # 2026 equalization rate for SWIS 261400 when available.
    "261400": 0.80,
}
# Where each EQ_RATES entry came from; written per row as equalization_source.
EQ_RATE_SOURCES: dict[str, str] = {"261400": "civicmapper_sales_ratio_2026"}

EXCLUDED_CATEGORIES = {"Utility / ROW"}


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


# ── HTTP ─────────────────────────────────────────────────────────────────────────
def request(url: str, params: dict, *, post: bool = False, timeout: int = 240,
            attempts: int = 5) -> requests.Response:
    """GET/POST with retries and backoff on timeouts, connection errors and 5xx. Other HTTP errors
    (4xx, including a proxy refusal) raise at once."""
    for attempt in range(1, attempts + 1):
        try:
            if post:
                r = requests.post(url, data=params, headers=HEADERS, timeout=timeout)
            else:
                r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()
            return r
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            # A proxy refusal surfaces as a ProxyError (a ConnectionError) carrying "403": do not retry.
            if attempt == attempts or (status is not None and status < 500) or "403" in str(exc):
                raise
            wait = 15 * attempt
            log(f"  request failed ({type(exc).__name__}: {exc}); retry {attempt}/{attempts - 1} in {wait}s")
            time.sleep(wait)
    raise RuntimeError("unreachable")


def request_json(url: str, params: dict, **kw) -> dict:
    payload = request(url, params, **kw).json()
    if "error" in payload:
        raise RuntimeError(f"ArcGIS error from {url}: {payload['error']}")
    return payload


def features_frame(doc: dict) -> gpd.GeoDataFrame:
    """ArcGIS GeoJSON page -> GeoDataFrame. Parsed with from_features: GDAL 3.12 fails on pages
    that carry exceededTransferLimit (it tries to fetch the next page itself)."""
    feats = doc.get("features", [])
    if not feats:
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    return gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326")


def pull_by_ids(layer_url: str, where: str, out_fields: str, *, page: int = 1000) -> gpd.GeoDataFrame:
    """Every feature matching `where`, fetched in OBJECTID batches (works whether or not the
    service supports resultOffset paging)."""
    ids = request_json(f"{layer_url}/query", {"where": where, "returnIdsOnly": "true", "f": "json"},
                       post=True, timeout=300).get("objectIds") or []
    ids = sorted(ids)
    log(f"  {len(ids):,} features match {where!r}")
    pages = []
    for i in range(0, len(ids), page):
        chunk = ids[i:i + page]
        doc = request(f"{layer_url}/query", {
            "objectIds": ",".join(map(str, chunk)), "outFields": out_fields,
            "returnGeometry": "true", "outSR": 4326, "f": "geojson"}, post=True).json()
        if "error" in doc:
            raise RuntimeError(f"ArcGIS error from {layer_url}: {doc['error']}")
        pages.append(features_frame(doc))
        if (i // page) % 25 == 0:
            log(f"  fetched {min(i + page, len(ids)):,}/{len(ids):,}")
    if not pages:
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    return gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), geometry="geometry", crs="EPSG:4326")


def resolve_nys_layer() -> tuple[str, dict]:
    """The polygon layer of NYS_Tax_Parcels_Public that carries LAND_AV, and its fields by name."""
    svc = request_json(NYS_PARCELS_SERVICE, {"f": "json"}, timeout=120)
    for lyr in svc.get("layers", []):
        url = f"{NYS_PARCELS_SERVICE}/{lyr['id']}"
        meta = request_json(url, {"f": "json"}, timeout=120)
        fields = {f["name"]: f for f in meta.get("fields") or []}
        if "LAND_AV" in fields and "Polygon" in str(meta.get("geometryType", "")):
            log(f"NYS parcel layer: {url} ({meta.get('name')})")
            return url, fields
    raise RuntimeError(f"No polygon layer with LAND_AV in {NYS_PARCELS_SERVICE}")


def fetch_nys_parcels(swis_prefix: str, cache: Path) -> gpd.GeoDataFrame:
    """NYS public tax parcels whose SWIS starts with `swis_prefix` ('26' = all of Monroe County,
    '311500' = the City of Syracuse). Cached to `cache`."""
    if cache.exists():
        log(f"Using cached geometry: {cache.name}")
        return gpd.read_parquet(cache)
    url, fields = resolve_nys_layer()
    missing = [f for f in NYS_REQUIRED if f not in fields]
    if missing or not any(k in fields for k in NYS_KEYS):
        raise RuntimeError(f"NYS parcel layer lacks {missing or NYS_KEYS}; fields: {sorted(fields)}")
    for f in ("FULL_MARKET_VAL", "ROLL_SECTION"):
        if f not in fields:
            log(f"  WARNING: layer has no {f}")
    want = list(dict.fromkeys([*NYS_REQUIRED, *NYS_KEYS, *NYS_OPTIONAL]))
    out_fields = ",".join(f for f in want if f in fields)
    numeric_swis = fields["SWIS"]["type"] not in ("esriFieldTypeString",)
    if numeric_swis:
        lo = int(swis_prefix.ljust(6, "0"))
        hi = int(swis_prefix.ljust(6, "9"))
        where = f"SWIS >= {lo} AND SWIS <= {hi}"
    else:
        where = f"SWIS LIKE '{swis_prefix}%'"
    geom = pull_by_ids(url, where, out_fields)
    if not len(geom):
        raise RuntimeError(f"NYS parcel layer returned no parcels for SWIS {swis_prefix}* — "
                           "the county may not share its parcels with the public layer")
    geom.to_parquet(cache, index=False)
    log(f"  cached geometry -> {cache.name} ({len(geom):,} rows)")
    return geom


def normalize_nys(raw: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """NYS layer columns -> the normalized input of canonical_frame()."""
    g = raw.copy()
    key = next(k for k in NYS_KEYS if k in g.columns)
    out = gpd.GeoDataFrame(geometry=g.geometry, crs=g.crs)
    out["parcel_id"] = g[key].fillna("").astype(str).str.strip()
    if key in ("SBL", "PRINT_KEY"):  # unique only within a SWIS
        out["parcel_id"] = g["SWIS"].fillna("").astype(str).str.strip() + "|" + out["parcel_id"]
    out["swis"] = g["SWIS"].fillna("").astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(6)
    muni = g["MUNI_NAME"] if "MUNI_NAME" in g else g.get("CITYTOWN_NAME")
    out["municipality"] = muni.fillna("").astype(str).str.strip() if muni is not None else ""
    out["prop_class"] = g["PROP_CLASS"].fillna("").astype(str).str.strip()
    out["roll_section"] = (g["ROLL_SECTION"].fillna("").astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
                           if "ROLL_SECTION" in g else "")
    out["land_av"] = pd.to_numeric(g["LAND_AV"], errors="coerce")
    out["total_av"] = pd.to_numeric(g["TOTAL_AV"], errors="coerce")
    out["full_market_val"] = pd.to_numeric(g["FULL_MARKET_VAL"], errors="coerce") if "FULL_MARKET_VAL" in g else np.nan
    out["owner"] = g["PRIMARY_OWNER"].fillna("").astype(str) if "PRIMARY_OWNER" in g else ""
    out["address"] = g["PARCEL_ADDR"].fillna("").astype(str) if "PARCEL_ADDR" in g else ""
    out["roll_year"] = pd.to_numeric(g["ROLL_YR"], errors="coerce") if "ROLL_YR" in g else np.nan
    bld = [c for c in ("SQFT_LIV", "GFA") if c in g]
    out["bld_ar"] = g[bld].apply(pd.to_numeric, errors="coerce").max(axis=1) if bld else np.nan
    out["link"] = None
    return out


# ── classification: NYS ORPTS property type classification codes ─────────────────
def categorize(prop_class) -> str:
    s = str(prop_class or "").strip()
    try:
        c = int(s[:3])
    except ValueError:
        return "Other"
    if 100 <= c <= 199:
        return "Agricultural / Rural"
    if c in (210, 215, 250):
        return "Single Family"
    if c == 220:
        return "Two Family"
    if c == 230:
        return "Three Family"
    if c in (240, 241, 242):
        return "Rural Residential"
    if c == 260:
        return "Seasonal Residential"
    if c in (270, 271):
        return "Mobile Home"
    if c in (280, 281):
        return "Multiple Residences"
    if c == 283:
        return "Mixed-Use"
    if 200 <= c <= 299:
        return "Other Residential"
    if c in (300, 310, 311, 312, 315):
        return "Vacant Residential"
    if c in (314, 320, 321, 322, 323):
        return "Vacant Rural"
    if c in (330, 331):
        return "Vacant Commercial"
    if c in (340, 341):
        return "Vacant Industrial"
    if c == 350:
        return "Vacant Urban Renewal"
    if c == 380:
        return "Utility / ROW"        # public utility vacant land
    if 300 <= c <= 399:
        return "Vacant Other"
    if c == 411:
        return "Apartments"
    if c == 437:
        return "Parking Garage"       # a structure: judged by ratio, not forced to Parking Lot
    if c == 438:
        return "Parking"              # "Parking" keys the refined classifier -> Parking Lot
    if c in (480, 481, 482):
        return "Mixed-Use"            # multiple-use / downtown row buildings
    if 400 <= c <= 499:
        return "Commercial"
    if 500 <= c <= 599:
        return "Recreation & Entertainment"
    if 600 <= c <= 699:
        return "Community Services"
    if 700 <= c <= 799:
        return "Industrial"
    if 800 <= c <= 899:
        return "Utility / ROW"
    if 900 <= c <= 999:
        return "Forest / Conservation / Parks"
    return "Other"


def _repair(geom: gpd.GeoSeries) -> gpd.GeoSeries:
    return geom.apply(lambda x: x if x is None or x.is_valid else x.buffer(0))


# ── canonical frame ──────────────────────────────────────────────────────────────
def canonical_frame(parcel: gpd.GeoDataFrame, *, label: str,
                    allow_unequalized: bool = False) -> gpd.GeoDataFrame:
    """Normalized NY parcels -> the canonical CivicMapper frame (exempt dropped, EPSG:4326).

    Raises if any parcel can be neither equalized from FULL_MARKET_VAL nor from EQ_RATES, unless
    allow_unequalized=True (then those rows ship at assessed value with value_equalized = 0).

    Input columns: geometry, parcel_id, swis, municipality, prop_class, roll_section, land_av,
    total_av, full_market_val (may be NaN), owner, address, roll_year, bld_ar, link, and
    optionally wholly_exempt (bool; used where the source has no roll section)."""
    if parcel.crs is None:
        parcel = parcel.set_crs("EPSG:4326")
    elif parcel.crs.to_epsg() != 4326:
        parcel = parcel.to_crs("EPSG:4326")
    parcel = parcel.copy()
    parcel["geometry"] = _repair(parcel.geometry)
    parcel = parcel[parcel.geometry.notnull() & ~parcel.geometry.is_empty].copy()
    log(f"{label}: {len(parcel):,} polygons with geometry")

    parcel = parcel[parcel["parcel_id"].ne("") & ~parcel["parcel_id"].str.upper().isin(["NONE", "NAN"])]
    no_record = parcel["prop_class"].eq("") & ~(parcel["total_av"] > 0)
    log(f"Dropping {int(no_record.sum()):,} GIS-only polygons (no class, no value)")
    parcel = parcel[~no_record].copy()

    # ── one parcel id on several polygons: values are broadcast, so take first + union ──
    dup = parcel["parcel_id"].duplicated(keep=False)
    log(f"Parcel ids with >1 polygon row: {parcel.loc[dup, 'parcel_id'].nunique():,}")
    if dup.any():
        vals = ["land_av", "total_av", "full_market_val"]
        nun = parcel[dup].groupby("parcel_id")[vals].nunique().gt(1).any(axis=1)
        if nun.any():
            log(f"  WARNING {int(nun.sum()):,} ids carry DIFFERENT values on their rows; "
                "taking the first row's values")
        solo = parcel[~dup]
        multi = parcel[dup]
        first = multi.drop(columns="geometry").groupby("parcel_id", sort=False).first()
        geoms = multi.groupby("parcel_id", sort=False)["geometry"].apply(
            lambda gs: unary_union([x for x in gs if x is not None]))
        first["geometry"] = geoms.reindex(first.index).values
        parcel = pd.concat([solo, gpd.GeoDataFrame(first.reset_index(), geometry="geometry",
                                                    crs="EPSG:4326")], ignore_index=True)
        parcel = gpd.GeoDataFrame(parcel, geometry="geometry", crs="EPSG:4326")
    log(f"After parcel-id dedup -> {len(parcel):,}")

    # ── equalization: assessed value -> full market value ────────────────────────────
    tav, lav, fmv = parcel["total_av"], parcel["land_av"], parcel["full_market_val"]
    row_rate = (tav / fmv).where((tav > 0) & (fmv > 0))
    muni_rate = row_rate.groupby(parcel["swis"]).median()
    cfg_rate = parcel["swis"].map(EQ_RATES)
    rate = row_rate.fillna(parcel["swis"].map(muni_rate)).fillna(cfg_rate)
    unequalized = rate.isna()
    rate = rate.fillna(1.0)
    parcel["equalization_rate"] = rate
    parcel["full_value"] = fmv.where(fmv > 0, tav / rate)
    parcel["land_full"] = lav / rate
    parcel["impr_full"] = (parcel["full_value"] - parcel["land_full"]).clip(lower=0)
    parcel["value_equalized"] = (~unequalized).astype(int)
    from_roll = row_rate.notna() | parcel["swis"].map(muni_rate).notna()
    parcel["equalization_source"] = np.where(
        unequalized, "none",
        np.where(from_roll, "orpts_full_market_val",
                 parcel["swis"].map(EQ_RATE_SOURCES).fillna("eq_rates_config")))
    summary = (parcel.assign(n=1).groupby(["swis", "municipality"])
               .agg(n=("n", "size"), rate=("equalization_rate", "median"),
                    av=("total_av", "sum"), fv=("full_value", "sum"))
               .reset_index())
    for r in summary.itertuples():
        log(f"  SWIS {r.swis} {r.municipality or '?':<22} {r.n:>7,} parcels  rate {r.rate:6.4f}  "
            f"AV ${r.av / 1e9:6.2f}B -> full ${r.fv / 1e9:6.2f}B")
    if unequalized.any():
        missing = sorted(parcel.loc[unequalized, "swis"].astype(str).unique())
        msg = (f"{int(unequalized.sum()):,} parcels (SWIS {', '.join(missing)}) have no FULL_MARKET_VAL "
               "and no EQ_RATES entry, so their values would be UNEQUALIZED assessed values")
        if not allow_unequalized:
            raise RuntimeError(msg + ". Add the ORPTS equalization rate for the roll year to "
                               "ny_rps.EQ_RATES, or pass allow_unequalized=True to ship them flagged "
                               "value_equalized = 0.")
        log(f"  WARNING {msg} (allow_unequalized: rate taken as 1.0)")

    # ── condo / stacked footprints: distinct value records on one footprint -> SUM ────
    rp = parcel.geometry.representative_point()
    parcel["_rpkey"] = rp.x.round(6).astype(str) + "," + rp.y.round(6).astype(str)
    vc = parcel["_rpkey"].value_counts()
    stacked_keys = vc[vc > 1].index
    log(f"Stacked footprints (>1 parcel at one point): {len(stacked_keys):,}; max stack "
        f"{int(vc.max()) if len(vc) else 0}; parcels involved {int(vc[vc > 1].sum()):,}")
    parcel["stacked_units"] = 1
    if len(stacked_keys):
        is_st = parcel["_rpkey"].isin(stacked_keys)
        single = parcel[~is_st]
        multi = parcel[is_st].copy()
        multi["_v"] = multi["full_value"].fillna(0)
        multi = multi.sort_values("_v", ascending=False)   # the largest record speaks for the lot
        sums = ["land_av", "total_av", "full_market_val", "full_value", "land_full", "impr_full", "bld_ar"]
        agg = {c: "first" for c in multi.columns if c not in sums + ["geometry", "_rpkey", "_v"]}
        agg.update({c: "sum" for c in sums})
        coll = multi.groupby("_rpkey", sort=False).agg(agg)
        coll["stacked_units"] = multi.groupby("_rpkey", sort=False).size()
        coll["geometry"] = multi.groupby("_rpkey", sort=False)["geometry"].apply(
            lambda gs: unary_union([x for x in gs if x is not None])).reindex(coll.index).values
        parcel = pd.concat([single, gpd.GeoDataFrame(coll.reset_index(), geometry="geometry",
                                                      crs="EPSG:4326")], ignore_index=True)
        parcel = gpd.GeoDataFrame(parcel, geometry="geometry", crs="EPSG:4326")
    parcel = parcel.drop(columns=["_rpkey", "_v"], errors="ignore")
    log(f"After stacked-footprint collapse -> {len(parcel):,}")

    parcel["property_land_use_category"] = parcel["prop_class"].map(categorize)
    log(f"category (pre-filter): {parcel['property_land_use_category'].value_counts().to_dict()}")

    # ── exemption: wholly exempt = roll section 8 (or the source's own test) ──────────
    sec8 = parcel["roll_section"].astype(str).eq("8")
    if "wholly_exempt" in parcel.columns:
        exempt = parcel["wholly_exempt"].fillna(False).astype(bool) | sec8
    else:
        exempt = sec8
    parcel["exemption_flag"] = exempt.astype(int)
    log(f"Wholly exempt: {int(exempt.sum()):,} parcels, full value "
        f"${parcel.loc[exempt, 'full_value'].sum() / 1e9:,.2f}B (dropped)")
    util = parcel["property_land_use_category"].isin(EXCLUDED_CATEGORIES) & ~exempt
    log(f"Utility / ROW (8xx) not shipped: {int(util.sum()):,} parcels, "
        f"${parcel.loc[util, 'full_value'].sum() / 1e9:,.2f}B")
    ex = parcel[~exempt & ~util].copy()

    ex["current_full_land_value"] = ex["land_full"]
    ex["improvement_value"] = ex["impr_full"]
    ex["full_market_value"] = ex["full_value"]
    ex["property_land_use_refined"] = classify_property_refined(
        ex, sf_cutoff=0.67, other_cutoff=0.50,
        exclude_state_class_prefixes=(),
        exclude_categories=("Agricultural / Rural", "Forest / Conservation / Parks",
                            "Community Services", "Other"),
        category_col="property_land_use_category",
        land_col="current_full_land_value", improvement_col="improvement_value",
        bld_ar_col="bld_ar", fetch_footprints=False)

    log("Computing geodesic areas...")
    ex["land_area_sqft"] = ex.geometry.apply(gis_area_sqft)
    ex.loc[ex["land_area_sqft"] < 1, "land_area_sqft"] = np.nan
    ex["area_source"] = "gis"
    ex["land_area_acres"] = ex["land_area_sqft"] / SQFT_PER_ACRE
    ex["likely_remnant"] = (ex["land_area_sqft"] < 500).astype(int)
    den = ex["land_area_sqft"]
    ex["full_market_value_per_sqft"] = ex["full_market_value"] / den
    ex["land_value_per_sqft"] = ex["current_full_land_value"] / den
    ex["improvement_value_per_sqft"] = ex["improvement_value"] / den
    ex = add_improvement_ratio_fields(ex, land_col="current_full_land_value",
                                      improvement_col="improvement_value")
    ex["land_value_estimated"] = 1
    ex = ex.rename(columns={"land_av": "assessed_land_value", "total_av": "assessed_total_value"})

    cols = ["geometry", "parcel_id", "swis", "municipality", "address", "prop_class",
            "exemption_flag", "property_land_use_category", "property_land_use_refined",
            "full_market_value", "full_market_value_per_sqft", "current_full_land_value",
            "land_value_per_sqft", "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV",
            "IMPR_LAND_RATIO", "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "assessed_land_value",
            "assessed_total_value", "equalization_rate", "value_equalized", "equalization_source",
            "land_value_estimated",
            "roll_year", "stacked_units", "link", "land_area_acres", "area_source", "likely_remnant"]
    for c in cols:
        if c not in ex.columns:
            ex[c] = np.nan
    final = gpd.GeoDataFrame(ex[cols], geometry="geometry", crs="EPSG:4326")
    assert not final["parcel_id"].duplicated().any(), "parcel id repeated after dedup"
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    lv = final["land_value_per_sqft"]
    log(f"land_value_per_sqft: p50=${lv.median():.2f} p99=${lv.quantile(.99):.0f} max=${lv.max():.0f}; "
        f"likely_remnant {int(final['likely_remnant'].sum()):,}")
    log(f"{label}: {len(final):,} parcels | land ${final['current_full_land_value'].sum() / 1e9:,.2f}B | "
        f"improvement ${final['improvement_value'].sum() / 1e9:,.2f}B | "
        f"market ${final['full_market_value'].sum() / 1e9:,.2f}B")
    return final


def save(final: gpd.GeoDataFrame, data_dir: Path, stem: str) -> Path:
    from datetime import datetime
    out = data_dir / f"{stem}.parquet"
    final.to_parquet(out, index=False)
    final.to_parquet(data_dir / f"{stem}_{datetime.now():%Y_%m_%d}.parquet", index=False)
    log(f"SAVED {out} | rows {len(final):,}")
    return out

