"""Legacy city parquets as finished-frame county sources (county_registry._legacy_frame).

A legacy city's canonical parquet (run_<city>.py output: exempt dropped, EPSG:4326) is already
valued and categorised. Two things are fixed on the way into a county:

* `land_area_acres` is filled from geodesic area when the legacy file lacks it (the frontend
  derives every per-sqft rate from it).
* Stacked identical polygons are collapsed. Several legacy builds (Baltimore, Denver,
  Charlottesville...) keep each condo unit as its own row on the shared lot polygon, so the lot's
  acreage is counted once per unit (Denver: 360k acres summed vs 40k real) and each unit's value
  sits on the whole lot. The add-city rule is to merge units onto their lot: values summed, the
  rates recomputed on the lot's area, `condo_units` = rows merged. Category is the largest row's.
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))  # repo root, for the `data.` package
from data.parcel_calculations import add_improvement_ratio_fields, gis_area_sqft  # noqa: E402
from data.parquet_registry import resolve_city  # noqa: E402

CACHE = HERE / "data" / "legacy"
DEV_BLOB = "https://landeconomics.blob.core.windows.net/parquets-dev"
SUMMED = ("current_full_land_value", "improvement_value", "full_market_value")


def log(msg: str) -> None:
    print(msg, flush=True)


def fetch(city_key: str) -> gpd.GeoDataFrame:
    name = resolve_city(city_key).canonical_filename
    path = CACHE / name
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(f"{DEV_BLOB}/{name}", headers={"x-ms-version": "2021-08-06"})
        path.write_bytes(urllib.request.urlopen(req, timeout=600).read())
    return gpd.read_parquet(path).to_crs(4326)


def collapse_stacked(g: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    key = g.geometry.to_wkb()
    stacked = key.duplicated(keep=False)
    if not stacked.any():
        return g
    g = g.assign(_k=key.values)
    solo, multi = g[~stacked], g[stacked]
    # The row carrying the most value speaks for the lot (category, link, address...).
    order = multi[[c for c in SUMMED if c in multi]].fillna(0).sum(axis=1)
    lead = multi.loc[order.sort_values(ascending=False).index].drop_duplicates("_k").set_index("_k")
    sums = multi.groupby("_k")[[c for c in SUMMED if c in multi]].sum(min_count=1)
    lead[sums.columns] = sums
    lead["condo_units"] = multi.groupby("_k").size()
    merged = gpd.GeoDataFrame(lead.reset_index(drop=True), geometry="geometry", crs=g.crs)
    log(f"  collapsed {len(multi):,} stacked rows onto {len(merged):,} lots "
        f"(land ${multi['current_full_land_value'].sum():,.0f} kept)")
    out = pd.concat([solo.drop(columns="_k"), merged], ignore_index=True)
    return gpd.GeoDataFrame(out, geometry="geometry", crs=g.crs)


def build(city_key: str) -> gpd.GeoDataFrame:
    g = fetch(city_key)
    if "exemption_flag" in g and g["exemption_flag"].fillna(0).astype(int).ne(0).any():
        g = g[g["exemption_flag"].fillna(0).astype(int).eq(0)]
    if "land_area_acres" not in g:
        g["land_area_acres"] = g.geometry.apply(gis_area_sqft).replace(0, np.nan) / 43560.0
        g["area_source"] = "gis"
    before = len(g)
    g = collapse_stacked(g)
    if len(g) != before:
        sqft = (g["land_area_acres"] * 43560.0).replace(0, np.nan)
        g["land_value_per_sqft"] = g["current_full_land_value"] / sqft
        if "improvement_value" in g:
            g["improvement_value_per_sqft"] = g["improvement_value"] / sqft
        if "full_market_value" in g:
            g["full_market_value_per_sqft"] = g["full_market_value"] / sqft
        if "improvement_value" in g:
            g = add_improvement_ratio_fields(g, land_col="current_full_land_value",
                                             improvement_col="improvement_value")
    return g
