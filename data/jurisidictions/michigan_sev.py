#!/usr/bin/env python3
"""Michigan counties that publish total value only: Kent (26081) and Genesee (26049).

Both counties' open parcel layers carry State Equalized Value (SEV) for every parcel but NO land
value. SEV is 50% of true cash value (Const. art. IX §3; MCL 211.27a), so total value = 2 x SEV.
Land value is never estimated here. The bakes are `combined_value_only` (the Oslo convention):
`current_full_land_value` and `land_value_per_sqft` hold TOTAL property value, and the app says
"total assessed value", never "land value". Local assessors do keep a land value per parcel; once
a county-wide roll is obtained (as for Wayne, run_wayne.py), join it on the parcel number, fill in
the real land/improvement columns and drop `combined_value_only` from the bake.

Vacant parcels are NOT used as a land-value shortcut: in Flint, where the city publishes both,
2 x SEV is within 2% of the assessor's land value on only a third of vacant residential parcels.

Kent: ParcelsPublicView on gis.kentcountymi.gov (232k rows, all 30 assessing units, no owner
fields on the layer). It has no exemption field; a parcel with SEV 0 pays no property tax on the
ad valorem roll and is dropped as exempt. That also drops special-act parcels whose ad valorem SEV
is 0. Condo units repeat their complex's polygon, so identical polygons are collapsed to one and
their SEVs summed; `units` says how many records a polygon holds.

Genesee: run_flint county mode (the City of Flint's layer inside Flint, the county-wide
Parcels2025County layer elsewhere), with Flint's land value replaced by total value so the whole
county is on one basis. Flint's real land values stay in the frozen `flintmetro` bake (v-flint).
"""
from __future__ import annotations

import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import gis_area_sqft  # noqa: E402
from run_flint import SQFT_PER_ACRE, county_categorize, log, request_json  # noqa: E402

KENT_URL = ("https://gis.kentcountymi.gov/agisprod/rest/services/ParcelsPublicView/"
            "FeatureServer/0/query")
KENT_FIELDS = ("OBJECTID,PNUM,PROPERTYADDRESS,PROPERTYCLASS,SEVTRIBUNAL1,CONDO_FLAG,HYDRO_FLAG,"
               "INROW_FLAG,RAILRDROW_FLAG,COMMONELEMENT_FLAG")
NON_PARCEL_FLAGS = ("HYDRO_FLAG", "INROW_FLAG", "RAILRDROW_FLAG", "COMMONELEMENT_FLAG")
PAGE = 2000

COLUMNS = ["geometry", "parcel_number", "address", "units", "exemption_flag",
           "property_land_use_category", "property_land_use_refined", "state_equalized_value",
           "current_full_land_value", "land_value_per_sqft", "land_area_acres", "area_source",
           "likely_remnant", "link"]


