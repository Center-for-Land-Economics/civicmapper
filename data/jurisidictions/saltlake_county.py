#!/usr/bin/env python3
"""Salt Lake County, UT (FIPS 49035) canonical parcels: the county source for the
`saltlakemetro` bake (Salt Lake City, West Valley City, Sandy, West Jordan, South Jordan, ...).

County-first (docs/county-primitive.md): there is no legacy Salt Lake City build. Run through
the registry:

    python build_county.py 49035

SOURCE: UGRC's statewide LIR sheet for Salt Lake County (public, no token):
  https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Parcels_SaltLake_LIR/FeatureServer/0
  ~399k rows, geometry + LAND_MKT_VALUE / TOTAL_MKT_VALUE (full market value; Utah's 55%
  primary-residential reduction is NOT applied here) + PARCEL_ACRES + PROP_CLASS +
  TAXEXEMPT_TYPE. CURRENT_ASOF 2026-09-29 (the 2026 roll). Built by the Salt Lake County
  Assessor/Recorder and republished by UGRC.

  Provo's warning about LIR (run_provo.py: Utah County's sheet is missing values on ~20% of
  taxable parcels) does NOT apply to Salt Lake County's sheet, checked 2026-12-11 with layer
  statistics: of 393k classed rows only ~300 have a NULL/0 land value, and those are mostly
  leasehold improvements on exempt land (University of Utah Research Park) and a few hundred
  canyon "Recreational" cabins. The county's own hosts (slco.org, apps.saltlakecounty.gov,
  maps.slco.org) are not reachable from the build host, so the sheet could not be checked
  parcel-by-parcel against the assessor's value history. Do that on the next revisit.

Exemptions (unlike Utah County, Salt Lake County assesses exempt property at market value, so
"no value" is NOT the exempt signal):
  * PROP_CLASS 'Tax Exempt*' (government, religious, charitable) -> exempt.
  * TAXEXEMPT_TYPE set -> exempt, EXCEPT on PROP_CLASS 'Greenbelt': 1,084 of 1,176 greenbelt
    parcels carry TAXEXEMPT_TYPE 'Other', which there marks the Farmland Assessment Act
    reduction, not an exemption. Greenbelt is taxable farmland; it ships as Agricultural.
  * 'Other' elsewhere is public / institutional land and condo / PUD common area: the
    University of Utah and Research Park (Colorow, Chipeta, Wakara Way), the airport (Terminal
    Dr), Eccles Theater, Kennecott's centrally assessed mine land, and HOA common areas.
    Common areas are consumed by the condo merge below BEFORE the exempt filter runs.

Condos (skill §6a/§6b): each unit is a ~75 sqft placeholder square (0.01 deed acres) carrying
its own land value, and the project's real land is the plat's unit-0001 parcel, coded
TAXEXEMPT_TYPE 'Other' (e.g. Trevi Towers, 245 N Vine St: 0.70 ac common parcel 08-36-437-001,
units 08-36-437-002..065). Parcel ids are BB-PP-BBB-PPP-UUUU (book, page, block, parcel, unit);
a condo plat gets its own block, so the plat key is the first 7 digits, the same grain as
Utah County's MM:PPP key. Units whose plat they dominate are merged DOWN onto the common
parcel(s); their land + building values are SUMMED (distinct per-unit values, skill §2a); the
common parcel's own value is NOT added (it is exempt; its value is in the units).

Multi-row parcels: ~1,000 PARCEL_IDs have several rows, one per building or per polygon piece,
with the parcel's values repeated on each -> values `first` (asserted identical), geometry
unioned (skill §2 / §2a).

Output columns match the other finished-frame sources (run_provo.build).
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely import make_valid
from shapely.geometry import MultiPolygon, Polygon
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import (  # noqa: E402
    add_improvement_ratio_fields,
    check_area_agreement,
    classify_property_refined,
    gis_area_sqft,
)

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "saltlake"
GEOM_CACHE = DATA_DIR / "saltlake-ut-lir.parquet"

LAYER = ("https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/"
         "Parcels_SaltLake_LIR/FeatureServer/0")
# No owner field exists on the LIR sheet; nothing personal is requested.
OUT_FIELDS = ("OBJECTID,PARCEL_ID,PARCEL_ADD,PARCEL_CITY,TAXEXEMPT_TYPE,TAX_DISTRICT,"
              "TOTAL_MKT_VALUE,LAND_MKT_VALUE,PARCEL_ACRES,PROP_CLASS,PRIMARY_RES,HOUSE_CNT,"
              "SUBDIV_NAME,BLDG_SQFT,BUILT_YR,CURRENT_ASOF")
HEADERS = {"User-Agent": "civicmapper-etl/1.0"}
CHUNK = 1000
SQFT_PER_ACRE = 43560.0
SQM_TO_SQFT = 10.763910416709722
UTM = "EPSG:32612"  # UTM 12N

STUB_SQFT = 2000.0       # above this a small parcel is a real lot with a yard, not a unit stub
COMMON_MIN_SQFT = 200.0  # ignore slivers; real common-area parcels run 4k-300k sqft
STUB_SHARE = 0.60        # stubs must dominate the plat's valued parcels (run_provo.py rationale)


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def link(pid: str) -> str:
    # Salt Lake County Assessor parcel detail (moved from slco.org to saltlakecounty.gov).
    # Not verifiable from the build host (host blocked); check in a browser on the next revisit.
    return f"https://apps.saltlakecounty.gov/assessor/new/valuationInfoExpanded.cfm?parcel_id={pid}"


# ── fetch ────────────────────────────────────────────────────────────────────
def _get(params, timeout=300):
    for attempt in range(6):
        try:
            r = requests.post(f"{LAYER}/query", data=params, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            body = json.loads(r.content)
            if "error" in body:  # HTTP 200 with an error body on overload: never "0 features"
                raise RuntimeError(str(body["error"])[:200])
            return body
        except Exception as e:  # noqa: BLE001
            log(f"  retry {attempt + 1}: {type(e).__name__}: {str(e)[:200]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"query failed: {params.get('where', '')[:80]}")


def fetch() -> gpd.GeoDataFrame:
    """Whole county, by OBJECTID chunks (skill §10: id chunks beat offset paging), cached."""
    if GEOM_CACHE.exists():
        log(f"Using cached LIR pull: {GEOM_CACHE.name}")
        return gpd.read_parquet(GEOM_CACHE)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ids = sorted(_get({"where": "1=1", "returnIdsOnly": "true", "f": "json"})["objectIds"])
    log(f"Pulling {len(ids):,} LIR rows in {len(ids) // CHUNK + 1} chunks...")
    chunks = [ids[i:i + CHUNK] for i in range(0, len(ids), CHUNK)]

    def one(chunk):
        body = _get({"objectIds": ",".join(map(str, chunk)), "outFields": OUT_FIELDS,
                     "returnGeometry": "true", "outSR": 4326, "f": "geojson"})
        feats = body.get("features", [])
        if len(feats) != len(chunk):
            raise RuntimeError(f"chunk at id {chunk[0]}: {len(feats)} of {len(chunk)} rows")
        return gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326")

    with ThreadPoolExecutor(6) as ex:
        pages = list(ex.map(one, chunks))
    raw = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs="EPSG:4326")
    raw.to_parquet(GEOM_CACHE, index=False)
    log(f"  cached -> {GEOM_CACHE.name} ({len(raw):,} rows)")
    return raw


# ── helpers ──────────────────────────────────────────────────────────────────
def _polygonal(g):
    if g is None or g.is_empty:
        return g
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    if g.geom_type == "GeometryCollection":
        polys = [p for p in g.geoms if p.geom_type in ("Polygon", "MultiPolygon") and not p.is_empty]
        return (polys[0] if len(polys) == 1 else unary_union(polys)) if polys else None
    return None


def _union(geoms):
    gs = [g for g in geoms if g is not None]
    try:
        return unary_union(gs)
    except Exception:  # noqa: BLE001
        return unary_union([_polygonal(make_valid(g)).buffer(0) for g in gs])


def _fill_holes(g):
    if g is None or g.is_empty:
        return g
    if g.geom_type == "Polygon":
        return Polygon(g.exterior)
    if g.geom_type == "MultiPolygon":
        return MultiPolygon([Polygon(p.exterior) for p in g.geoms])
    return g


def _txt(v):
    return "" if v is None or (isinstance(v, float) and np.isnan(v)) else str(v).strip()


def _dominant(series):
    s = series.dropna()
    return s.mode().iloc[0] if len(s) else None


def categorize(cls, subdiv, houses, bld_val, merged_units, sqft):
    cls, sub = _txt(cls), _txt(subdiv).lower()
    condo = "condo" in sub
    if cls == "Greenbelt":
        return "Agricultural / Rural"
    if cls in ("Vacant", "Undeveloped"):
        return "Vacant Land"
    if cls in ("Commercial - Industrial", "Industrial"):
        return "Industrial"
    if cls in ("Commercial", "Commercial - Office Space", "Commercial - Retail"):
        return "Commercial"
    if (bld_val or 0) <= 0:
        return "Vacant Land"
    if cls == "Commercial - Apartment & Condo":
        return "Condominium" if condo else "Multifamily"
    if cls in ("Residential", "Recreational"):
        if condo:
            return "Condominium"
        if merged_units > 1:  # a merged PUD / townhome development
            return "Townhome"
        if ("pud" in sub or "townho" in sub) and (sqft or 0) < 4000:
            return "Townhome"
        try:
            n = int(_txt(houses) or 1)
        except ValueError:
            n = 1
        return "Multifamily" if n > 1 else "Single Family"
    return "Other"


FILL_M = 40.0      # how far a unit hull may grow into unparcelled ground (tx_common rule 3)
CLUSTER_M = 75.0   # units of one plat further apart than this are separate buildings


def _merge_unparcelled_plats(parcel: gpd.GeoDataFrame, st: pd.DataFrame) -> gpd.GeoDataFrame:
    """Condo plats whose common land is NOT a parcel (no common-area row in the plat, and the
    units sit in a gap between parcels: checked 2026-12-11, 38 of 16,043 such stubs fall inside
    any other parcel). Aspen Plaza Commercial Condo (9400 S, Sandy) is 1,113 office/retail
    units of ~100-240 sqft in three plats, Orchard Country Woods 136 units of 420 sqft.
    Left alone they are hidden as remnants and their value is lost from the map.

    Each plat's units are clustered (CLUSTER_M), and each cluster becomes one parcel: the unit
    hull grown into the surrounding unparcelled ground up to FILL_M, never into another parcel
    or into Overture road right-of-way (tx_common.merge_condo_stubs rule 3). Values summed."""
    plats = set(st.index[(st["n_stub"] >= 2) & (st["n_com"] == 0) & (st["share"] >= STUB_SHARE)])
    is_unit = parcel["plat"].isin(plats) & parcel["_is_stub"].astype(bool) & parcel["_merged_units"].eq(1)
    if not is_unit.any():
        return parcel
    from tx_common import road_row_polygons
    g = parcel.to_crs(UTM)
    units_all = g[is_unit]
    others = g[~is_unit]
    oidx = others.sindex
    roads = road_row_polygons(tuple(parcel[is_unit].total_bounds)).to_crs(UTM)
    ridx = roads.sindex
    rows, how = [], {"hull_fill": 0, "hull_only": 0}
    for plat, units in units_all.groupby("plat"):
        blobs = unary_union(list(units.geometry.buffer(CLUSTER_M)))
        pts = units.geometry.representative_point()
        for blob in getattr(blobs, "geoms", [blobs]):
            cu = units[pts.within(blob).values]
            if len(cu) < 2:
                continue  # a lone unit stays as it is
            ugeom = unary_union(list(cu.geometry))
            zone = ugeom.convex_hull.buffer(FILL_M)
            block = list(others.geometry.iloc[list(oidx.query(zone, predicate="intersects"))])
            block += list(roads.geometry.iloc[list(ridx.query(zone, predicate="intersects"))])
            gap = zone.difference(unary_union(block)) if block else zone
            parts = [p for p in getattr(gap, "geoms", [gap]) if p.distance(ugeom) < 1.0 and p.area > 20]
            # Units are scattered placeholder squares, so their union alone is mostly empty: take
            # their convex hull (minus other parcels / road ROW) as the floor.
            others_near = list(others.geometry.iloc[list(oidx.query(ugeom.convex_hull, predicate="intersects"))])
            hull = ugeom.convex_hull.buffer(3)
            hull = hull.difference(unary_union(others_near)) if others_near else hull
            geom = _polygonal(make_valid(unary_union([ugeom, hull, *parts])))
            how["hull_fill" if parts else "hull_only"] += 1
            row = cu.sort_values("land_val", ascending=False).iloc[0].to_dict()
            row.update({
                "geometry": geom,
                "land_val": cu["land_val"].sum(), "bld_val": cu["bld_val"].sum(),
                "tot_appr_val": cu["tot_appr_val"].sum(), "BLDG_SQFT": cu["BLDG_SQFT"].sum(),
                "PROP_CLASS": _dominant(cu["PROP_CLASS"]), "PARCEL_ACRES": np.nan,
                "taxable": True, "exempt": False, "_merged_units": len(cu),
            })
            rows.append(row)
            g.loc[cu.index, "_consumed"] = True
    consumed = g.index[g.get("_consumed", pd.Series(False, index=g.index)).fillna(False).astype(bool)]
    devs = gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=UTM).to_crs(4326)
    out = parcel.drop(index=consumed)
    out = gpd.GeoDataFrame(pd.concat([out, devs], ignore_index=True), geometry="geometry", crs="EPSG:4326")
    psf = devs["land_val"] / (devs.to_crs(UTM).geometry.area * SQM_TO_SQFT)
    log(f"Unparcelled condo plats: {len(consumed):,} unit stubs -> {len(devs):,} developments "
        f"({how}; land $/sqft p50 ${psf.median():,.0f}, p99 ${psf.quantile(.99):,.0f}, max ${psf.max():,.0f})")
    return out


# ── build ────────────────────────────────────────────────────────────────────
def build(write: bool = False) -> gpd.GeoDataFrame:
    raw = fetch()
    log(f"LIR rows: {len(raw):,}")
    if raw.crs is None:
        raw = raw.set_crs("EPSG:4326")
    n_bad = int((~raw.geometry.is_valid).sum())
    raw["geometry"] = raw["geometry"].apply(
        lambda g: g if (g is not None and g.is_valid) else _polygonal(make_valid(g)))
    raw = raw[raw["geometry"].notna() & ~raw.geometry.is_empty].copy()
    log(f"Repaired {n_bad:,} invalid source geometries")

    for c in ["TOTAL_MKT_VALUE", "LAND_MKT_VALUE", "PARCEL_ACRES", "BLDG_SQFT"]:
        raw[c] = pd.to_numeric(raw[c], errors="coerce")
    raw["pid"] = raw["PARCEL_ID"].astype("string").str.strip()
    raw = raw[raw["pid"].str.fullmatch(r"\d{14}").fillna(False)].copy()

    # ── multi-row parcels: values broadcast -> first; geometry -> union (§2 / §2a) ──
    d = raw[raw["pid"].duplicated(keep=False)]
    log(f"PARCEL_IDs with >1 row: {d['pid'].nunique():,} ({len(d):,} rows)")
    nun = d.groupby("pid")[["LAND_MKT_VALUE", "TOTAL_MKT_VALUE"]].nunique()
    bad = int((nun > 1).any(axis=1).sum())
    log(f"  of which with DIFFERENT values across rows: {bad:,} (taking first; 0 expected)")
    first_cols = ["PARCEL_ADD", "PARCEL_CITY", "TAXEXEMPT_TYPE", "TAX_DISTRICT", "TOTAL_MKT_VALUE",
                  "LAND_MKT_VALUE", "PARCEL_ACRES", "PROP_CLASS", "PRIMARY_RES", "HOUSE_CNT",
                  "SUBDIV_NAME", "BUILT_YR"]
    g = raw.groupby("pid", sort=False)
    parcel = g.agg({**{c: "first" for c in first_cols}, "BLDG_SQFT": "sum"}).reset_index()
    parcel["geometry"] = g["geometry"].apply(_union).values
    parcel = gpd.GeoDataFrame(parcel, geometry="geometry", crs="EPSG:4326")
    log(f"Rows -> parcels: {len(raw):,} -> {len(parcel):,}")

    parcel["land_val"] = parcel["LAND_MKT_VALUE"]
    parcel["tot_appr_val"] = parcel["TOTAL_MKT_VALUE"]
    parcel["bld_val"] = (parcel["tot_appr_val"] - parcel["land_val"].fillna(0)).clip(lower=0).fillna(0)
    cls = parcel["PROP_CLASS"].fillna("")
    ex_type = parcel["TAXEXEMPT_TYPE"].fillna("")
    parcel["exempt"] = cls.str.startswith("Tax Exempt") | (ex_type.ne("") & cls.ne("Greenbelt"))
    parcel["taxable"] = ~parcel["exempt"] & parcel["land_val"].gt(0)
    parcel["plat"] = parcel["pid"].str[:7]  # book + page + block; a condo plat has its own block

    # ── condo / PUD units -> merge DOWN onto the plat's common-area land (§6b) ──
    parcel["_sqft"] = parcel.to_crs(UTM).geometry.area * SQM_TO_SQFT
    # A unit placeholder is either tiny, or drawn bigger (Gateway Blk A, West Quarter: ~3,200
    # sqft squares) while the deed says 0.01 acres, the county's placeholder acreage for units.
    placeholder = pd.to_numeric(parcel["PARCEL_ACRES"], errors="coerce").le(0.01) & parcel["_sqft"].lt(10_000)
    parcel["_is_stub"] = parcel["taxable"] & (parcel["_sqft"].lt(STUB_SQFT) | placeholder)
    parcel["_is_common"] = ~parcel["taxable"] & parcel["_sqft"].ge(COMMON_MIN_SQFT) & \
        ~cls.str.startswith("Tax Exempt")
    st = parcel.groupby("plat").agg(n_val=("taxable", "sum"), n_stub=("_is_stub", "sum"),
                                    n_com=("_is_common", "sum"))
    st["share"] = st["n_stub"] / st["n_val"].replace(0, np.nan)
    merge_plats = set(st.index[(st["n_stub"] >= 2) & (st["n_com"] >= 1) & (st["share"] >= STUB_SHARE)])
    log(f"Condo/PUD plats to merge: {len(merge_plats):,}")

    consumed, dev_rows = set(), []
    sub = parcel[parcel["plat"].isin(merge_plats)]
    for plat, blk in sub.groupby("plat"):
        units, commons = blk[blk["_is_stub"]], blk[blk["_is_common"]]
        row = units.iloc[0].to_dict()
        row.update({
            "pid": units["pid"].iloc[0],
            "geometry": _fill_holes(_union(list(units.geometry) + list(commons.geometry))),
            "land_val": units["land_val"].sum(),
            "bld_val": units["bld_val"].sum(),
            "tot_appr_val": units["tot_appr_val"].sum(),
            "BLDG_SQFT": units["BLDG_SQFT"].sum(),
            "PROP_CLASS": _dominant(units["PROP_CLASS"]),
            "SUBDIV_NAME": _dominant(units["SUBDIV_NAME"]),
            "PARCEL_ACRES": np.nan,  # per-unit shares; the union polygon is the land
            "taxable": True, "exempt": False,
            "_merged_units": len(units),
        })
        dev_rows.append(row)
        consumed.update(units["pid"])
        consumed.update(commons["pid"])
    parcel["_merged_units"] = 1
    if dev_rows:
        devs = gpd.GeoDataFrame(pd.DataFrame(dev_rows), geometry="geometry", crs="EPSG:4326")
        parcel = parcel[~parcel["pid"].isin(consumed)].copy()
        parcel = gpd.GeoDataFrame(pd.concat([parcel, devs], ignore_index=True),
                                  geometry="geometry", crs="EPSG:4326")
        psf = devs["land_val"] / (devs.to_crs(UTM).geometry.area * SQM_TO_SQFT)
        log(f"Condo merge: {int(devs['_merged_units'].sum()):,} unit stubs -> {len(devs):,} "
            f"developments (land $/sqft p50 ${psf.median():,.0f}, p99 ${psf.quantile(.99):,.0f}, "
            f"max ${psf.max():,.0f})")
    parcel = _merge_unparcelled_plats(parcel, st)
    left = parcel["_is_stub"].fillna(False).astype(bool) & parcel["_merged_units"].eq(1)
    log(f"Unit-sized parcels left individual: {int(left.sum()):,}")

    # ── exemption filter ─────────────────────────────────────────────────────
    parcel["exemption_flag"] = (~parcel["taxable"].astype(bool)).astype(int)
    why = np.where(parcel["exempt"].astype(bool), "exempt", "no land value")
    log(f"Excluded: {dict(pd.Series(why[parcel['exemption_flag'].eq(1)]).value_counts())}")
    by_cls = parcel[parcel["exemption_flag"].eq(1)].groupby(parcel["PROP_CLASS"].fillna("(none)")).size()
    log(f"  by class: {by_cls.sort_values(ascending=False).head(8).to_dict()}")
    ex = parcel[parcel["exemption_flag"].eq(0)].copy()
    log(f"Shipped parcels -> {len(ex):,}")

    # ── areas: deed acreage when it agrees with the polygon (Richmond guard), else geodesic ──
    ex["geometry"] = ex["geometry"].apply(
        lambda g: g if (g is None or g.is_valid) else _polygonal(make_valid(g)))
    log("Computing geodesic areas...")
    ex["geom_area_sqft"] = ex["geometry"].apply(gis_area_sqft)
    ex.loc[ex["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    check_area_agreement(ex["geom_area_sqft"], ex["PARCEL_ACRES"] * SQFT_PER_ACRE,
                         label="PARCEL_ACRES", log=log)
    rep = pd.to_numeric(ex["PARCEL_ACRES"], errors="coerce") * SQFT_PER_ACRE
    rep[rep < 1] = np.nan
    ratio = rep / ex["geom_area_sqft"].replace(0, np.nan)
    # PARCEL_ACRES has 2 decimals (0.01 ac = 436 sqft): too coarse for small lots, so under half
    # an acre the polygon wins.
    use_rep = rep.gt(0.5 * SQFT_PER_ACRE) & (ratio.between(0.5, 2.0) | ex["geom_area_sqft"].isna())
    ex["land_area_sqft"] = np.where(use_rep, rep, ex["geom_area_sqft"])
    ex["area_source"] = np.where(use_rep, "reported", "gis")
    ex["land_area_acres"] = ex["land_area_sqft"] / SQFT_PER_ACRE
    ex["likely_remnant"] = (ex["land_area_sqft"] < 500).astype(int)

    # ── classification ───────────────────────────────────────────────────────
    ex["property_land_use_category"] = [
        categorize(c, s, h, b, m, a) for c, s, h, b, m, a in zip(
            ex["PROP_CLASS"], ex["SUBDIV_NAME"], ex["HOUSE_CNT"], ex["bld_val"],
            ex["_merged_units"], ex["land_area_sqft"])]
    ex["land_value"] = pd.to_numeric(ex["land_val"], errors="coerce")
    ex["improvement_value"] = pd.to_numeric(ex["bld_val"], errors="coerce")
    ex["bld_ar"] = pd.to_numeric(ex["BLDG_SQFT"], errors="coerce").fillna(0)
    ex["property_land_use_refined"] = classify_property_refined(
        ex, sf_cutoff=0.67, other_cutoff=0.50,
        exclude_categories=("Other", "Agricultural / Rural"),
        category_col="property_land_use_category",
        land_col="land_value", improvement_col="improvement_value",
        bld_ar_col="bld_ar", fetch_footprints=False)

    ex["full_market_value"] = pd.to_numeric(ex["tot_appr_val"], errors="coerce")
    den = ex["land_area_sqft"].replace(0, np.nan)
    ex["full_market_value_per_sqft"] = ex["full_market_value"] / den
    ex["land_value_per_sqft"] = ex["land_value"] / den
    ex["improvement_value_per_sqft"] = ex["improvement_value"] / den
    ex = add_improvement_ratio_fields(ex, land_col="land_value", improvement_col="improvement_value")
    ex["link"] = ex["pid"].map(link)

    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
               "likely_remnant"]
    for c in COLUMNS:
        if c not in ex.columns:
            ex[c] = np.nan
    final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326")

    # ── post-flight checks + §6a smoke alarms ────────────────────────────────
    assert not ex["pid"].duplicated().any(), "duplicate parcel ids in output"
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"land ${final['current_full_land_value'].sum() / 1e9:,.2f}B | "
        f"market ${final['full_market_value'].sum() / 1e9:,.2f}B")
    a = ex["geom_area_sqft"]
    lv = pd.to_numeric(final["land_value_per_sqft"], errors="coerce")
    shown = lv[final["likely_remnant"] == 0]
    log(f"  footprint sqft p1/p5/p10/p50: {[round(a.quantile(q)) for q in (.01, .05, .10, .50)]}")
    log(f"  sub-500 / sub-1000 sqft: {int((a < 500).sum()):,} / {int((a < 1000).sum()):,}")
    log(f"  land $/sqft as rendered p50/p95/p99/max: ${shown.median():,.2f} / "
        f"${shown.quantile(.95):,.2f} / ${shown.quantile(.99):,.2f} / ${shown.max():,.2f}")
    holes = final.geometry.apply(lambda g: 0 if g is None else sum(
        len(p.interiors) for p in (g.geoms if g.geom_type == "MultiPolygon" else [g])))
    log(f"  parcels with holes: {int((holes > 0).sum()):,}")
    rp = final.geometry.representative_point()
    vc = (rp.x.round(5).astype(str) + "," + rp.y.round(5).astype(str)).value_counts()
    log(f"  stacked footprints: {int((vc > 1).sum()):,} clusters, max stack {int(vc.max())}")
    if write:
        out = DATA_DIR / "saltlake-ut-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


if __name__ == "__main__":
    build(write=True)
