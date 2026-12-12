#!/usr/bin/env python3
"""
Build the Hartford (CT) metro parcel parquet — the contiguous urban core, all from
ONE source so the land-value surface is seamless across town lines.

Connecticut has no county governments; the "City of Hartford" is a tiny ~18 sq mi
core inside a ~1M-person metro of independent towns. For a land-value tool the
town boundary is an administrative artifact — land value is economically continuous
across it — so this city shows the whole urban core and tags each parcel by town
(Houston-style jurisdiction treatment: light up/dim towns via the dropdown).

Source (one layer, all towns, identical schema):
  Connecticut CAMA & Parcel Layer 2024 (CT GIS Office)
  https://services3.arcgis.com/3FL1kr7L4LvwA2Kb/arcgis/rest/services/Connecticut_CAMA_and_Parcel_Layer_2024/FeatureServer/0
  Filtered to the 12 contiguous core towns (Town_Name IN CORE_TOWNS).

Why VALUE-ONLY (no land-use categories): the statewide layer's per-parcel land-use
comes as town-specific CAMA/zoning codes (West Hartford "R-10", Manchester "RA",
Glastonbury "RR"…) with NO shared codebook and NO populated description — so there is
no way to classify use across towns. (The standalone `hartford` city gets real
categories only because the CITY of Hartford publishes its own decoded layer; the
other towns don't.) So this metro build ships the land/building VALUE split +
jurisdiction, and category filters / the Underused tab are disabled in the frontend.

Staggered revaluation: CT revalues every 5 years on offset schedules, so values are in
mixed base years (Hartford 2021, West Hartford 2022, East Hartford 2023, most others
2024). Shown as-is; `valuation_year` ships per parcel and is disclosed in the popup.

Condos: CT does not assess condo land per unit, so condo units come through the state
layer with Appraised_Land=0 (often building=0 too). They're kept but flag as erroneous
in land modes (REALLANDVA<=0), same as the standalone Hartford city.

Exempt: no use codes here, so exemption is an OWNER-keyword heuristic (government /
institutional / religious / utility). Imperfect but excludes the obvious distorting
government & institutional parcels.

Outputs:
- data/jurisidictions/data/hartfordmetro/hartfordmetro-ct-parcels.parquet
- data/jurisidictions/data/hartfordmetro/hartfordmetro-jurisdiction-overlay.geojson
- dated snapshot
"""
from __future__ import annotations

import io
import sys
import time
import numpy as np
import pandas as pd
import geopandas as gpd
import requests
from datetime import datetime
from pathlib import Path
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "data"))
from parcel_calculations import add_improvement_ratio_fields, gis_area_sqft  # noqa: E402
from pyproj import Geod  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "hartfordmetro"
DATA_DIR.mkdir(parents=True, exist_ok=True)
# --county <fips>: every town of a Connecticut planning region (TIGER COUSUB), written as
# county<fips>-ct-* outputs for county_registry; default = the 12 core towns (legacy city).
STEM = "hartfordmetro-ct"
COUNTY = sys.argv[sys.argv.index("--county") + 1] if "--county" in sys.argv else None
if COUNTY:
    STEM = f"county{COUNTY}-ct"
GEOM_CACHE = DATA_DIR / f"{STEM}-raw.parquet"

STATE_URL = ("https://services3.arcgis.com/3FL1kr7L4LvwA2Kb/arcgis/rest/services/"
             "Connecticut_CAMA_and_Parcel_Layer_2024/FeatureServer/0/query")
CORE_TOWNS = ["Hartford", "West Hartford", "East Hartford", "Newington", "Wethersfield",
              "Bloomfield", "Windsor", "Manchester", "South Windsor", "Rocky Hill",
              "Glastonbury", "Farmington"]
