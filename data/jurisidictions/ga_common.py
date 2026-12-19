"""Shared parcel helpers for the Georgia counties of the atlantametro bake (fulton_county.py,
dekalb_county.py): hole filling for condo ground, the singularity / sliver sweep and the
post-flight smoke alarms (add-city skill §6a, §10)."""
from __future__ import annotations

import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

SQFT_PER_ACRE = 43560.0


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def fill_holes(geom):
    """The solid exterior of a polygon: holes punched by unit outlines belong to it."""
    from shapely.geometry import MultiPolygon, Polygon
    parts = geom.geoms if geom.geom_type == "MultiPolygon" else [geom]
    polys = [Polygon(p.exterior) for p in parts]
    return MultiPolygon(polys) if len(polys) > 1 else polys[0]


CLUSTER_M = 20.0   # unit outlines this close (same tax block) are one development
COMMON_M = 5.0     # a common-area parcel this close to a development's units is its ground
COMMON_MAX_RATIO = 40.0  # ...unless it is more than this many times the units' outlines


def merge_condos(p: gpd.GeoDataFrame, is_condo: pd.Series, block: pd.Series) -> gpd.GeoDataFrame:
    """Condo units drawn as their own outlines, merged onto their development's land
    (skill §6b). `p` is in UTM with ParcelID, land_val, bld_val, is_common and condo_units
    (units already merged into a row, else NaN = 1). `is_condo` selects the unit rows and
    `block` is a tax-block key (units of one development share it).
      1. units stacked on an identical outline: values summed (distinct per-unit values);
      2. outlines within CLUSTER_M of each other in one block form a development;
      3. common-area parcels (is_common) within COMMON_M of a development, and no larger than
         COMMON_MAX_RATIO x its outlines, are its ground: the development is merged onto them,
         holes filled; developments sharing a common parcel are one development.
    Values are summed; `land_source` says which ground was used."""
    from shapely.ops import unary_union
    p = p.copy()
    p["_n"] = p["condo_units"].fillna(1.0)
    p["_blk"] = block
    p["land_source"] = p.get("land_source", pd.Series("", index=p.index)).fillna("")

    # 1. identical outlines: one row per stack, values summed.
    c = p[is_condo].copy()
    c["_gk"] = c.geometry.apply(lambda g: g.normalize().wkb_hex)
    n = c.groupby("_gk")["ParcelID"].transform("size")
    log(f"Condo units: {len(c):,}; stacked on an identical outline: {int((n > 1).sum()):,} "
        f"in {c.loc[n > 1, '_gk'].nunique():,} stacks (largest {int(n.max())})")
    rep = c.sort_values("land_val", ascending=False).drop_duplicates("_gk").set_index("_gk")
    sums = c.groupby("_gk")[["land_val", "bld_val"]].sum()
    rep[["land_val", "bld_val"]] = sums.loc[rep.index]
    rep["condo_units"] = c.groupby("_gk")["_n"].sum().loc[rep.index].astype(float)
    units = rep.reset_index(drop=True)
    assert abs(units["land_val"].sum() - c["land_val"].sum()) < 1, "stack merge lost land value"

    # 2. developments: unit outlines within CLUSTER_M of each other, per tax block.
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
            r["geometry"] = unary_union([fill_holes(unary_union(list(cg.geometry))), ugeom])
            r["land_val"] += cg["land_val"].sum()
            r["bld_val"] += cg["bld_val"].sum()
            r["land_source"] = "common_area_parcel"
        else:
            r["geometry"] = ugeom
            r["land_source"] = "unit_outlines"
        r["StatedArea"] = np.nan  # the merged footprint is the denominator
        rows.append(r)
    devs = gpd.GeoDataFrame(rows, geometry="geometry", crs=p.crs).drop(columns=["_blk", "_dev", "_grp", "_n"])
    used = set(pairs.index)
    big = devs.sort_values("condo_units", ascending=False).iloc[0]
    log(f"  largest development: {int(big['condo_units']):,} units, "
        f"{big.geometry.area / 4046.86:,.1f} acres ({big['ParcelID']})")
    log(f"Condo developments: {len(devs):,} ({int(devs['land_source'].eq('common_area_parcel').sum()):,} "
        f"onto {len(used):,} common-area parcels, "
        f"{int(devs['land_source'].eq('unit_outlines').sum()):,} on their unit outlines only)")
    rest = p.drop(index=p.index[is_condo]).drop(index=list(used)).drop(columns=["_blk", "_n"])
    out = gpd.GeoDataFrame(pd.concat([rest, devs], ignore_index=True), geometry="geometry", crs=p.crs)
    assert abs(out["land_val"].sum() - p["land_val"].sum()) < 1, "condo merge lost land value"
    return out


SLIVER_SQFT = 1000.0


def hide_slivers(final: gpd.GeoDataFrame, csv_path: Path) -> None:
    """Singularity sweep (skill §10). A record on a sliver polygon (< SLIVER_SQFT) at >= 4x its
    300 m neighbourhood is a roll record drawn on the wrong shape (DeKalb, 2503 Briarcliff
    Road: a $40M-land apartment complex on a 785 sq ft polygon): hidden as likely_remnant. Condo
    developments and townhome lots are left visible: their land price is the assessor's
    (skill §6c'). The full classified list goes to `csv_path` every run."""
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
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    sweep.to_csv(csv_path)
    log(f"Singularities (>= 4x the 300 m median, county top 10%): {len(sweep):,}; "
        f"hidden as slivers {int(hide.sum()):,}; by category "
        f"{sweep['property_land_use_category'].value_counts().head(6).to_dict()}")


def postflight(final: gpd.GeoDataFrame, utm: int) -> None:
    """Skill §2a / §6a smoke alarms, logged every run."""
    assert not final["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    gp = final.to_crs(utm)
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
