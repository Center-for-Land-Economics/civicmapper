#!/usr/bin/env python3
"""DeKalb County, GA (FIPS 13089) canonical parcels for the ``atlantametro`` bake.

County-first (docs/county-primitive.md): DeKalb is the second county of the Atlanta bake (the
City of Atlanta spans Fulton and DeKalb). Run through the registry:

    python build_county.py 13089

SOURCES (public, no token, DeKalb GIS on ArcGIS Online):
- Values + geometry: "Tax Parcels 2025", the county's yearly roll snapshot. One row per
  ParcelID with LAND_VALUE / BLDG_VALUE (appraised, i.e. fair market; Georgia taxes 40% of
  it), PROPERTY_CLASS, LANDUSECODE, COMAREA and unit numbers. TAXYR = 2025 on every valued row.
    https://services2.arcgis.com/IxVN2oUE9EYLSnPE/arcgis/rest/services/Tax_Parcels_2025/FeatureServer/0
- Addresses: "Tax Parcels Current" (TaxParcelsOD), joined on ParcelID. That layer holds the
  2026 roll's TOTAL appraised value but leaves LNDVALUE empty on every row, so it cannot give a
  land/building split; that is why the bake uses 2025 values for DeKalb (user decision,
  2026-12-18). Switch YEAR to 2026 once DeKalb publishes "Tax Parcels 2026".
    https://services2.arcgis.com/IxVN2oUE9EYLSnPE/arcgis/rest/services/TaxParcelsOD/FeatureServer/0
  Owner / mailing fields are not requested from either layer.

GRAIN (skill §2 / §2a): one roll record per ParcelID. 25 ParcelIDs are drawn as two polygons
carrying identical values: a broadcast, so the pieces are unioned and `first` is taken
(asserted). Rows with no ParcelID or no roll record (959, mostly unnumbered "NO ID" slivers and
right-of-way) carry no value and are dropped.

CONDOS (skill §6 / §6b): DeKalb draws every condo unit (land use 106 residential, 355/356
commercial) as its own unit outline (~900 sq ft) carrying a land share of $29k-$75k, so units
read ~10x their neighbours' land $/sq ft. Units of one building are stacked on the identical
outline (2,358 stacks, up to 172 units). The development's ground is a separate PROPERTY_CLASS
R9 common-area parcel at ~$0 that surrounds the unit outlines. The merge:
  1. sum every unit stacked on an identical polygon (distinct per-unit values: sum, not first);
  2. cluster unit outlines within 20 m of each other inside one tax block (ParcelID prefix);
  3. merge each cluster DOWN onto the common-area parcels within 5 m of it, filling the holes
     the unit outlines punch in them; clusters that share a common parcel are one development
     (one common lot often surrounds buildings further apart than 20 m). Values are summed
     (units + the commons' nominal values).
  Clusters with no common-area parcel keep the union of their unit outlines.
Any other records stacked on one identical polygon (townhome units drawn on one footprint,
apartment phases, undivided interests) are summed onto it (skill §10).
Townhomes (land use 107) drawn on their own lots are fee-simple lots with their own land price and stay as drawn, as
Wake's footprint townhome lots do (published as the assessor values them, §6c').

EXEMPT (exemption_flag = 1, dropped by the bake): PROPERTY_CLASS E* (DeKalb appraises exempt
property, so a land-use test would leave it in), and R9 common areas left over after the
condo merge (HOA land assessed at ~$0, which otherwise maps as acres of Vacant). Utility
classes (U*) and land use 7xx are categorised Utility and dropped.

AREA: StatedArea mirrors the polygon (in square feet whatever its unit label), so there is no\nindependent roll acreage to check shapes against. Instead, the singularity sweep hides records\ndrawn on slivers (< 1,000 sq ft at >= 4x their neighbourhood), except condos and townhomes.
"""
from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
sys.path.append(str(Path(__file__).resolve().parent))

