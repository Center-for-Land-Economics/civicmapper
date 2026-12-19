#!/usr/bin/env python3
"""Fulton County, GA (FIPS 13121) canonical parcels for the ``atlantametro`` bake.

County-first (docs/county-primitive.md): Atlanta is a view over the atlantametro bake, which
pairs this county with DeKalb (dekalb_county.py), where the rest of the city lies.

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
sys.path.append(str(Path(__file__).resolve().parent))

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


STREETS_LAYER = ("https://gismaps.fultoncountyga.gov/arcgispub/rest/services/"
                 "Basemap/FultonStreetBaseMap/MapServer/102")
STREETS_CACHE = DATA_DIR / "fulton-ga-street-centerlines.parquet"
# Right-of-way half widths (m) by FuncClass, to carve public streets out of the gaps in the
# parcel map. Parking aisles, walkways, alleys and "Support" lines run inside developments
# and are not barriers.
ROW_HALF_WIDTH_M = {"Local": 6, "Collector": 8, "Minor Collector": 8, "Major Collector": 9,
                    "Minor Arterial": 10, "Principal Arterial": 12, "Exit Ramp": 8,
                    "Entrance Ramp": 8, "Interstate Principal Arterial": 20,
                    "Freeway and Expressway": 20}
STUB_SQFT = 150.0        # Fulton's unit placeholders are 100 sq ft squares
STUB_SIBLING_SQFT = 1000.0  # a unit-sized square holding placeholder units is one of them
GAP_ZONE_M = (120.0, 300.0)  # search radii for a development's undrawn lot around its units
GAP_LEAK_M = 40.0        # a gap reaching the search edge is clipped to this radius
GAP_OPEN_M = 4.0         # gaps narrower than 2x this (strips along street edges) are cut
COMMON_M = 5.0
COMMON_MAX_RATIO = 40.0


def fetch_streets() -> gpd.GeoDataFrame:
    if STREETS_CACHE.exists():
        return gpd.read_parquet(STREETS_CACHE)
    global LAYER
    saved, LAYER = LAYER, STREETS_LAYER
    try:
        _, body = _request({"where": "1=1", "returnIdsOnly": "true", "f": "json"})
        ids = sorted(body["objectIds"])
        parts = []
        for i in range(0, len(ids), 1000):
            _, body = _request({"objectIds": ",".join(map(str, ids[i:i + 1000])),
                                "outFields": "OBJECTID,FuncClass", "returnGeometry": "true",
                                "outSR": 4326, "f": "geojson"})
            parts.append(gpd.GeoDataFrame.from_features(body["features"], crs=4326))
    finally:
        LAYER = saved
    streets = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=4326)
    streets.to_parquet(STREETS_CACHE, index=False)
    log(f"  cached -> {STREETS_CACHE.name} ({len(streets):,} street segments)")
    return streets


def sum_stacks(p: gpd.GeoDataFrame, mask: pd.Series) -> gpd.GeoDataFrame:
    """Records drawn on one identical polygon are partial values of one footprint (garden
    condos where every unit carries the building's polygon, apartment phases): summed onto one
    row (the highest-land record keeps its attributes), units counted in condo_units."""
    sub = p[mask].copy()
    sub["_gk"] = sub.geometry.apply(lambda g: g.normalize().wkb_hex)
    n = sub.groupby("_gk")["ParcelID"].transform("size")
    log(f"Stacked on an identical polygon: {int((n > 1).sum()):,} records in "
        f"{sub.loc[n > 1, '_gk'].nunique():,} stacks (largest {int(n.max())})")
    rep = sub.sort_values("land_val", ascending=False).drop_duplicates("_gk").set_index("_gk")
    sums = sub.groupby("_gk")[["land_val", "bld_val"]].sum()
    rep[["land_val", "bld_val"]] = sums.loc[rep.index]
    units = sub.groupby("_gk").size().loc[rep.index]
    rep["condo_units"] = units.where(units > 1).astype(float)
    rep["LandAcres"] = np.where(units > 1, np.nan, rep["LandAcres"])
    out = pd.concat([p[~mask], rep.reset_index(drop=True)], ignore_index=True)
    return gpd.GeoDataFrame(out, geometry="geometry", crs=p.crs)


def merge_stubs(p: gpd.GeoDataFrame, streets: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Condo units (and a few other records) drawn as 100 sq ft placeholder squares, stacked
    where the building stands, merged onto the development's land (skill §6b). `p` in UTM.

    For each placeholder location, the land is, in order:
      1. host: a non-exempt parcel whose exterior contains the location (units punched as
         holes into a master / common polygon, or placed on a unit that carries the whole
         development polygon); holes filled;
      2. gap: Fulton leaves most condo lots, every high-rise tower included, out of the parcel
         map. The lot is the empty ground around the units: the area covered by no parcel and
         no public street right-of-way (centrelines buffered by class), less strips narrower
         than 2 x GAP_OPEN_M, searched within 120 m and then 300 m. A gap still running to the
         edge of the 300 m circle is not a closed lot, and is clipped to GAP_LEAK_M around
         the units.
    Locations sharing a host or an overlapping gap are one development. Common-area parcels
    within COMMON_M of its land (and no more than COMMON_MAX_RATIO x it) join it. Values are
    summed onto the merged footprint."""
    from shapely.ops import unary_union
    from ga_common import fill_holes

    sqft = p.geometry.area * 10.7639
    value = p["land_val"] + p["bld_val"]
    # Every placeholder square belongs to the development at its spot, including the odd
    # common-area (188) or zero-value one: none of them may host or block its land.
    stub = (sqft < STUB_SQFT) & ~p["exempt_class"]
    # A slightly larger unit square at the same spot (Renaissance Pkwy: one 156 sq ft unit among
    # 100 sq ft ones) is a unit too, not the development's host.
    pts = gpd.GeoDataFrame(geometry=p.loc[stub].geometry.centroid, crs=p.crs)
    small = p[~stub & (sqft < STUB_SIBLING_SQFT) & ~p["exempt_class"]]
    sib = gpd.sjoin(small[["geometry"]], pts, predicate="contains").index.unique()
    stub = stub | p.index.isin(sib)
    stubs = p[stub].copy()
    others = p[~stub]
    if len(sib):
        log(f"  unit squares up to {STUB_SIBLING_SQFT:.0f} sq ft at a placeholder spot: {len(sib):,}")
    stubs["_loc"] = (stubs.geometry.centroid.x.round(0).astype(int).astype(str) + "," +
                     stubs.geometry.centroid.y.round(0).astype(int).astype(str))
    locs = stubs.groupby("_loc").geometry.apply(lambda s: unary_union(list(s)).centroid)
    locs = gpd.GeoDataFrame({"_loc": locs.index}, geometry=list(locs), crs=p.crs)
    log(f"Placeholder units (< {STUB_SQFT:.0f} sq ft): {len(stubs):,} at {len(locs):,} locations, "
        f"land ${stubs['land_val'].sum() / 1e9:,.2f}B")

    # 1. hosts
    hostable = others[~others["exempt_class"]].copy()
    hostable["geometry"] = hostable.geometry.apply(fill_holes)
    hj = gpd.sjoin(locs, hostable[["geometry"]], predicate="within", how="left")
    hj = hj[~hj.index.duplicated()]
    host_of = hj["index_right"].dropna().astype(int)
    log(f"  inside a parcel: {len(host_of):,} locations on {host_of.nunique():,} host parcels "
        f"(land use {others.loc[host_of.unique(), 'LUCode'].value_counts().head(6).to_dict()})")

    # 2. gaps
    hw = streets["FuncClass"].map(ROW_HALF_WIDTH_M)
    st = streets[hw.notna()].to_crs(p.crs)
    st = gpd.GeoSeries([g.buffer(w) for g, w in zip(st.geometry, hw[hw.notna()])], crs=p.crs)
    pidx, sidx = others.sindex, st.sindex
    gap_of, leaks = {}, 0
    for i, loc in locs[~locs.index.isin(host_of.index)].iterrows():
        c = loc.geometry
        g = None
        for radius in GAP_ZONE_M:
            zone = c.buffer(radius)
            block = list(others.geometry.iloc[list(pidx.query(zone, predicate="intersects"))]) + \
                list(st.iloc[list(sidx.query(zone, predicate="intersects"))])
            gap = zone.difference(unary_union(block)) if block else zone
            # Morphological opening: the thin strips left between parcel lines and the buffered
            # street centrelines would otherwise join every lot on a block to the next.
            gap = gap.buffer(-GAP_OPEN_M).buffer(GAP_OPEN_M).intersection(gap)
            parts = sorted((q for q in getattr(gap, "geoms", [gap]) if q.distance(c) < GAP_OPEN_M * 2),
                           key=lambda q: q.distance(c))
            if not parts:
                break
            g = parts[0]
            if not g.buffer(1).intersects(zone.exterior):
                break  # a closed lot
        else:
            leaks += 1
            g = g.intersection(c.buffer(GAP_LEAK_M))
        gap_of[i] = g if g is not None and not g.is_empty else c.buffer(10)
    log(f"  in a gap of the parcel map: {len(gap_of):,} locations "
        f"({leaks:,} clipped to {GAP_LEAK_M:.0f} m: no closed lot)")

    # 3. developments: union-find over locations sharing a host or an overlapping gap
    parent = {i: i for i in locs.index}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for _, ix in host_of.groupby(host_of).groups.items():
        ix = list(ix)
        for j in ix[1:]:
            parent[root(j)] = root(ix[0])
    if gap_of:
        gaps = gpd.GeoDataFrame({"_i": list(gap_of)}, geometry=list(gap_of.values()), crs=p.crs)
        pairs = gpd.sjoin(gaps, gaps, predicate="intersects")
        for a, b in zip(pairs["_i_left"], pairs["_i_right"]):
            if a != b:
                parent[root(a)] = root(b)
    locs["_dev"] = [root(i) for i in locs.index]
    stubs["_dev"] = stubs["_loc"].map(locs.set_index("_loc")["_dev"])

    common = others[others["is_common"]]
    cidx = common.sindex
    all_hosts = set(host_of.unique())
    used_hosts, used_common, rows = set(), set(), []
    src = {"host": 0, "gap": 0}
    for dev, units in stubs.groupby("_dev"):
        members = locs.index[locs["_dev"] == dev]
        hosts = sorted({int(host_of[m]) for m in members if m in host_of.index})
        land = [fill_holes(others.loc[h, "geometry"]) for h in hosts] + \
            [gap_of[m] for m in members if m in gap_of]
        land = unary_union(land + list(units.geometry))
        near = common.iloc[list(cidx.query(land.buffer(COMMON_M), predicate="intersects"))]
        near = near[~near.index.isin(used_common) & ~near.index.isin(all_hosts)]
        near = near[near.geometry.area <= COMMON_MAX_RATIO * land.area]
        units = units[~units["is_common"]] if (~units["is_common"]).any() else units
        r = units.sort_values("land_val", ascending=False).iloc[0].copy()
        r["is_common"] = False
        parts = [stubs[stubs["_dev"] == dev], others.loc[hosts], near]
        r["land_val"] = sum(float(x["land_val"].sum()) for x in parts)
        r["bld_val"] = sum(float(x["bld_val"].sum()) for x in parts)
        r["condo_units"] = float(len(units[(units["land_val"] + units["bld_val"]) > 0])) + float(others.loc[hosts, "condo_units"].fillna(0).sum())
        r["geometry"] = unary_union([land] + [fill_holes(g) for g in near.geometry])
        r["LandAcres"] = np.nan
        if hosts:
            r["ParcelID"] = others.loc[hosts[0], "ParcelID"]
        src["host" if hosts else "gap"] += 1
        used_hosts.update(hosts)
        used_common.update(near.index)
        rows.append(r)
    devs = gpd.GeoDataFrame(rows, geometry="geometry", crs=p.crs).drop(columns=["_loc", "_dev"])
    log(f"  developments: {len(devs):,} ({src['host']:,} on a host parcel, {src['gap']:,} on an "
        f"undrawn lot); common-area parcels joined: {len(used_common):,}")
    big = devs.sort_values("condo_units", ascending=False).iloc[0]
    log(f"  largest: {int(big['condo_units']):,} units on {big.geometry.area / 4046.86:,.2f} acres "
        f"({big['Address']})")
    rest = others.drop(index=list(used_hosts | used_common))
    out = gpd.GeoDataFrame(pd.concat([rest, devs], ignore_index=True), geometry="geometry", crs=p.crs)
    diff = out["land_val"].sum() - p["land_val"].sum()
    assert abs(diff) < 1, "placeholder merge lost land value"
    return out


def transform(raw: gpd.GeoDataFrame, streets: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Convert a Fulton layer pull to the finished-frame county contract."""
    from ga_common import hide_slivers, postflight
    from parcel_calculations import add_improvement_ratio_fields, classify_property_refined, gis_area_sqft
    from publish_guard import strip_pii

    p = raw.copy()
    for column in ("LandAppr", "ImprAppr", "TotAppr", "LandAcres", "LivUnits", "TaxYear"):
        p[column] = pd.to_numeric(p[column], errors="coerce")
    p = p[p.geometry.notna() & ~p.geometry.is_empty].copy()
    bad = ~p.geometry.is_valid
    p.loc[bad, "geometry"] = p.loc[bad, "geometry"].apply(make_valid)
    assert not p["ParcelID"].duplicated().any(), "duplicate ParcelID: Fulton is one row per parcel"
    log(f"Fulton GIS rows: {len(p):,} ({int(bad.sum()):,} geometries repaired); "
        f"TaxYear {p['TaxYear'].value_counts().to_dict()}")

    p["land_val"] = p["LandAppr"].fillna(0).clip(lower=0)
    p["bld_val"] = p["ImprAppr"].fillna(0).clip(lower=0)
    p["LUCode"] = p["LUCode"].fillna("").astype(str).str.strip().str.upper()
    cls = p["ClassCode"].fillna("").astype(str).str.upper()
    p["exempt_class"] = cls.str.startswith("E")
    p["is_common"] = p["LUCode"].isin(COMMON_AREA_CODES)
    p["condo_units"] = np.nan
    p = p.to_crs(32616)

    sqft = p.geometry.area * 10.7639
    p = sum_stacks(p, (sqft >= STUB_SQFT) & ~p["exempt_class"] & ~p["is_common"])
    p = merge_stubs(p, streets)
    # Condo units drawn as their own outlines (garden / townhome-style condos), not yet merged:
    # onto the common-area lots around them, as for DeKalb (ga_common.merge_condos).
    from ga_common import merge_condos
    outline = (p["LUCode"].isin(CONDO_CODES) & ~p["exempt_class"] & p["condo_units"].isna()
               & (p.geometry.area * 10.7639 < 5000))
    p = merge_condos(p, outline, p["ParcelID"].astype(str).str[:9])
    p = p.to_crs(4326)

    p["property_land_use_category"] = [categorize(code, b) for code, b in zip(p["LUCode"], p["bld_val"])]
    dev = p["condo_units"].gt(1)
    commercial = p["LUCode"].isin({"355", "356"})
    p.loc[dev & ~commercial & ~p["property_land_use_category"].eq("Townhome"),
          "property_land_use_category"] = "Condominium"
    p.loc[dev & commercial, "property_land_use_category"] = "Commercial Condominium"
    pcls = p["ClassCode"].fillna("").astype(str).str.upper()
    p.loc[pcls.str.startswith("U"), "property_land_use_category"] = "Utility"
    ind = pcls.str.startswith("I") & p["property_land_use_category"].isin(["Commercial", "Other"])
    p.loc[ind, "property_land_use_category"] = "Industrial"
    leftover_common = p["is_common"]
    p["exemption_flag"] = (p["exempt_class"] | leftover_common).astype(int)
    log(f"Exempt: class E {int(p['exempt_class'].sum()):,} (land "
        f"${p.loc[p['exempt_class'], 'land_val'].sum() / 1e9:,.2f}B); leftover common areas "
        f"{int(leftover_common.sum()):,}; class I re-labelled Industrial {int(ind.sum()):,}")
    novalue = (p["land_val"] + p["bld_val"]).le(0) & p["exemption_flag"].eq(0)
    utility = p["property_land_use_category"].eq("Utility")
    log(f"Taxable rows with no value (dropped): {int(novalue.sum()):,}; Utility (dropped): {int(utility.sum()):,}")
    p = p[p["exemption_flag"].eq(0) & ~novalue & ~utility].copy()

    p["geom_area_sqft"] = p.geometry.apply(gis_area_sqft)
    p.loc[p["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    p["land_area_sqft"] = p["geom_area_sqft"]
    p["land_area_acres"] = p["land_area_sqft"] / SQFT_PER_ACRE
    p["area_source"] = "gis"
    # LandAcres is the assessor's own acreage (within 10% of the polygon on 2/3 of parcels):
    # a record at >= 20x its polygon sits on the wrong shape (skill §3).
    source_area = p["LandAcres"] * SQFT_PER_ACRE
    ratio = source_area / p["geom_area_sqft"]
    wrong_shape = (ratio >= 20) & source_area.gt(0)
    log(f"LandAcres >= 20x polygon (likely_remnant): {int(wrong_shape.sum()):,}, "
        f"land ${p.loc[wrong_shape, 'land_val'].sum() / 1e6:,.1f}M")
    p["likely_remnant"] = ((p["land_area_sqft"].fillna(0) < 500) | wrong_shape).astype(int)
    # 3-20x: the polygon is a fragment of the lot (1081 Juniper St: a 487-unit tower on 1.28
    # acres, drawn as 0.13). Divide by the assessor's acreage (skill §10, "fragment polygons").
    # Condo and townhome acreages are shares of a common lot, so they keep the polygon.
    fragment = (ratio >= 3) & ~wrong_shape & source_area.gt(0) & \
        ~p["LUCode"].isin(CONDO_CODES | {"107"})
    p.loc[fragment, "land_area_sqft"] = source_area[fragment]
    p.loc[fragment, "land_area_acres"] = p.loc[fragment, "LandAcres"]
    p.loc[fragment, "area_source"] = "roll"
    log(f"LandAcres 3-20x polygon (fragment; roll acreage used): {int(fragment.sum()):,}, "
        f"land ${p.loc[fragment, 'land_val'].sum() / 1e6:,.1f}M")

    p["land_value"] = p["land_val"]
    p["improvement_value"] = p["bld_val"]
    p["full_market_value"] = p["land_value"] + p["improvement_value"]
    p["bld_ar"] = 0
    p["property_land_use_refined"] = classify_property_refined(
        p, fetch_footprints=False, exclude_state_class_prefixes=(),
        exclude_categories=("Utility", "Agricultural / Rural", "Institutional",
                            "Condominium", "Commercial Condominium"))
    denominator = p["land_area_sqft"].replace(0, np.nan)
    p["full_market_value_per_sqft"] = p["full_market_value"] / denominator
    p["land_value_per_sqft"] = p["land_value"] / denominator
    p["improvement_value_per_sqft"] = p["improvement_value"] / denominator
    p = add_improvement_ratio_fields(p, land_col="land_value", improvement_col="improvement_value")
    search = ("https://qpublic.schneidercorp.com/Application.aspx?App=FultonCountyGA&"
              "Layer=Parcels&PageType=Search&KeyValue=")
    p["link"] = p["ParcelID"].astype(str).map(lambda value: search + quote(value))
    p["parcel_id"] = p["ParcelID"].astype(str).str.strip()
    p["address"] = p["Address"].fillna("").astype(str).str.strip()
    p.loc[p["condo_units"].gt(1), "address"] = p.loc[p["condo_units"].gt(1), "address"].str.replace(
        r"\s+(?:UNIT|#|APT|STE|SUITE|LOT)\s*\S+$", "", regex=True)

    columns = ["geometry", "parcel_id", "exemption_flag", "property_land_use_category",
               "property_land_use_refined", "full_market_value", "full_market_value_per_sqft",
               "land_value", "land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
               "likely_remnant", "address", "condo_units"]
    final = gpd.GeoDataFrame(p[columns].rename(
        columns={"land_value": "current_full_land_value"}), geometry="geometry", crs="EPSG:4326")
    final = strip_pii(final, log=log)
    hide_slivers(final, DATA_DIR / "fulton-ga-singularities.csv")
    postflight(final, 32616)
    return final


def build(write: bool = False) -> gpd.GeoDataFrame:
    final = transform(fetch(), fetch_streets())
    if write:
        out = DATA_DIR / "fulton-ga-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


if __name__ == "__main__":
    build(write=True)