FIELDS = ("Town_Name,Parcel_ID,Location_1,Owner,Appraised_Land,Appraised_Building,"
          "Appraised_Outbuilding,Valuation_Year,Land_Acres")
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json, text/plain, */*"}


def county_towns(county_fips: str) -> list[str]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import region_tagging as rt
    stem = "tl_2025_09_cousub"
    z = rt._download(f"{rt.TIGER_BASE}/COUSUB/{stem}.zip", rt.TIGER_DIR / f"{stem}.zip")
    g = gpd.read_file(f"zip://{z}")
    g = g[(g["COUNTYFP"] == county_fips[2:]) & g["LSAD"].ne("00")]
    return sorted(g["NAME"])


if COUNTY:
    CORE_TOWNS = county_towns(COUNTY)
SQFT_PER_ACRE = 43560.0
PAGE = 2000
geod = Geod(ellps="WGS84")

# Owner-keyword exemption (no use codes available metro-wide). Conservative: clear
# government / institutional / religious / utility owners only.
EXEMPT_KW = [
    "CITY OF", "TOWN OF", "STATE OF CONN", "STATE OF CT", " CONNECTICUT ", "UNITED STATES",
    "U S A", "U.S.A", "FEDERAL", "HOUSING AUTHORITY", "BOARD OF ED", "BOARD OF EDUCATION",
    "METROPOLITAN DISTRICT", "REDEVELOPMENT", "HOUSING AUTH", "PUBLIC SCHOOL",
    "CHURCH", "PARISH", "ARCHDIOCESE", "DIOCESE", "CONGREGATION", "TEMPLE", "SYNAGOGUE",
    "MOSQUE", "MINISTR", "ROMAN CATHOLIC", "ST ", "SAINT ", "CEMETERY", "UNIVERSITY",
    "COLLEGE", "ACADEMY", "HOSPITAL", "YMCA", "YWCA", "HABITAT FOR", "RED CROSS",
    "SALVATION ARMY", "GOODWILL", "COMMUNITY CHEST", "EVERSOURCE", "UNITED ILLUMINAT",
    "CONN LIGHT", "WATER POLLUTION", "WATER AUTHORITY", "TRANSIT", "HOUSING & DEV",
    "COUNCIL OF", "FOUNDATION", "TRUST FOR PUBLIC",
]


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def fetch_towns():
    if GEOM_CACHE.exists():
        log(f"Using cache: {GEOM_CACHE.name}")
        return gpd.read_parquet(GEOM_CACHE)
    town_list = ",".join(f"'{t}'" for t in CORE_TOWNS)
    where = f"Town_Name IN ({town_list})"
    # ObjectID batches (POST): deep resultOffset pages on these statewide layers time out, and
    # gpd.read_file cannot read GeoJSON from memory in this environment.
    def post(data):
        for attempt in range(6):
            try:
                r = requests.post(STATE_URL, data=data, headers=HEADERS, timeout=300)
                r.raise_for_status()
                d = r.json()
                if "error" in d:
                    raise RuntimeError(str(d["error"])[:160])
                return d
            except Exception as e:  # noqa: BLE001
                log(f"  retry {attempt+1}: {type(e).__name__}: {str(e)[:120]}")
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"Fetch failed: {where}")
    ids = sorted(post({"where": where, "returnIdsOnly": "true", "f": "json"}).get("objectIds") or [])
    log(f"Pulling {len(ids):,} parcels across {len(CORE_TOWNS)} towns (objectId batches)...")
    pages = []
    for k in range(0, len(ids), 1000):
        d = post({"objectIds": ",".join(map(str, ids[k:k + 1000])), "outFields": FIELDS,
                  "returnGeometry": "true", "outSR": 4326, "f": "geojson"})
        if d["features"]:
            pages.append(gpd.GeoDataFrame.from_features(d["features"], crs="EPSG:4326"))
        if (k // 1000) % 20 == 0:
            log(f"  fetched {min(k + 1000, len(ids)):,}/{len(ids):,}")
    geom = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs="EPSG:4326")
    geom.to_parquet(GEOM_CACHE, index=False)
    log(f"  cached -> {GEOM_CACHE.name} ({len(geom):,} rows)")
    return geom


raw = fetch_towns()
if raw.crs is None:
    raw = raw.set_crs(4326)
elif raw.crs.to_epsg() != 4326:
    raw = raw.to_crs(4326)
raw["geometry"] = raw["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
raw = raw[raw.geometry.notnull() & ~raw.geometry.is_empty].copy()
log(f"Raw parcels: {len(raw):,}; per-town: {raw['Town_Name'].value_counts().to_dict()}")

# Polygons the state layer ships with NO CAMA attributes at all (no address, no values).
# Kept aside before the fillna below: some are the real lot of a record that the state
# join put on a building footprint instead (see "lot re-homing" after the collapse).
_noattr = (raw["Location_1"].isna() & raw["Appraised_Land"].isna()
           & raw["Appraised_Building"].isna())
bare_lots = raw[_noattr].copy()

for c in ["Appraised_Land", "Appraised_Building", "Appraised_Outbuilding"]:
    raw[c] = pd.to_numeric(raw[c], errors="coerce").fillna(0)

# ── dedup: account-broadcast collapse, then footprint collapse ────────────────
# The CT state layer splits ONE account across many GIS polygons and BROADCASTS the
# account's full value onto each (verified: 97% of multi-polygon same-address groups
# carry IDENTICAL land+building). Left alone this both N×-inflates value (skill §2)
# and renders each broadcast polygon as its own tall $/sqft tower (and over-sums the
# H3 hexes). Parcel_ID/link_1 are unusable keys here (blank ' ' / null outside
# Hartford), so key the account on (Town, address, land, building, outbuilding):
# identical value at one address = one account — distinct real parcels essentially
# never share all of address+land+bldg (the 3% of same-address groups with DIFFERING
# values stay separate, which is correct: they're genuine per-unit assessments).
# Blank addresses (~1%, all value-0 ROW/water, dropped later) get a unique key so they
# never merge. Union footprints; take each value ONCE (never sum).
raw["_addr"] = raw["Location_1"].fillna("").astype(str).str.strip().str.upper()
blank = raw["_addr"].str.fullmatch(r"0?\s*") | raw["_addr"].isin(["0", "UNKNOWN"])
raw["_acct"] = (raw["Town_Name"].astype(str) + "|" + raw["_addr"] + "|"
                + raw["Appraised_Land"].astype(str) + "|" + raw["Appraised_Building"].astype(str)
                + "|" + raw["Appraised_Outbuilding"].astype(str))
raw.loc[blank, "_acct"] = "BLANK|" + raw.index.to_series()[blank].astype(str)
log(f"Rows sharing an account (broadcast split): {int(raw['_acct'].duplicated(keep=False).sum()):,}")
first_cols = ["Town_Name", "Parcel_ID", "Location_1", "Owner", "Valuation_Year",
              "Appraised_Land", "Appraised_Building", "Appraised_Outbuilding", "Land_Acres"]


def _collapse(gdf, key):
    g = gdf.groupby(key, dropna=False)
    out = g.agg({c: "first" for c in first_cols if c in gdf.columns})
    out["geometry"] = g["geometry"].apply(
        lambda gs: unary_union([x for x in gs if x is not None]))
    return gpd.GeoDataFrame(out.reset_index(drop=True), geometry="geometry", crs="EPSG:4326")


acct = _collapse(raw, "_acct")
log(f"After broadcast collapse -> {len(acct):,}")


# ── lot re-homing: CAMA records on footprints, their lot polygon left bare ────
# In some towns (Simsbury, Tolland, ...) the state join attaches a parcel's CAMA record
# to a building/unit footprint drawn inside the lot, while the lot polygon itself comes
# through with no attributes. E.g. Simsbury H07-103-034 (995 Hopmeadow St): the record
# says 181.6 acres, $11.9M land / $50M building, but sits on a 15,440 sq ft footprint;
# the 182-acre lot is a separate bare polygon with the same Parcel_ID. Left alone that
# renders as a ~$770/sq ft land tower in a $2/sq ft town; smaller cases (unit records
# carrying a land share on a ~1,000 sq ft footprint) do the same at $100+/sq ft.
# A record belongs to a bare lot L only when the source says so: its footprint sits
# inside L and is under half of L's area, AND either it has L's Parcel_ID (same town), or its
# own Land_Acres is within 0.8-1.25x of L's area. All of a lot's records move onto L as
# ONE feature with their values SUMMED: they are separate accounts (different values),
# not broadcast copies, so summing is right here (the broadcast collapse ran above).
# Only lots whose records carry land value are touched: CT condo complexes with $0 unit
# land (most of West Hartford / Farmington) are left as they are.
def _home_on_lots(acct, bare):
    eq = acct.to_crs(5070)
    own = eq.geometry.area * 10.7639
    acres_sqft = pd.to_numeric(eq["Land_Acres"], errors="coerce") * 43560
    pid = eq["Parcel_ID"].fillna("").astype(str).str.strip()
    b = bare.to_crs(5070).reset_index(drop=True)
    b["_sqft"] = b.geometry.area * 10.7639
    b["_pid"] = b["Parcel_ID"].fillna("").astype(str).str.strip()
    pts = gpd.GeoDataFrame({"i": eq.index}, geometry=eq.geometry.representative_point().values,
                           crs=eq.crs)
    j = gpd.sjoin(pts, b[["_pid", "_sqft", "Town_Name", "geometry"]], predicate="within")
    j = j[j["Town_Name"].values == eq.loc[j["i"], "Town_Name"].values]
    li = j["i"].values
    fit = acres_sqft[li].values / j["_sqft"].values
    keep = ((own[li].values < j["_sqft"].values / 2)
            & (((j["_pid"].values == pid[li].values) & (j["_pid"].values != ""))
               | ((fit >= 0.8) & (fit <= 1.25))))
    j = j[keep]
    # a record inside overlapping bare polygons: take the one whose area best fits it
    j = j.assign(_d=np.abs(np.log(np.clip(acres_sqft[j["i"]].values, 1, None) / j["_sqft"].values)))
    j = j.sort_values("_d").drop_duplicates("i")
    vals = ["Appraised_Land", "Appraised_Building", "Appraised_Outbuilding"]
    drop, moved, lots = [], 0, 0
    bare4326 = bare.to_crs(4326).geometry.reset_index(drop=True)
    for L, grp in j.groupby("index_right"):
        idx = grp["i"].tolist()
        if acct.loc[idx, "Appraised_Land"].sum() <= 0:
            continue
        head = acct.loc[idx, "Appraised_Land"].idxmax()
        for c in vals:
            acct.at[head, c] = acct.loc[idx, c].sum()
        acct.at[head, "Land_Acres"] = pd.to_numeric(acct.loc[idx, "Land_Acres"], errors="coerce").sum()
        acct.at[head, "geometry"] = bare4326.iloc[L]
        drop += [i for i in idx if i != head]
        moved += len(idx); lots += 1
        log(f"  lot {grp['Town_Name'].iloc[0]} {b.at[L, '_pid'] or '(no id)'} "
            f"{b.at[L, '_sqft']:,.0f} sq ft <- {len(idx)} record(s), e.g. "
            f"{acct.at[head, 'Location_1']} (footprint {own[head]:,.0f} sq ft)")
    return acct.drop(index=drop), moved, lots


acct, n_moved, n_lots = _home_on_lots(acct, bare_lots)
log(f"Lot re-homing: {n_moved} records moved onto {n_lots} bare lot polygons")
# Second pass: any remaining exact-footprint stacks (condo units sharing one polygon
# with DIFFERING values) — collapse by representative point so overlapping polygons
# don't double-render / double-count in the hexes. Value first (land=0 for CT condos).
rp = acct.geometry.representative_point()
acct["_rp"] = rp.x.round(5).astype(str) + "," + rp.y.round(5).astype(str)
parcel = _collapse(acct, "_rp")
log(f"After footprint collapse -> {len(parcel):,}")

# ── value model ───────────────────────────────────────────────────────────────
parcel["land_value"] = parcel["Appraised_Land"]
parcel["improvement_value"] = parcel["Appraised_Building"] + parcel["Appraised_Outbuilding"]
parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]

# ── exemption (owner-keyword heuristic) ───────────────────────────────────────
own = parcel["Owner"].fillna("").astype(str).str.upper()
pat = "|".join(k.replace(" ", r"\s") for k in EXEMPT_KW)
parcel["exemption_flag"] = own.str.contains(pat, regex=True, na=False).astype(int)
log(f"Exempt (owner heuristic): {int(parcel['exemption_flag'].sum()):,} "
    f"({100*parcel['exemption_flag'].mean():.1f}%)")
ex = parcel[parcel["exemption_flag"] == 0].copy()
# drop parcels with no value at all (bare ROW / water slivers with 0/0)
noval = (ex["full_market_value"] <= 0)
log(f"Zero-value parcels dropped: {int(noval.sum()):,}")
ex = ex[~noval | (ex["land_value"] > 0)].copy()  # keep land>0 even if total edge-case

# ── jurisdiction tag + reval year ─────────────────────────────────────────────
ex["jurisdiction"] = ex["Town_Name"]
ex["valuation_year"] = pd.to_numeric(ex["Valuation_Year"], errors="coerce").astype("Int64")

# ── canonical fields — geodesic area denominator ──────────────────────────────
log("Computing GIS areas...")
ex["land_area_sqft"] = ex["geometry"].apply(gis_area_sqft)
ex.loc[ex["land_area_sqft"] < 1, "land_area_sqft"] = np.nan
ex["area_source"] = "gis"
ex["land_area_acres"] = ex["land_area_sqft"] / SQFT_PER_ACRE
# Records the lot re-homing above could not place: the source's own Land_Acres says the
# parcel is >= 20x the polygon it sits on, and no bare lot holds it (e.g. Plainville
# 268 Camp St: 5.96 acres on a 1,132 sq ft polygon inside the town ROW polygon; Glastonbury
# Mill St: 64 acres on 28,000 sq ft). Its land value can't be spread over the right area,
# so it is flagged like a sliver rather than shown as a false $/sq ft tower.
_cama_sqft = pd.to_numeric(ex["Land_Acres"], errors="coerce") * SQFT_PER_ACRE
_unplaced = (_cama_sqft >= 20 * ex["land_area_sqft"]) & (ex["land_value"] > 0)
log(f"Unplaceable (Land_Acres >= 20x polygon, no bare lot): {int(_unplaced.sum()):,} "
    f"{ex.loc[_unplaced, 'jurisdiction'].value_counts().to_dict()}")
ex["likely_remnant"] = ((ex["land_area_sqft"] < 500) | _unplaced).astype(int)

den = ex["land_area_sqft"].replace(0, np.nan)
ex["full_market_value_per_sqft"] = ex["full_market_value"] / den
ex["land_value_per_sqft"] = ex["land_value"] / den
ex["improvement_value_per_sqft"] = ex["improvement_value"] / den
ex = add_improvement_ratio_fields(ex, land_col="land_value", improvement_col="improvement_value")

# No metro-wide land-use classification available (see header) -> single placeholder
# category so the frontend's category machinery has a valid field; categories/Underused
# are disabled in the city config.
ex["property_land_use_category"] = "Unclassified"
ex["property_land_use_refined"] = None
ex["link"] = ""

# ── export ────────────────────────────────────────────────────────────────────
COLUMNS = ["geometry", "jurisdiction", "valuation_year", "exemption_flag",
           "property_land_use_category", "property_land_use_refined",
           "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
           "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
           "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
           "likely_remnant"]
for c in COLUMNS:
    if c not in ex.columns:
        ex[c] = np.nan
final = ex[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
final["geometry"] = final["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326")
final = final[final.geometry.notnull() & ~final.geometry.is_empty].copy()
out = DATA_DIR / f"{STEM}-parcels.parquet"
final.to_parquet(out, index=False)
final.to_parquet(DATA_DIR / f"{STEM}-parcels_{datetime.now().strftime('%Y_%m_%d')}.parquet", index=False)
log(f"SAVED {out} | rows {len(final):,}")

# ── town-boundary overlay (dissolve parcels by town) ──────────────────────────
log("Building jurisdiction overlay (dissolve by town)...")
diss = final.dissolve(by="jurisdiction").reset_index()[["jurisdiction", "geometry"]]
diss = diss.rename(columns={"jurisdiction": "name"})
diss["geometry"] = diss["geometry"].simplify(0.00015)
ov = DATA_DIR / f"{STEM}-jurisdiction-overlay.geojson"
diss.to_file(ov, driver="GeoJSON")
log(f"SAVED {ov} ({len(diss)} towns)")

log(f"per-town parcels: {final['jurisdiction'].value_counts().to_dict()}")
log(f"reval years: {final['valuation_year'].value_counts(dropna=False).to_dict()}")
log(f"land_value<=0 (condos/erroneous): {int((final['current_full_land_value']<=0).sum()):,}")
log(f"likely_remnant: {int(final['likely_remnant'].sum()):,}")
lv = final.loc[final["current_full_land_value"] > 0, "land_value_per_sqft"]
log(f"land_value_per_sqft (land>0): p50=${lv.median():.1f} p99=${lv.quantile(.99):.0f} max=${lv.max():.0f}")
log("DONE")
