#!/usr/bin/env python3
"""
Build the City of Minneapolis, MN canonical parcel parquet.

Minneapolis is in Hennepin County, but the CITY runs its own Assessor's office and publishes
its own roll, and both sources below are city-only, so no county clip is needed (the
geometry layer is the city's own parcel fabric; every row has CITY = 'MINNEAPOLIS').

Sources (both City of Minneapolis, AGOL org `afSMGVsC7QlRK1kZ`, public, no token):
- Values: "Assessing Department Parcel Data 2026" — a TABLE (no geometry), one row per
  building, 132,079 rows. ASMTYEAR 2026 / TAXYR 2027 (the 2026 assessment, taxes payable 2027).
  LANDVALUE / BUILDINGVALUE / TOTALVALUE are the assessor's ESTIMATED MARKET VALUE (Minnesota
  assesses at 100% of market; class rates are applied later, to tax capacity, not here).
    https://services.arcgis.com/afSMGVsC7QlRK1kZ/arcgis/rest/services/Assessing_Department_Parcel_Data_2026/FeatureServer/0
  The PIN column is literally named "F_No_column_name_" and is "p" + the 13-digit Hennepin PID.
- Geometry: the city's parcel fabric as published inside its "TylerParkingProd" service,
  layer 8 "PARCELS" (130,985 polygons, PID unique, data last edited 2026-05-13):
    https://services.arcgis.com/afSMGVsC7QlRK1kZ/arcgis/rest/services/TylerParkingProd/FeatureServer/8
  Why not Hennepin County's own LAND_PROPERTY/MapServer/1 or the Met Council regional parcel
  layers? gis.hennepin.us, arcgis.metc.state.mn.us and gisdata.mn.gov were all unreachable from
  the environment this was built in (skill §1: county hosts are often firewalled — use an AGOL
  mirror). This layer is the city's own copy, current, complete, and keyed on the same PID.
  Older city copies (Property_Information_Map, 2018) and UMN class-project copies were rejected.

JOIN: assessor PID -> geometry PID, inner. The assessor table repeats a PID once per BUILDING
(625 PIDs, 2-6 rows) with the parcel's values BROADCAST identically on every row — asserted
below, then `first` (skill §2; summing would multiply the value). Building above-ground area is
summed across those rows.

EXEMPT: the Minneapolis assessor APPRAISES exempt property too (skill §5, St. Louis County
pattern): 7,022 ISEXEMPT='Y' parcels carry $15.7B of land value (the University of Minnesota,
parks, city/county/state, churches, the airport-commission land...). Dropped on ISEXEMPT='Y',
the assessor's own flag. UTILITY (21 taxable) is dropped as well (skill §5), and so is
COMMERCIAL RAILROAD (319 taxable, $427M land): railroad operating property in Minnesota is
valued by the state Department of Revenue and apportioned onto placeholder records, so the
"land value" is not a land value at all. 120 records are $0, the median is $0.11/sqft, and
1-55 Hennepin Ave carry $223M on 8 stacked copies of a 0.7-acre polygon (PARCELAREA 0), which
rendered at $6,900/sqft. Railroad land behaves like utility land, so it is left off.

CONDOS / CO-OPS (skill §6): Hennepin maps every condo unit, condo garage/storage unit and
co-op unit as an IDENTICAL COPY of the development's lot polygon (966 stacks, up to 1,059
copies), and each unit carries its own land and building value (distinct value records, NOT a
broadcast). So every stack of identical footprints is collapsed to ONE parcel with land and
building SUMMED (skill §2a "sum vs first": distinct records on one footprint -> sum). The
development's COMMON AREA / CO-OP MASTER record ($0) sits in the same stack and simply adds 0.
COMMON AREA / CO-OP MASTER records that are NOT in a stack (townhouse-association land,
private drives) carry $0 and are dropped rather than shipped as $0 error parcels.

Classification: from the assessor's PROPERTYTYPE (29 readable labels). There is no
surface-parking land-use code (only "Parking Garage/Ramp" building use, which is a structure
and is judged on its ratio — parcel_calculations.classify_property_refined). Surface parking
is tagged afterwards from detected lots (data/scripts/apply_parking_category.py).

Outputs:
- data/jurisidictions/data/minneapolis/minneapolis-mn-parcels.parquet
- data/jurisidictions/data/minneapolis/minneapolis-mn-parcels_YYYY_MM_DD.parquet

~125k parcels -> PMTiles + H3 (bake with --drop-remnants; the city sets hideRemnants).

Owner names are NOT shipped (OWNERNAME is read but never exported; upload_city_dev.py also
blocks owner-name columns).

COUNTY MODE (build(county=True) / --county): all of Hennepin County (27053) for build_county /
county_registry. The city's sources are Minneapolis-only, so county mode reads Hennepin County's
own tax-parcel layer (448k polygons, geometry + values on one layer, public, no token):
    https://gis.hennepin.us/arcgis/rest/services/HennepinData/LAND_PROPERTY/MapServer/1
VINTAGE DIFFERS: that layer carries the county's CURRENT tax-year values, i.e. the 2025
assessment (taxes payable 2026), not the city roll's 2026 assessment: 94% of Minneapolis PIDs
match the city's Assessing_Department_Parcel_Data_2025 table exactly, ~36% match the 2026 one.
Same semantics otherwise (estimated market value at 100%: land = sum of LAND_MV1-4, building =
sum of BLDG_MV1-4; machinery MACH_MV left out). Cached separately
(hennepin-mn-county-raw.parquet), no city clip (build_county clips to the Census county and tags
jurisdictions), written as hennepin-mn-county-parcels*.parquet. County-only differences:
- property type = the PR_TYP_NM of the component carrying the most value; Hennepin's names are
  mapped by categorize_county(). No building area, neighborhood or zoning on the layer
  (community = municipality). tax_year 2026.
- exempt: the layer has no exempt flag and publishes exempt parcels with every value at $0
  (or null); zero-value parcels are dropped (spot check: 271 of 295 zero-value Minneapolis PIDs
  are ISEXEMPT='Y' in the city roll, the rest $0 common areas / railroad). That covers public
  owners county-wide, so no owner keywords are needed (owner names are not read).
- MULTI-use parcels: up to four value components, summed.
- condo / co-op stacks collapse exactly as in city mode, on Hennepin's type names.

Link: Hennepin County's property-information page, pidresult.jsp?pid=<13-digit PID>. The County
host could not be reached from the build environment, so the link format was not live-checked.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import (add_improvement_ratio_fields, classify_property_refined,  # noqa: E402
                                 gis_area_sqft)

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "minneapolis"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "minneapolis-mn-geometry.parquet"
ROLL_CACHE = DATA_DIR / "minneapolis-mn-assessor-2026.parquet"
# County mode: its own raw cache (the whole Hennepin County parcel layer), never the city caches.
COUNTY_CACHE = DATA_DIR / "hennepin-mn-county-raw.parquet"
COUNTY_STEM = "hennepin-mn-county-parcels"

ORG = "https://services.arcgis.com/afSMGVsC7QlRK1kZ/arcgis/rest/services"
ROLL_URL = f"{ORG}/Assessing_Department_Parcel_Data_2026/FeatureServer/0"
GEOM_URL = f"{ORG}/TylerParkingProd/FeatureServer/8"
COUNTY_URL = "https://gis.hennepin.us/arcgis/rest/services/HennepinData/LAND_PROPERTY/MapServer/1"
LINK_FMT = "https://www16.co.hennepin.mn.us/pins/pidresult.jsp?pid={}"
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json, text/plain, */*"}
SQFT_PER_ACRE = 43560.0
UTM = "EPSG:26915"  # NAD83 / UTM 15N
SQM_TO_SQFT = 10.763910416709722

# Hennepin's layer splits a parcel's value over up to four property-type components.
_K = (1, 2, 3, 4)
COUNTY_FIELDS = (["OBJECTID", "PID", "HOUSE_NO", "FRAC_HOUSE_NO", "STREET_NM", "CONDO_NO", "ZIP_CD",
                  "MUNIC_CD", "MUNIC_NM", "PROPERTY_STATUS_CD",
                  "FORFEIT_LAND_IND", "CO_OP_IND", "BUILD_YR", "PARCEL_AREA", "MKT_VAL_TOT",
                  "TAXABLE_VAL_TOT", "TAX_TOT", "FEATURECODE"]
                 + [f"{c}{k}" for k in _K for c in ("PR_TYP_CD", "PR_TYP_NM", "LAND_MV", "BLDG_MV",
                                                    "MACH_MV", "TOTAL_MV")])


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def request_json(url: str, params: dict, *, timeout: int = 240, attempts: int = 5) -> dict:
    """GET with retries and backoff on timeouts, connection errors and 5xx (not on 4xx)."""
    for attempt in range(1, attempts + 1):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()
            j = r.json()
            if isinstance(j, dict) and "error" in j:
                # ArcGIS reports server-side failures inside a 200; retry those like a 5xx.
                raise requests.HTTPError(f"ArcGIS error {j['error']}", response=None)
            return j
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError, ValueError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if attempt == attempts or (status is not None and status < 500):
                raise
            wait = 15 * attempt
            log(f"  request failed ({type(e).__name__}: {e}); retry {attempt}/{attempts - 1} in {wait}s")
            time.sleep(wait)
    raise RuntimeError("unreachable")


# ── fetch (ObjectId-range pagination, cached) ──────────────────────────────────
def pull(url: str, cache: Path, geo: bool, page: int, out_fields: str = "*") -> pd.DataFrame:
    if cache.exists():
        log(f"Using cached {cache.name}")
        return gpd.read_parquet(cache) if geo else pd.read_parquet(cache)
    ids = request_json(f"{url}/query", {"where": "1=1", "returnIdsOnly": "true", "f": "json"}, timeout=120)
    oids, key = sorted(ids["objectIds"]), ids["objectIdFieldName"]
    log(f"Pulling {len(oids):,} rows from {url.split('/services/')[1]}")
    parts = []
    for i in range(0, len(oids), page):
        lo, hi = oids[i], oids[min(i + page, len(oids)) - 1]
        j = request_json(f"{url}/query", {
            "where": f"{key}>={lo} AND {key}<={hi}", "outFields": out_fields,
            "returnGeometry": str(geo).lower(), "outSR": 4326,
            "f": "geojson" if geo else "json"})
        parts.append(gpd.GeoDataFrame.from_features(j["features"], crs="EPSG:4326") if geo
                     else pd.DataFrame([f["attributes"] for f in j["features"]]))
        if (i // page) % 25 == 0:
            log(f"  {min(i + page, len(oids)):,} / {len(oids):,}")
    df = pd.concat(parts, ignore_index=True)
    df = gpd.GeoDataFrame(df, geometry="geometry", crs="EPSG:4326") if geo else df
    df.to_parquet(cache, index=False)
    log(f"  cached -> {cache.name} ({len(df):,} rows)")
    return df


# ── 1-3 (city). roll, exempt, geometry + join ─────────────────────────────────
def load_city():
    """City mode: the Minneapolis Assessor's 2026 roll joined to the city's parcel fabric.
    Returns (parcel [EPSG:4326], unmatched taxable roll rows, taxable land, taxable building)."""
    roll = pull(ROLL_URL, ROLL_CACHE, geo=False, page=1000)
    roll["pid"] = roll["F_No_column_name_"].astype(str).str.strip().str.lstrip("p")
    log(f"Roll rows: {len(roll):,}  (ASMTYEAR {roll.ASMTYEAR.unique().tolist()}, TAXYR {roll.TAXYR.unique().tolist()})")
    bad = ~roll["pid"].str.fullmatch(r"\d{13}")
    log(f"  malformed PIDs dropped: {int(bad.sum())} (land ${roll.loc[bad, 'LANDVALUE'].sum():,})")
    roll = roll[~bad].copy()

    # One row per BUILDING: the parcel's values are broadcast. Assert, then take first (skill §2).
    dup = roll[roll["pid"].duplicated(keep=False)]
    nun = dup.groupby("pid")[["LANDVALUE", "BUILDINGVALUE", "TOTALVALUE", "PROPERTYTYPE", "ISEXEMPT"]].nunique()
    log(f"  PIDs with >1 roll row (one per building): {dup.pid.nunique():,} ({len(dup):,} rows)")
    assert (nun.max(axis=1) <= 1).all(), "per-building rows carry DIFFERENT values — not a broadcast"
    bld_area = roll.groupby("pid")["ABOVEGROUNDAREA"].sum(min_count=1)
    roll = roll.drop_duplicates("pid", keep="first").set_index("pid")
    roll["bld_ar"] = bld_area
    roll = roll.reset_index()
    log(f"  unique PIDs: {len(roll):,}  land ${roll.LANDVALUE.sum():,}  bldg ${roll.BUILDINGVALUE.sum():,}")

    # ── 2. exempt + out-of-scope ───────────────────────────────────────────────
    ex = roll["ISEXEMPT"].eq("Y")
    log(f"EXEMPT (ISEXEMPT='Y') dropped: {int(ex.sum()):,} parcels, land ${roll.loc[ex, 'LANDVALUE'].sum():,}")
    log(f"  exempt by type: {roll.loc[ex, 'PROPERTYTYPE'].value_counts().head(8).to_dict()}")
    util = roll["PROPERTYTYPE"].isin(["UTILITY", "COMMERCIAL RAILROAD"]) & ~ex
    log(f"UTILITY + COMMERCIAL RAILROAD (state-assessed operating property) dropped: "
        f"{int(util.sum())} parcels, land ${roll.loc[util, 'LANDVALUE'].sum():,} "
        f"{roll.loc[util, 'PROPERTYTYPE'].value_counts().to_dict()}")
    roll = roll[~ex & ~util].copy()
    taxable_land = int(roll["LANDVALUE"].sum())
    taxable_bldg = int(roll["BUILDINGVALUE"].sum())

    # ── 3. geometry + join ─────────────────────────────────────────────────────
    geom = pull(GEOM_URL, GEOM_CACHE, geo=True, page=2000)
    geom["PID"] = geom["PID"].astype(str).str.strip()
    log(f"Geometry rows: {len(geom):,}; CITY values: {geom['CITY'].value_counts().to_dict()}")
    geom = geom[geom["PID"].str.fullmatch(r"\d{13}") & geom.geometry.notna()].copy()
    geom = _union_multi_rows(geom)
    geom = gpd.GeoDataFrame(geom[["PID", "CONDONO", "geometry"]], geometry="geometry", crs="EPSG:4326")

    parcel = geom.merge(roll, left_on="PID", right_on="pid", how="inner", validate="one_to_one")
    parcel = gpd.GeoDataFrame(parcel, geometry="geometry", crs="EPSG:4326")
    unm = roll[~roll["pid"].isin(geom["PID"])]
    log(f"Joined: {len(parcel):,} of {len(roll):,} taxable roll PIDs have a polygon")
    log(f"  taxable roll PIDs with no polygon: {len(unm):,} (land ${unm.LANDVALUE.sum():,}, "
        f"bldg ${unm.BUILDINGVALUE.sum():,}) — new plats/condos after the fabric snapshot; by type: "
        f"{unm.PROPERTYTYPE.value_counts().head(6).to_dict()}")
    return parcel, unm, taxable_land, taxable_bldg


def _union_multi_rows(geom: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    # Preflight (skill §2a): a PID on several geometry rows must be UNIONED, never deduped.
    gd = geom[geom["PID"].duplicated(keep=False)]
    log(f"  PIDs with >1 geometry row: {gd.PID.nunique()} -> unary_union")
    if len(gd):
        u = geom.groupby("PID")["geometry"].apply(lambda gs: unary_union(list(gs)))
        geom = geom.drop_duplicates("PID").set_index("PID")
        geom["geometry"] = u
        geom = geom.reset_index()
    geom["geometry"] = geom["geometry"].apply(lambda g: g if g.is_valid else g.buffer(0))
    return geom


# ── 1-3 (county). Hennepin County parcel layer, whole county ──────────────────
def load_county():
    """County mode: every parcel in Hennepin County's own tax-parcel layer (no city clip;
    build_county clips to the Census county and tags jurisdictions). Returns the same tuple as
    load_city(), with the county layer's columns renamed onto the city roll's names."""
    raw = pull(COUNTY_URL, COUNTY_CACHE, geo=True, page=2000, out_fields=",".join(COUNTY_FIELDS))
    raw = raw[[c for c in COUNTY_FIELDS if c in raw.columns] + ["geometry"]].copy()
    raw["PID"] = raw["PID"].astype(str).str.strip()
    log(f"County rows: {len(raw):,}; municipalities: {raw['MUNIC_NM'].str.strip().nunique()}")
    bad = ~raw["PID"].str.fullmatch(r"\d{13}") | raw.geometry.isna()
    log(f"  malformed PID / no geometry dropped: {int(bad.sum())}")
    raw = raw[~bad].copy()
    for c in [f"{p}{k}" for k in _K for p in ("LAND_MV", "BLDG_MV", "MACH_MV", "TOTAL_MV")]:
        raw[c] = pd.to_numeric(raw[c], errors="coerce").fillna(0)
    for k in _K:
        raw[f"PR_TYP_NM{k}"] = raw[f"PR_TYP_NM{k}"].fillna("").astype(str).str.strip()
        raw[f"PR_TYP_CD{k}"] = raw[f"PR_TYP_CD{k}"].fillna("").astype(str).str.strip()
        # ~630 valued houses carry type codes HT / HX / HY with no name: residential.
        _h = raw[f"PR_TYP_NM{k}"].eq("") & raw[f"PR_TYP_CD{k}"].isin(["HT", "HX", "HY"])
        raw.loc[_h, f"PR_TYP_NM{k}"] = "RESIDENTIAL"
    # Value = the sum of the (up to four) property-type components. Machinery (MACH_MV) is
    # left out, as the city roll's BUILDINGVALUE leaves it out.
    raw["LANDVALUE"] = sum(raw[f"LAND_MV{k}"] for k in _K)
    raw["BUILDINGVALUE"] = sum(raw[f"BLDG_MV{k}"] for k in _K)
    raw["TOTALVALUE"] = raw["LANDVALUE"] + raw["BUILDINGVALUE"]
    # The parcel's type is the component carrying the most value (component 1 when all are 0).
    tot = np.column_stack([raw[f"TOTAL_MV{k}"].to_numpy() for k in _K])
    dom = np.where(tot.max(axis=1) > 0, tot.argmax(axis=1), 0)
    nms = np.column_stack([raw[f"PR_TYP_NM{k}"].to_numpy() for k in _K])
    raw["PROPERTYTYPE"] = nms[np.arange(len(raw)), dom]
    raw["PROPERTYTYPE"] = raw["PROPERTYTYPE"].replace("", "UNKNOWN")

    # One PID on several polygons: the values are on every row (broadcast) -> first + union.
    gd = raw[raw["PID"].duplicated(keep=False)]
    if len(gd):
        nun = gd.groupby("PID")[["LANDVALUE", "BUILDINGVALUE"]].nunique()
        assert (nun.max(axis=1) <= 1).all(), "multi-polygon PIDs carry different values"
    roll_cols = [c for c in raw.columns if c != "geometry"]
    roll = raw.drop_duplicates("PID")[roll_cols].copy()
    geom = _union_multi_rows(raw[["PID", "CONDO_NO", "geometry"]].copy())

    log(f"  unique PIDs: {len(roll):,}  land ${roll.LANDVALUE.sum():,.0f}  bldg ${roll.BUILDINGVALUE.sum():,.0f}")
    log(f"  property types: {roll['PROPERTYTYPE'].value_counts().head(30).to_dict()}")

    # ── exempt + out of scope ─────────────────────────────────────────────────
    # Hennepin's public layer carries NO exempt flag and does not publish exempt values: an
    # exempt parcel has every LAND/BLDG/TOTAL component at 0 (MKT_VAL_TOT 0) or null. Checked
    # against the Minneapolis assessor's 2025 roll on 295 random zero-value Minneapolis PIDs:
    # 271 ISEXEMPT='Y', the rest $0 common areas and railroad. So zero value = exempt (or $0
    # association land), dropped. This covers every government owner (city, county, state,
    # school / park / watershed districts, Met Council, MAC) county-wide without owner keywords.
    # TAXABLE_VAL_TOT 0 with a market value is NOT exempt (disabled-veteran / homestead market
    # value exclusions; ~490 homes) and is kept.
    ex = roll["TOTALVALUE"].le(0) | roll["MKT_VAL_TOT"].isna()
    log(f"EXEMPT / zero-value dropped: {int(ex.sum()):,} parcels "
        f"(by type: {roll.loc[ex, 'PROPERTYTYPE'].value_counts().head(8).to_dict()})")
    util = roll["PROPERTYTYPE"].str.contains("RAILROAD|UTILITY", regex=True) & ~ex
    log(f"UTILITY + RAILROAD (state-assessed operating property) dropped: {int(util.sum())} parcels, "
        f"land ${roll.loc[util, 'LANDVALUE'].sum():,.0f} {roll.loc[util, 'PROPERTYTYPE'].value_counts().to_dict()}")
    roll = roll[~ex & ~util].copy()
    taxable_land = int(roll["LANDVALUE"].sum())
    taxable_bldg = int(roll["BUILDINGVALUE"].sum())

    # Columns the shared steps below read, under the city roll's names.
    roll["pid"] = roll["PID"]
    roll["bld_ar"] = np.nan  # the county layer has no building area
    hn = pd.to_numeric(roll["HOUSE_NO"], errors="coerce")
    addr = (hn.astype("Int64").astype(str).replace("<NA>", "") + " "
            + roll["FRAC_HOUSE_NO"].fillna("").astype(str).str.strip() + " "
            + roll["STREET_NM"].fillna("").astype(str).str.strip())
    roll["ADDRESSFORMATTED"] = addr.str.replace(r"\s+", " ", regex=True).str.strip()
    roll.loc[hn.fillna(0).le(0), "ADDRESSFORMATTED"] = roll["STREET_NM"].fillna("").astype(str).str.strip()
    roll["NEIGHBORHOOD"] = ""
    roll["COMMUNITY"] = roll["MUNIC_NM"].fillna("").astype(str).str.strip()
    roll["ZONING"] = ""
    roll["PARCELAREA"] = np.nan  # PARCEL_AREA's unit is not documented on the layer; not used

    parcel = geom.merge(roll.drop(columns=["PID"]), left_on="PID", right_on="pid", how="inner",
                        validate="one_to_one")
    parcel = gpd.GeoDataFrame(parcel, geometry="geometry", crs="EPSG:4326").rename(columns={"CONDO_NO": "CONDONO"})
    unm = roll.iloc[0:0]
    log(f"Kept {len(parcel):,} taxable parcels")
    return parcel, unm, taxable_land, taxable_bldg


# ── 4. condo / co-op stacks -> one parcel per footprint, values SUMMED ─────────
CONDO_TYPES = {"RESIDENTIAL 1 UNIT - CONDOMINIUM", "RESIDENTIAL CONDOMINIUM GARAGE/MISC",
               "RESIDENTIAL 1 UNIT - CO-OP", "RESIDENTIAL CO-OP MASTER", "COMMON AREA"}
ASSOC_TYPES = ["COMMON AREA", "RESIDENTIAL CO-OP MASTER"]
# Hennepin County's property-type names for the same things (county mode).
COUNTY_CONDO_TYPES = {"CONDOMINIUM", "CONDO GARAGE/MISCELLANEOUS", "COMMON AREA", "COOPERATIVE HOUSING"}
COUNTY_ASSOC_TYPES = ["COMMON AREA"]


def collapse_stacks(parcel, unm, taxable_land, taxable_bldg, condo_types, assoc_types, coop_pat="CO-OP"):
    pu = parcel.to_crs(UTM)
    rp = pu.geometry.representative_point()
    pu["_sqm"] = pu.geometry.area
    pu["_stack"] = (rp.x.round(1).astype(str) + "," + rp.y.round(1).astype(str) + ","
                    + pu["_sqm"].round(0).astype(str))
    vc = pu["_stack"].value_counts()
    stacked = pu["_stack"].map(vc).gt(1)
    log(f"Stacked identical footprints: {int((vc > 1).sum()):,} stacks holding {int(stacked.sum()):,} "
        f"records (max {int(vc.max())}); types: "
        f"{pu.loc[stacked, 'PROPERTYTYPE'].value_counts().head(8).to_dict()}")

    single = pu[~stacked].copy()
    single["n_units"] = 1
    rows = []
    for key, grp in pu[stacked].groupby("_stack", sort=False):
        vals = grp[grp["TOTALVALUE"].fillna(0) > 0]
        lead = (vals if len(vals) else grp).sort_values("TOTALVALUE", ascending=False).iloc[0].to_dict()
        lead["LANDVALUE"] = float(grp["LANDVALUE"].sum())
        lead["BUILDINGVALUE"] = float(grp["BUILDINGVALUE"].sum())
        lead["TOTALVALUE"] = float(grp["TOTALVALUE"].sum())
        lead["bld_ar"] = float(grp["bld_ar"].sum())
        lead["n_units"] = int(len(grp))
        lead["geometry"] = unary_union(list(grp.geometry.values)).buffer(0)
        # dominant use among the VALUED units (garage units are tiny, so weight by value)
        w = (vals if len(vals) else grp).groupby("PROPERTYTYPE")["TOTALVALUE"].sum()
        lead["PROPERTYTYPE_STACK"] = w.idxmax() if len(w) else lead["PROPERTYTYPE"]
        lead["_stack_kind"] = ("coop" if grp["PROPERTYTYPE"].str.contains(coop_pat).any()
                               else "condo" if grp["PROPERTYTYPE"].isin(condo_types).any()
                               else "other")
        rows.append(lead)
    merged = gpd.GeoDataFrame(rows, geometry="geometry", crs=UTM)
    log(f"  -> {len(merged):,} stack parcels: {merged['_stack_kind'].value_counts().to_dict()}")
    oth = merged[merged["_stack_kind"].eq("other")]
    if len(oth):
        log(f"  non-condo stacks (distinct PIDs sharing one footprint, values summed): {len(oth)}; "
            f"types {oth['PROPERTYTYPE_STACK'].value_counts().head(5).to_dict()}")
    single["PROPERTYTYPE_STACK"] = single["PROPERTYTYPE"]
    single["_stack_kind"] = ""
    parcel = gpd.GeoDataFrame(pd.concat([single, merged], ignore_index=True), geometry="geometry", crs=UTM)
    assert int(parcel["LANDVALUE"].sum()) + int(unm["LANDVALUE"].sum()) == taxable_land, "land not conserved"
    assert int(parcel["BUILDINGVALUE"].sum()) + int(unm["BUILDINGVALUE"].sum()) == taxable_bldg

    # Free-standing $0 association land (common area / co-op master not under any units).
    ca0 = parcel["PROPERTYTYPE_STACK"].isin(assoc_types) & \
        parcel["TOTALVALUE"].fillna(0).eq(0)
    log(f"Free-standing $0 common-area / co-op-master parcels dropped: {int(ca0.sum())}")
    parcel = parcel[~ca0].copy()

    # Overlap check: a valued parcel lying inside another (not identical) footprint is double land.
    _rp = gpd.GeoDataFrame(geometry=parcel.geometry.representative_point(), crs=UTM)
    _hits = gpd.sjoin(_rp, parcel[["geometry"]], predicate="within")
    _hits = _hits[_hits.index != _hits["index_right"]]
    log(f"Parcels whose point falls inside ANOTHER shipped parcel: {_hits.index.nunique():,}")
    return parcel.to_crs("EPSG:4326")


# ── 5. classification ──────────────────────────────────────────────────────────
def categorize(pt: str, kind: str, bld: float) -> str:
    pt = str(pt or "").upper()
    if kind == "coop" or "CO-OP" in pt:
        return "Co-op"
    if kind == "condo" or "CONDOMINIUM" in pt:
        return "Condominium"
    if pt.startswith("VACANT LAND - INDUSTRIAL"):
        return "Vacant Industrial"
    if pt.startswith("VACANT LAND - COMMERCIAL"):
        return "Vacant Commercial"
    if pt.startswith("VACANT LAND"):
        return "Vacant Residential"
    if pt.startswith("RESIDENTIAL 1 UNIT"):
        return "Single Family"
    if pt in ("RESIDENTIAL 2 UNITS", "RESIDENTIAL 3 UNITS"):
        return "Residential 2-3 Units"
    if pt in ("APARTMENT", "FRATERNITY/SORORITY HOUSING"):
        return "Multifamily"
    if pt.startswith("MIXED USE"):
        return "Mixed Use"
    if pt in ("COMMERCIAL", "MEDICAL CARE FACILITY"):
        return "Commercial"
    if pt == "INDUSTRIAL":
        return "Industrial"
    if pt == "COMMERCIAL RAILROAD":
        return "Railroad"
    if pt == "FARM":
        return "Agricultural / Rural"
    if pt == "RESIDENTIAL MISC STRUCTURE":
        return "Residential Accessory"
    if pt == "COMMON AREA":
        return "Common Area"
    return "Other"


def categorize_county(pt: str, kind: str, bld: float) -> str:
    """Hennepin County property-type names (PR_TYP_NM) -> the city build's categories."""
    pt = str(pt or "").upper()
    if kind == "coop" or "COOPERATIVE" in pt:
        return "Co-op"
    if kind == "condo" or "CONDO" in pt:
        return "Condominium"
    if pt in ("LAND - INDUSTRIAL", "LAND-INDUSTRIAL"):
        return "Vacant Industrial"
    if pt == "LAND-COMMERCIAL":
        return "Vacant Commercial"
    if pt.startswith("VACANT LAND"):
        return "Vacant Residential"
    if pt in ("RESIDENTIAL", "TOWNHOUSE", "RESIDENTIAL-ZERO LOT LINE", "SEASONAL-RESIDENTIAL REC"):
        return "Single Family"
    if pt in ("RESIDENTIAL-TWO UNIT", "TRIPLEX"):
        return "Residential 2-3 Units"
    if pt in ("APARTMENT", "LOW INCOME RENTAL", "SORORITY/FRATERNITY HOUSING"):
        return "Multifamily"
    if pt.startswith("COMMERCIAL") or pt in ("MED/CARE FACILITY", "MARINA", "GOLF COURSE",
                                             "SEASONAL LAKESHORE RESTAURANT", "SOCIAL CLUB"):
        return "Commercial"
    if pt.startswith("INDUSTRIAL"):
        return "Industrial"
    if pt == "RAILROAD":
        return "Railroad"
    if pt.startswith("FARM") or pt.startswith("AG "):
        return "Agricultural / Rural"
    if pt == "COMMON AREA":
        return "Common Area"
    return "Other"