def total_value_columns(p: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Canonical combined-value columns from geometry + state_equalized_value + category."""
    p = p.copy()
    bad = ~p.geometry.is_valid
    p.loc[bad, "geometry"] = p.loc[bad, "geometry"].buffer(0)
    area = p.geometry.apply(gis_area_sqft)
    area = area.where(area >= 1)
    p["current_full_land_value"] = 2.0 * p["state_equalized_value"]  # TOTAL value, see module doc
    p["land_value_per_sqft"] = p["current_full_land_value"] / area
    p["land_area_acres"] = area / SQFT_PER_ACRE
    p["area_source"] = "gis"
    p["likely_remnant"] = (area < 500).astype(int)
    p["exemption_flag"] = 0  # exempt parcels are already dropped
    # Without a land/building split only the assessor's own class can say Vacant.
    p["property_land_use_refined"] = np.where(
        p["property_land_use_category"].str.contains("Vacant"), "Vacant", None)
    p["link"] = None  # no stable per-parcel page in either county
    return p[COLUMNS]


def fetch_kent(cache: Path) -> gpd.GeoDataFrame:
    if cache.exists():
        log(f"Using cached parcels: {cache.name}")
        return gpd.read_parquet(cache)
    total = request_json(KENT_URL, {"where": "1=1", "returnCountOnly": "true", "f": "json"})["count"]
    pages, off = [], 0
    while off < total:
        feats = request_json(KENT_URL, {
            "where": "1=1", "outFields": KENT_FIELDS, "returnGeometry": "true", "outSR": 4326,
            "f": "geojson", "orderByFields": "OBJECTID", "resultOffset": off,
            "resultRecordCount": PAGE}).get("features", [])
        if not feats:
            break
        pages.append(gpd.GeoDataFrame.from_features(feats, crs=4326))
        off += len(feats)
    raw = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs=4326)
    if len(raw) != total or raw["OBJECTID"].duplicated().any():
        raise RuntimeError(f"Kent: fetched {len(raw):,} rows of {total:,}")
    cache.parent.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(cache, index=False)
    return raw


def collapse_stacks(p: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """One row per distinct polygon: SEV summed, class and address from the largest record."""
    p = p.assign(_g=p.geometry.normalize().to_wkb()).sort_values(
        ["state_equalized_value", "parcel_number"], ascending=[False, True])
    grp = p.groupby("_g", sort=False)
    out = p.drop_duplicates("_g").set_index("_g")
    out["state_equalized_value"] = grp["state_equalized_value"].sum()
    out["units"] = grp.size()
    return gpd.GeoDataFrame(out.reset_index(drop=True), geometry="geometry", crs=p.crs)


def kent_parcels(raw: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Kent layer rows -> taxable parcels in canonical combined-value form."""
    raw = raw.copy()
    raw["pc"] = pd.to_numeric(raw["PROPERTYCLASS"].astype(str).str.strip(), errors="coerce")
    # A parcel number on several rows is one record drawn in pieces: value once, geometry unioned.
    dup = raw["PNUM"].duplicated(keep=False)
    if (raw[dup].groupby("PNUM")["SEVTRIBUNAL1"].nunique() > 1).any():
        raise ValueError("Kent: repeated parcel number with different SEVs")
    pieces = raw[dup].groupby("PNUM")["geometry"].apply(lambda g: unary_union(list(g)))
    raw = raw.drop_duplicates("PNUM").set_index("PNUM", drop=False)
    raw.loc[pieces.index, "geometry"] = gpd.GeoSeries(pieces, crs=4326)

    flagged = raw[list(NON_PARCEL_FLAGS)].eq("Yes").any(axis=1)
    untaxed = raw["SEVTRIBUNAL1"].fillna(0) <= 0
    log(f"Kent: {len(raw):,} parcel numbers; dropped {int((untaxed & ~flagged).sum()):,} with SEV 0 "
        f"(exempt) and {int(flagged.sum()):,} water / right-of-way / common-element records "
        f"(SEV ${raw.loc[flagged, 'SEVTRIBUNAL1'].sum():,.0f})")
    raw = raw[~flagged & ~untaxed]
    p = gpd.GeoDataFrame({
        "geometry": raw.geometry, "parcel_number": raw["PNUM"],
        "address": raw["PROPERTYADDRESS"].astype(str).str.split().str.join(" "),
        "state_equalized_value": raw["SEVTRIBUNAL1"].astype(float),
        "property_land_use_category": [
            county_categorize(pc, "Condo" if c == "Yes" else "", "")
            for pc, c in zip(raw["pc"], raw["CONDO_FLAG"])],
    }, geometry="geometry", crs=4326).reset_index(drop=True)
    sev = p["state_equalized_value"].sum()
    p = collapse_stacks(p)
    assert abs(p["state_equalized_value"].sum() - sev) < 1
    log(f"Kent: {len(p):,} polygons ({int((p['units'] > 1).sum()):,} hold several units), "
        f"total value ${2 * sev:,.0f}")
    return total_value_columns(p)


def build_kent(data_dir: Path) -> gpd.GeoDataFrame:
    return kent_parcels(fetch_kent(Path(data_dir) / "kent-mi-parcels-raw.parquet"))


def build_genesee(data_dir: Path) -> gpd.GeoDataFrame:
    import run_flint
    p = run_flint.build(county=True, write=False)
    zero = p["state_equalized_value"].fillna(0) <= 0
    log(f"Genesee: dropped {int(zero.sum()):,} taxable-flagged parcels with no SEV")
    p = p[~zero].copy()
    p["units"] = 1
    return total_value_columns(p)