YEAR = 2025
ORG = "https://services2.arcgis.com/IxVN2oUE9EYLSnPE/arcgis/rest/services"
ROLL_LAYER = f"{ORG}/Tax_Parcels_{YEAR}/FeatureServer/0"
CURRENT_LAYER = f"{ORG}/TaxParcelsOD/FeatureServer/0"
DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "dekalb"
GEOM_CACHE = DATA_DIR / f"dekalb-ga-parcels-{YEAR}-raw.parquet"
ADDR_CACHE = DATA_DIR / "dekalb-ga-current-addresses.parquet"
# The per-parcel deep link on DeKalb's appraisal search could not be verified from the build
# environment, so the popup links to the search page (as Gwinnett does) rather than a guess.
SEARCH_URL = "https://dekalbcountyga.gov/departments/property-appraisal/property-search-and-values"
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json, */*"}
ROLL_FIELDS = ("OBJECTID,ParcelID,StatedArea,StatedAreaUnit,COMAREA,LEGAL_UNIT_NUMBER,TAXYR,"
               "STATUS,PROPERTY_CLASS,LANDUSECODE,APPRAISED_VALUE,LAND_VALUE,BLDG_VALUE")
ADDR_FIELDS = "OBJECTID,PARCELID,SITEADDRESS,CITY,ZIP"
CHUNK = 1000
SQFT_PER_ACRE = 43560.0
UTM = 32616  # UTM 16N

CONDO_CODES = {"106", "355", "356"}
CLUSTER_M = 20.0   # unit outlines this close (same tax block) are one development
COMMON_M = 5.0     # a common-area parcel this close to a development's units is its ground
COMMON_MAX_RATIO = 40.0  # ...unless it is more than this many times the units' outlines


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def _post(url, data, *, timeout=300):
    for attempt in range(6):
        try:
            r = requests.post(f"{url}/query", data=data, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            body = r.json()
            if "error" in body:
                raise RuntimeError(str(body["error"])[:300])
            return body
        except Exception as exc:  # noqa: BLE001
            log(f"  retry {attempt + 1}: {type(exc).__name__}: {str(exc)[:200]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"DeKalb query failed: {url}")


def _pull(url, fields, *, geometry: bool):
    ids = sorted(_post(url, {"where": "1=1", "returnIdsOnly": "true", "f": "json"})["objectIds"])
    chunks = [ids[i:i + CHUNK] for i in range(0, len(ids), CHUNK)]
    log(f"Pulling {len(ids):,} rows in {len(chunks)} chunks from {url.split('/services/')[1]}")

    def one(object_ids):
        body = _post(url, {"objectIds": ",".join(map(str, object_ids)), "outFields": fields,
                           "returnGeometry": str(geometry).lower(), "outSR": 4326,
                           "f": "geojson" if geometry else "json"})
        feats = body.get("features", [])
        if len(feats) != len(object_ids):
            raise RuntimeError(f"{len(feats)} of {len(object_ids)} rows returned")
        if geometry:
            return gpd.GeoDataFrame.from_features(feats, crs=4326)
        return pd.DataFrame([f["attributes"] for f in feats])

    with ThreadPoolExecutor(6) as ex:
        parts = list(ex.map(one, chunks))
    out = pd.concat(parts, ignore_index=True)
    assert len(out) == len(ids), f"pulled {len(out):,} of {len(ids):,}"
    return out


def fetch() -> tuple[gpd.GeoDataFrame, pd.DataFrame]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if GEOM_CACHE.exists():
        log(f"Using cached DeKalb {YEAR} roll pull: {GEOM_CACHE.name}")
        roll = gpd.read_parquet(GEOM_CACHE)
    else:
        roll = gpd.GeoDataFrame(_pull(ROLL_LAYER, ROLL_FIELDS, geometry=True), crs=4326)
        roll.to_parquet(GEOM_CACHE, index=False)
    if ADDR_CACHE.exists():
        addr = pd.read_parquet(ADDR_CACHE)
    else:
        addr = _pull(CURRENT_LAYER, ADDR_FIELDS, geometry=False)
        addr.to_parquet(ADDR_CACHE, index=False)
    return roll, addr


def _street(addr: pd.Series, city: pd.Series) -> pd.Series:
    """'4872 Twin Lakes Trail Doraville, GA 30360' -> '4872 Twin Lakes Trail'."""
    out = addr.fillna("").astype(str).str.replace(r",?\s*GA\s+\d{5}(-\d{4})?\s*$", "", regex=True)
    out = out.str.replace(r",\s*$", "", regex=True).str.strip()
    city = city.fillna("").astype(str).str.strip()
    strip = [a[: -len(c)].strip() if c and a.lower().endswith(c.lower()) else a
             for a, c in zip(out, city)]
    return pd.Series(strip, index=addr.index)


def _fill_holes(geom):
    from shapely.geometry import MultiPolygon, Polygon
    parts = geom.geoms if geom.geom_type == "MultiPolygon" else [geom]
    polys = [Polygon(p.exterior) for p in parts]
    return MultiPolygon(polys) if len(polys) > 1 else polys[0]


def merge_condos(p: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Steps 1-3 of the module docstring. `p` is in UTM; returns it with condo developments
    merged onto their common-area ground and `condo_units` / `land_source` set."""
    from shapely.ops import unary_union
    p = p.copy()
    p["condo_units"] = np.nan
    p["land_source"] = ""
    is_condo = p["LANDUSECODE"].isin(CONDO_CODES) & p["exempt_class"].eq(False)

    # 1. identical outlines: one row per stack, values summed.
    c = p[is_condo].copy()
    c["_gk"] = c.geometry.apply(lambda g: g.normalize().wkb_hex)
    n = c.groupby("_gk")["ParcelID"].transform("size")
    log(f"Condo units: {len(c):,}; stacked on an identical outline: {int((n > 1).sum()):,} "
        f"in {c.loc[n > 1, '_gk'].nunique():,} stacks (largest {int(n.max())})")
    rep = c.sort_values("land_val", ascending=False).drop_duplicates("_gk").set_index("_gk")
    sums = c.groupby("_gk")[["land_val", "bld_val"]].sum()
    rep[["land_val", "bld_val"]] = sums.loc[rep.index]
    rep["condo_units"] = c.groupby("_gk").size().loc[rep.index].astype(float)
    units = rep.reset_index(drop=True)
    assert abs(units["land_val"].sum() - c["land_val"].sum()) < 1, "stack merge lost land value"

    # 2. developments: unit outlines within CLUSTER_M of each other, per tax block.
    units["_blk"] = units["ParcelID"].astype(str).str.rsplit(" ", n=1).str[0]
    units["_dev"] = ""
    for blk, s in units.groupby("_blk"):
        blobs = unary_union(list(s.geometry.buffer(CLUSTER_M / 2)))
        pts = s.geometry.representative_point()
        for i, b in enumerate(getattr(blobs, "geoms", [blobs])):
            units.loc[pts[pts.within(b)].index, "_dev"] = f"{blk}#{i}"
    dev_geom = units.groupby("_dev")["geometry"].apply(lambda s: unary_union(list(s)))
    dev_geom = gpd.GeoSeries(dev_geom, crs=p.crs)

    # 3. common-area ground: R9 / COMAREA parcels within COMMON_M of a development's units.
    #    One common lot often surrounds several buildings further apart than CLUSTER_M, so
    #    developments sharing a common parcel are one development (connected components).
    common = p[p["is_common"] & ~is_condo]
    devs_gdf = gpd.GeoDataFrame({"_devid": dev_geom.index}, geometry=list(dev_geom), crs=p.crs)
    pairs = gpd.sjoin(gpd.GeoDataFrame(geometry=common.geometry.buffer(COMMON_M), crs=p.crs),
                      devs_gdf, predicate="intersects")[["_devid"]]
    # A big subdivision greenspace that happens to touch a few units is not their ground
    # (883 Disney Court: 8 units against a 58-acre open space): skip a common parcel larger
    # than COMMON_MAX_RATIO x the outlines of the units it touches.
    touched = pairs["_devid"].map(dev_geom.area).groupby(level=0).sum()
    too_big = common.geometry.area.loc[touched.index] > COMMON_MAX_RATIO * touched
    log(f"  common parcels touching units: {len(touched):,}; skipped as too large for them: "
        f"{int(too_big.sum()):,} ({common.geometry.area.loc[too_big[too_big].index].sum() / 4046.86:,.0f} acres)")
    pairs = pairs[~pairs.index.isin(too_big[too_big].index)]
    parent = {d: d for d in dev_geom.index}

    def root(d):
        while parent[d] != d:
            parent[d] = parent[parent[d]]
            d = parent[d]
        return d

    for _, devs_of_common in pairs.groupby(level=0)["_devid"]:
        first, *rest_ = list(devs_of_common)
        for d in rest_:
            parent[root(d)] = root(first)
    units["_grp"] = units["_dev"].map(lambda d: root(d))
    commons_of = pairs.assign(_grp=pairs["_devid"].map(root)).reset_index() \
        .drop_duplicates("index").groupby("_grp")["index"].apply(list)
    rows = []
    for grp, ug in units.groupby("_grp"):
        r = ug.sort_values("land_val", ascending=False).iloc[0].copy()
        r["land_val"], r["bld_val"] = ug["land_val"].sum(), ug["bld_val"].sum()
        r["condo_units"] = ug["condo_units"].sum()
        ugeom = unary_union(list(ug.geometry))
        cix = commons_of.get(grp, [])
        if cix:
            cg = p.loc[cix]
            r["geometry"] = unary_union([_fill_holes(unary_union(list(cg.geometry))), ugeom])
            r["land_val"] += cg["land_val"].sum()
            r["bld_val"] += cg["bld_val"].sum()
            r["land_source"] = "common_area_parcel"
        else:
            r["geometry"] = ugeom
            r["land_source"] = "unit_outlines"
        r["StatedArea"] = np.nan  # the merged footprint is the denominator
        rows.append(r)
    devs = gpd.GeoDataFrame(rows, geometry="geometry", crs=p.crs).drop(columns=["_blk", "_dev", "_grp"])
    used = set(pairs.index)
    big = devs.sort_values("condo_units", ascending=False).iloc[0]
    log(f"  largest development: {int(big['condo_units']):,} units, "
        f"{big.geometry.area / 4046.86:,.1f} acres ({big['ParcelID']})")
    log(f"Condo developments: {len(devs):,} ({int(devs['land_source'].eq('common_area_parcel').sum()):,} "
        f"onto {len(used):,} common-area parcels, "
        f"{int(devs['land_source'].eq('unit_outlines').sum()):,} on their unit outlines only)")
    rest = p.drop(index=p.index[is_condo]).drop(index=list(used))
    out = gpd.GeoDataFrame(pd.concat([rest, devs], ignore_index=True), geometry="geometry", crs=p.crs)
    assert abs(out["land_val"].sum() - p["land_val"].sum()) < 1, "condo merge lost land value"
    return out


def build(write: bool = False) -> gpd.GeoDataFrame:
    from fulton_county import categorize  # Georgia's shared land-use code scheme
    from parcel_calculations import (add_improvement_ratio_fields, classify_property_refined,
                                     gis_area_sqft)
    from publish_guard import strip_pii
    from shapely import make_valid

    raw, addr = fetch()
    g = raw[raw.geometry.notna() & ~raw.geometry.is_empty].copy()
    g = g[g["TAXYR"].notna() & g["ParcelID"].notna() & ~g["ParcelID"].eq("NO ID")].copy()
    log(f"DeKalb {YEAR} rows: {len(raw):,}; with a roll record and polygon: {len(g):,}")
    assert g["TAXYR"].astype(str).eq(str(YEAR)).all(), "rows from another tax year"
    for col in ("LAND_VALUE", "BLDG_VALUE", "APPRAISED_VALUE", "StatedArea"):
        g[col] = pd.to_numeric(g[col], errors="coerce")
    bad = ~g.geometry.is_valid
    g.loc[bad, "geometry"] = g.loc[bad, "geometry"].apply(make_valid)
    log(f"  {int(bad.sum()):,} geometries repaired")

    # Grain (§2a): a ParcelID on several polygons must be a broadcast of one value.
    dup = g[g["ParcelID"].duplicated(keep=False)]
    log(f"  ParcelIDs with >1 polygon: {dup['ParcelID'].nunique():,}")
    if len(dup):
        same = dup.groupby("ParcelID")[["LAND_VALUE", "BLDG_VALUE"]].nunique().le(1).all(axis=1)
        assert same.all(), "a ParcelID's polygons carry different values: not a broadcast"
        g = g.dissolve(by="ParcelID", aggfunc="first", as_index=False)

    g["land_val"] = g["LAND_VALUE"].fillna(0).clip(lower=0)
    g["bld_val"] = g["BLDG_VALUE"].fillna(0).clip(lower=0)
    cls = g["PROPERTY_CLASS"].fillna("").astype(str).str.upper()
    g["LANDUSECODE"] = g["LANDUSECODE"].fillna("").astype(str).str.strip()
    g["exempt_class"] = cls.str.startswith("E")
    g["is_common"] = cls.eq("R9") | g["COMAREA"].notna()

    # Other records stacked on one identical polygon (stacked townhome units, apartment phases,
    # undivided interests) are partial values of the same land: summed (skill §10).
    from tx_common import merge_stacked_footprints
    other = ~g["LANDUSECODE"].isin(CONDO_CODES) & ~g["exempt_class"] & ~g["is_common"]
    g["geometry"] = g.geometry.normalize()
    g = pd.concat([g[~other], merge_stacked_footprints(g[other], "ParcelID", ["land_val", "bld_val"])
                   .drop(columns="n_records")], ignore_index=True)
    g = gpd.GeoDataFrame(g, geometry="geometry", crs=4326)

    p = merge_condos(g.to_crs(UTM)).to_crs(4326)

    p["category"] = [categorize(code, b) for code, b in zip(p["LANDUSECODE"], p["bld_val"])]
    condo = p["condo_units"].gt(0)
    p.loc[condo, "category"] = np.where(p.loc[condo, "LANDUSECODE"].eq("106"),
                                        "Condominium", "Commercial Condominium")
    pcls = p["PROPERTY_CLASS"].fillna("").astype(str).str.upper()
    p.loc[pcls.str.startswith("U"), "category"] = "Utility"
    # Class I (industrial) parcels mostly carry 3xx commercial-building land-use codes
    # (warehouses, flex): the property class is the better signal for them.
    ind = pcls.str.startswith("I") & p["category"].isin(["Commercial", "Other"])
    p.loc[ind, "category"] = "Industrial"
    log(f"Class I parcels re-labelled Industrial from Commercial/Other: {int(ind.sum()):,}")
    leftover_common = p["is_common"] & ~condo
    p["exemption_flag"] = (p["exempt_class"] | leftover_common).astype(int)
    log(f"Exempt: class E* {int(p['exempt_class'].sum()):,} (land "
        f"${p.loc[p['exempt_class'], 'land_val'].sum() / 1e9:,.2f}B), leftover common areas "
        f"{int(leftover_common.sum()):,} (land ${p.loc[leftover_common, 'land_val'].sum() / 1e6:,.1f}M)")
    novalue = (p["land_val"] + p["bld_val"]).le(0) & p["exemption_flag"].eq(0)
    log(f"Taxable rows with no value (dropped): {int(novalue.sum()):,}; "
        f"Utility (dropped): {int(p['category'].eq('Utility').sum()):,}")
    p = p[p["exemption_flag"].eq(0) & ~novalue & ~p["category"].eq("Utility")].copy()

    # Areas. StatedArea is NOT an independent roll acreage: whatever its unit label says
    # ("Acre", "Square Foot", ...), it equals the polygon in square feet (median ratio 0.999
    # under every label), so the skill's roll-acreage-vs-polygon check has nothing to test.
    p["geom_area_sqft"] = p.geometry.apply(gis_area_sqft)
    p.loc[p["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    p["land_area_sqft"] = p["geom_area_sqft"]
    p["land_area_acres"] = p["land_area_sqft"] / SQFT_PER_ACRE
    p["area_source"] = "gis"
    p["likely_remnant"] = (p["land_area_sqft"].fillna(0) < 500).astype(int)

    a = addr.drop_duplicates("PARCELID").set_index("PARCELID")
    p["address"] = _street(p["ParcelID"].map(a["SITEADDRESS"]), p["ParcelID"].map(a["CITY"]))
    log(f"  address found for {p['address'].ne('').mean():.1%} of parcels")

    p["property_land_use_category"] = p["category"]
    p["land_value"] = p["land_val"]
    p["improvement_value"] = p["bld_val"]
    p["bld_ar"] = 0
    p["property_land_use_refined"] = classify_property_refined(
        p, fetch_footprints=False, exclude_state_class_prefixes=(),
        exclude_categories=("Utility", "Agricultural / Rural", "Institutional",
                            "Condominium", "Commercial Condominium"))
    p["full_market_value"] = p["land_value"] + p["improvement_value"]
    den = p["land_area_sqft"].replace(0, np.nan)
    p["full_market_value_per_sqft"] = p["full_market_value"] / den
    p["land_value_per_sqft"] = p["land_value"] / den
    p["improvement_value_per_sqft"] = p["improvement_value"] / den
    p = add_improvement_ratio_fields(p, land_col="land_value", improvement_col="improvement_value")
    p["link"] = SEARCH_URL
    p["parcel_id"] = p["ParcelID"].astype(str).str.strip()

    columns = ["geometry", "parcel_id", "exemption_flag", "property_land_use_category",
               "property_land_use_refined", "full_market_value", "full_market_value_per_sqft",
               "land_value", "land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO", "IMPR_LAND_PCT",
               "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source", "likely_remnant",
               "address", "condo_units"]
    final = gpd.GeoDataFrame(p[columns].rename(columns={"land_value": "current_full_land_value"}),
                             geometry="geometry", crs="EPSG:4326")
    final = strip_pii(final, log=log)
    _hide_slivers(final)
    _postflight(final)
    if write:
        out = DATA_DIR / "dekalb-ga-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


SLIVER_SQFT = 1000.0


def _hide_slivers(final: gpd.GeoDataFrame) -> None:
    """Singularity sweep (skill §10). A record on a sliver polygon (< SLIVER_SQFT) at >= 4x its
    300 m neighbourhood is a roll record drawn on the wrong shape (2503 Briarcliff Road: a
    $40M-land apartment complex on a 785 sq ft polygon): hidden as likely_remnant. Condo
    developments and townhome lots are left visible: their land price is the assessor's
    (skill §6c'). The full classified list goes to dekalb-ga-singularities.csv every run."""
    from parcel_calculations import land_value_singularities
    sweep = land_value_singularities(final[final["likely_remnant"].eq(0)])
    sweep = sweep.join(final[["parcel_id", "address", "property_land_use_category"]])
    small = sweep["footprint_sqft"] < SLIVER_SQFT
    keep_cat = sweep["property_land_use_category"].isin(
        ["Condominium", "Commercial Condominium", "Townhome"])
    hide = small & ~keep_cat
    # The sweep needs >= 5 neighbours, which a record inside a large tract lacks: any non-condo,
    # non-townhome sliver carrying >= $1M of land is hidden too (2503 Briarcliff Road sits on
    # a 785 sq ft piece touching the 58-acre tract 18 153 04 002; its real lot is not drawn).
    big = final[final["likely_remnant"].eq(0)
                & (final["land_area_acres"] * SQFT_PER_ACRE < SLIVER_SQFT)
                & final["current_full_land_value"].ge(1e6)
                & ~final["property_land_use_category"].isin(
                    ["Condominium", "Commercial Condominium", "Townhome"])]
    extra = big.drop(index=sweep.index, errors="ignore")
    extra = extra[["parcel_id", "address", "property_land_use_category"]].assign(
        footprint_sqft=extra["land_area_acres"] * SQFT_PER_ACRE)
    sweep = pd.concat([sweep, extra])
    hide = hide.reindex(sweep.index, fill_value=True)
    sweep["action"] = np.where(hide, "hidden (record on a sliver)", "published (assessor value)")
    final.loc[sweep.index[hide], "likely_remnant"] = 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sweep.to_csv(DATA_DIR / "dekalb-ga-singularities.csv")
    log(f"Singularities (>= 4x the 300 m median, county top 10%): {len(sweep):,}; "
        f"hidden as slivers {int(hide.sum()):,}; by category "
        f"{sweep['property_land_use_category'].value_counts().head(6).to_dict()}")


def _postflight(final: gpd.GeoDataFrame) -> None:
    """Skill §2a / §6a smoke alarms, logged every run."""
    assert not final["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    gp = final.to_crs(UTM)
    a = gp.geometry.area * 10.7639
    keep = final["likely_remnant"].eq(0)
    lv = pd.to_numeric(final["land_value_per_sqft"], errors="coerce")[keep]
    log(f"Parcels: {len(final):,}; land ${final['current_full_land_value'].sum() / 1e9:,.2f}B, "
        f"improvements ${final['improvement_value'].sum() / 1e9:,.2f}B")
    log(f"  footprint sqft p1/p5/p10: {[round(a.quantile(q)) for q in (.01, .05, .10)]}; "
        f"sub-500 / sub-1000: {int((a < 500).sum()):,} / {int((a < 1000).sum()):,}")
    log(f"  land $/sqft p50/p95/p99/max: ${lv.median():,.2f} / ${lv.quantile(.95):,.2f} / "
        f"${lv.quantile(.99):,.2f} / ${lv.max():,.2f}")
    c = gp.geometry.representative_point()
    vc = (c.x.round(1).astype(str) + "," + c.y.round(1).astype(str)).value_counts()
    log(f"  stacked footprints: {int((vc > 1).sum()):,} clusters, max stack {int(vc.max())}")
    holes = final.geometry.apply(lambda g: sum(len(q.interiors) for q in
                                               (g.geoms if g.geom_type == "MultiPolygon" else [g])))
    log(f"  parcels with holes: {int((holes > 0).sum()):,}")
    for cat in ("Single Family", "Townhome", "Condominium"):
        s = pd.to_numeric(final.loc[final["property_land_use_category"].eq(cat) & keep,
                                    "land_value_per_sqft"], errors="coerce")
        if len(s):
            log(f"  {cat}: {len(s):,} parcels, land $/sqft p50 ${s.median():,.2f}, p99 ${s.quantile(.99):,.2f}")
    log(f"  category: {final['property_land_use_category'].value_counts().to_dict()}")


if __name__ == "__main__":
    build(write=True)