def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """Minneapolis parcels. county=True: all of Hennepin County (27053) from the county's own
    tax-parcel layer (2025 assessment, taxes payable 2026), no city clip, for build_county /
    county_registry. write=False returns the frame without saving."""
    if county:
        parcel, unm, taxable_land, taxable_bldg = load_county()
        parcel = collapse_stacks(parcel, unm, taxable_land, taxable_bldg, COUNTY_CONDO_TYPES, COUNTY_ASSOC_TYPES,
                                 coop_pat="COOPERATIVE")
        cat_fn = categorize_county
    else:
        parcel, unm, taxable_land, taxable_bldg = load_city()
        parcel = collapse_stacks(parcel, unm, taxable_land, taxable_bldg, CONDO_TYPES, ASSOC_TYPES)
        cat_fn = categorize

    parcel["property_land_use_category"] = [cat_fn(p, k, b) for p, k, b in zip(
        parcel["PROPERTYTYPE_STACK"], parcel["_stack_kind"], parcel["BUILDINGVALUE"])]
    parcel["exemption_flag"] = 0  # exempt parcels were dropped above on the assessor's own flag

    # ── 6. canonical fields ────────────────────────────────────────────────────
    log("Computing geodesic areas...")
    parcel["geom_area_sqft"] = parcel["geometry"].apply(gis_area_sqft)
    parcel.loc[parcel["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    _src = pd.to_numeric(parcel["PARCELAREA"], errors="coerce").where(parcel["n_units"].eq(1))
    _r = (parcel["geom_area_sqft"] / _src.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan)
    log(f"Area cross-check vs assessor PARCELAREA: median {_r.median():.4f}, "
        f"off by >5%: {int((_r.sub(1).abs() > 0.05).sum()):,} of {int(_r.notna().sum()):,}")
    parcel["land_area_sqft"] = parcel["geom_area_sqft"]
    parcel["area_source"] = "gis"
    parcel["land_area_acres"] = parcel["land_area_sqft"] / SQFT_PER_ACRE
    parcel["likely_remnant"] = (parcel["land_area_sqft"] < 500).astype(int)

    parcel["land_value"] = parcel["LANDVALUE"].astype(float)
    parcel["improvement_value"] = parcel["BUILDINGVALUE"].astype(float)
    parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]
    den = parcel["land_area_sqft"].replace(0, np.nan)
    parcel["full_market_value_per_sqft"] = parcel["full_market_value"] / den
    parcel["land_value_per_sqft"] = parcel["land_value"] / den
    parcel["improvement_value_per_sqft"] = parcel["improvement_value"] / den
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value", improvement_col="improvement_value")

    parcel["property_land_use_refined"] = classify_property_refined(
        parcel, sf_cutoff=0.67, other_cutoff=0.50,
        exclude_categories=("Railroad", "Agricultural / Rural", "Common Area", "Other"),
        category_col="property_land_use_category",
        land_col="land_value", improvement_col="improvement_value",
        bld_ar_col="bld_ar", fetch_footprints=False)

    parcel["parcel_id"] = parcel["PID"]
    parcel["link"] = parcel["PID"].map(LINK_FMT.format)
    parcel["address"] = parcel["ADDRESSFORMATTED"].fillna("").astype(str).str.strip()
    parcel.loc[parcel["n_units"].gt(1), "address"] = parcel["address"].str.replace(
        r"\s+(UNIT|#)\s*\S+$", "", regex=True)
    parcel["neighborhood"] = parcel["NEIGHBORHOOD"].fillna("").astype(str).str.title()
    parcel["community"] = parcel["COMMUNITY"].fillna("").astype(str).str.title()
    parcel["zoning"] = parcel["ZONING"].fillna("").astype(str)
    parcel["assessor_property_type"] = parcel["PROPERTYTYPE_STACK"].fillna("").astype(str).str.title()
    parcel["n_condo_units"] = parcel["n_units"].astype(int)
    parcel["tax_year"] = 2026 if county else 2027

    # ── 7. export ──────────────────────────────────────────────────────────────
    COLUMNS = ["geometry", "parcel_id", "address", "neighborhood", "community", "zoning",
               "assessor_property_type", "n_condo_units", "tax_year",
               "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
               "likely_remnant"]
    final = parcel[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final["geometry"] = final["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326")
    assert not final["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    if write:
        # County mode writes under a county name so the shipped city parquet is untouched.
        stem = COUNTY_STEM if county else "minneapolis-mn-parcels"
        out = DATA_DIR / f"{stem}.parquet"
        final.to_parquet(out, index=False)
        final.to_parquet(DATA_DIR / f"{stem}_{datetime.now().strftime('%Y_%m_%d')}.parquet", index=False)
        log(f"SAVED {out} | rows {len(final):,}")
    else:
        log(f"rows {len(final):,} (not written)")
    log(f"land ${final.current_full_land_value.sum():,.0f}  impr ${final.improvement_value.sum():,.0f}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"likely_remnant: {int(final['likely_remnant'].sum()):,}")

    # ── §6a smoke alarms ───────────────────────────────────────────────────────
    log("--- condo/stub smoke alarms (skill §6a) ---")
    a = parcel["geom_area_sqft"]
    lv = pd.to_numeric(final["land_value_per_sqft"], errors="coerce")
    log(f"  footprint sqft p1/p5/p10: {[round(a.quantile(q)) for q in (.01, .05, .10)]}")
    log(f"  sub-500 / sub-1000 sqft footprints: {int((a < 500).sum()):,} / {int((a < 1000).sum()):,}")
    log(f"  land $/sqft p50/p95/p99/max: ${lv.median():,.2f} / ${lv.quantile(.95):,.2f} / "
        f"${lv.quantile(.99):,.2f} / ${lv.max():,.2f}")
    for cat in ("Condominium", "Co-op", "Single Family", "Commercial"):
        s = lv[final["property_land_use_category"].eq(cat)]
        log(f"    {cat:14s} land $/sqft p50 ${s.median():,.2f}  p99 ${s.quantile(.99):,.2f}")
    rp = final.geometry.representative_point()
    vc = (rp.x.round(5).astype(str) + "," + rp.y.round(5).astype(str)).value_counts()
    log(f"  stacked clusters: {int((vc > 1).sum())}, max stack: {int(vc.max())}")
    holes = final.geometry.apply(lambda g: 0 if g is None else sum(
        len(p.interiors) for p in (g.geoms if g.geom_type == "MultiPolygon" else [g])))
    log(f"  parcels with interior rings (holes): {int((holes > 0).sum()):,}")
    log(f"  zero land value (renders as gp-error): "
        f"{int((final['current_full_land_value'].fillna(0) <= 0).sum()):,}")
    top = final.sort_values("land_value_per_sqft", ascending=False).head(10)
    for r in top.itertuples():
        log(f"    top $/sqft: {r.parcel_id} {r.address[:30]:30s} {r.property_land_use_category:14s} "
            f"{r.land_area_acres * SQFT_PER_ACRE:9,.0f} sqft  ${r.land_value_per_sqft:,.0f}/sqft")
    log(f"  bounds: {[round(v, 4) for v in final.total_bounds]}")
    log("DONE")
    return final


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the Minneapolis canonical parcel parquet.")
    ap.add_argument("--county", action="store_true",
                    help=f"All of Hennepin County (no city clip); writes {COUNTY_STEM}.parquet")
    args = ap.parse_args()
    build(county=args.county, write=True)


if __name__ == "__main__":
    main()
