#!/usr/bin/env python3
"""
Build the City of New Orleans, LA (Orleans Parish) canonical parcel parquet.

New Orleans and Orleans Parish are the same territory, so both sources below are city-only
and no boundary clip is needed.

Geometry and values live in different places (skill §1, "geometry + separate appraisal
export"). The Orleans Parish Assessor publishes no bulk data: its bulk route is a paid records
request and its per-parcel site sits behind a browser challenge, which is NOT scraped. Two
City of New Orleans sources are public, need no login, and together carry everything the map
needs:

- Geometry: City of New Orleans GIS, "Property Information [Parcels]":
  https://gis.nola.gov/arcgis/rest/services/dev/property3/MapServer/15
  ~162k polygons. Fields used: PARID (the assessor's parcel id, e.g. "441-SRAMPARTST"),
  TAXBILLID (tax bill number), SITEADDRESS, UNIT. The owner-name and mailing-address fields on
  that layer are never requested. USECD (a use code) exists but is empty on every row.
- Values: the City's 2026 real-estate tax rolls, https://nola.gov/tax-rolls/ : one PDF book per
  assessment district, one record per tax bill with LAND, IMPROVEMENTS and GROSS ASSESSMENT
  (assessed values), the homestead exemption and the tax billed. Parsed by nola_taxroll.py.
  The roll is the certified 2026 roll the City bills from; later Board of Review / Louisiana
  Tax Commission changes are not reflected.

ASSESSED vs MARKET (Louisiana Constitution, Art. VII, §18(B)):
https://www.legis.la.gov/Legis/Law.aspx?d=206545

    1. Land                                        10%
    2. Improvements for residential purposes       10%
    3. Electric cooperative properties, excl. land 15%
    4. Public service properties, excluding land   25%
    5. Other property                              15%

- LAND is assessed at 10% of fair market value for EVERY class of property, so the land values
  here are exact: market land = assessed land / 0.10. The assessed figure as printed on the
  roll is kept in `assessed_land_value`.
- IMPROVEMENTS are 10% (residential, including apartments) or 15% (commercial, industrial and
  other), and neither public source carries a property class (the roll prints none; the GIS
  layer's USECD is empty). They are converted at the RESIDENTIAL ratio (assessed / 0.10) for
  every parcel and are therefore an ESTIMATE: right for residential buildings, 1.5x too high
  for commercial and industrial ones. `assessed_improvement_value` is the roll's own figure.
  Nothing about the land map depends on this. The Vacant / Underdeveloped classes hold under
  either ratio: "Underdeveloped" needs improvements <= land at the 10% ratio, and at 15% the
  improvements would be smaller still.
- Art. VII §18(C): bona fide agricultural, horticultural, marsh and timber land is assessed at
  10% of USE value, not market. The roll doesn't mark those tracts (mostly marsh in New
  Orleans East), so their "market" land here is use value and reads very low.

Outputs:
- data/jurisidictions/data/neworleans/neworleans-la-parcels.parquet
- data/jurisidictions/data/neworleans/neworleans-la-parcels_YYYY_MM_DD.parquet
- data/jurisidictions/data/neworleans/neworleans-la-singularities.csv

Notes / caveats (see also the notes in viz/src/cities/neworleans.json):
- Join: a roll record is one (tax bill number, parcel id) pair, and so is a GIS row
  (TAXBILLID, PARID). A tax bill number can cover several records with different values, so
  the tax bill number alone is NOT a unique key; see `join_roll`.
- Exempt property: the roll lists exempt parcels with their assessed values but bills them
  $0.00 TOTAL TAX (the Superdome, Tulane, Audubon and City Parks, the hospitals on Canal
  Street, Bayou Sauvage refuge). Those are flagged exempt and dropped, as are parcels with no
  roll record and records assessed at $0. Taxable buildings on untaxed public land (assessed
  land $0: airport hangars, port tenants, ground-lease towers) are dropped too.
- Multi-lot sites: one assessment is often printed against one lot of a site, with the tax
  bill's other lots at $0. Those lots are unioned onto the valued one; see `merge_sites`.
- Condominiums: every unit is its own tax bill carrying its own land value, drawn as a copy
  of the building's lot polygon. Identical footprints collapse to one parcel and the unit
  values are SUMMED (distinct value records on one footprint; skill §2a).

Requires: geopandas, pyarrow, requests, pdfplumber. `truststore` is optional but usually
needed on macOS: gis.nola.gov and nola.gov serve a certificate chain that certifi rejects
(curl accepts it).
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely.geometry import MultiPolygon, Polygon
from shapely.ops import unary_union

try:  # system trust store: see the module docstring
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
sys.path.append(str(Path(__file__).resolve().parent))
from parcel_calculations import (  # noqa: E402
    add_improvement_ratio_fields,
    check_area_agreement,
    classify_property_refined,
    gis_area_sqft,
    land_value_singularities,
)
import nola_taxroll  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "neworleans"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "neworleans-la-geometry.parquet"
ROLL_CACHE = DATA_DIR / "neworleans-la-taxroll-2026.parquet"
ROLL_PDF_DIR = DATA_DIR / "taxrolls"

GIS_LAYER = "https://gis.nola.gov/arcgis/rest/services/dev/property3/MapServer/15"
# Owner name / mailing address fields (OWNERNME1/2, PSTL*) are deliberately not requested.
OUT_FIELDS = "OBJECTID,PARID,TAXBILLID,PARCELID,SITEADDRESS,UNIT,USECD,ASS_SQFT"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124 Safari/537.36",
           "Accept": "application/json, text/plain, */*"}
ID_CHUNK = 250
SQFT_PER_ACRE = 43560.0

# Louisiana Constitution Art. VII §18(B): see the module docstring.
LAND_RATIO = 0.10
IMPROVEMENT_RATIO_RESIDENTIAL = 0.10

BEACON = ("https://beacon.schneidercorp.com/Application.aspx"
          "?AppID=979&LayerID=19792&PageTypeID=4&KeyValue=")


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


# ── 1. geometry: City of New Orleans GIS ───────────────────────────────────────
def fetch_parcels() -> gpd.GeoDataFrame:
    """All parcel polygons. The server (ArcGIS 10.4) pages unreliably with resultOffset, so the
    object ids are listed once and fetched in chunks (skill §10)."""
    if GEOM_CACHE.exists():
        log(f"Geometry cache: {GEOM_CACHE.name}")
        return gpd.read_parquet(GEOM_CACHE)
    s = requests.Session()
    s.headers.update(HEADERS)
    r = s.get(GIS_LAYER + "/query", params={"where": "1=1", "returnIdsOnly": "true", "f": "json"},
              timeout=120)
    r.raise_for_status()
    oids = sorted(r.json()["objectIds"])
    log(f"GIS layer: {len(oids):,} parcels")
    rows, geoms = [], []
    for i in range(0, len(oids), ID_CHUNK):
        data = {"objectIds": ",".join(map(str, oids[i:i + ID_CHUNK])), "outFields": OUT_FIELDS,
                "returnGeometry": "true", "outSR": "4326", "f": "json"}
        for attempt in range(5):
            try:
                r = s.post(GIS_LAYER + "/query", data=data, timeout=180)
                r.raise_for_status()
                feats = r.json()["features"]
                break
            except Exception as e:  # noqa: BLE001 - retry any transport / JSON error
                if attempt == 4:
                    raise
                log(f"  chunk {i}: {e!r}; retrying")
                time.sleep(3 * (attempt + 1))
        for f in feats:
            rows.append(f["attributes"])
            geoms.append(_esri_polygon((f.get("geometry") or {}).get("rings") or []))
        if (i // ID_CHUNK) % 80 == 0:
            log(f"  {min(i + ID_CHUNK, len(oids)):,}/{len(oids):,}")
    gdf = gpd.GeoDataFrame(pd.DataFrame(rows), geometry=geoms, crs="EPSG:4326")
    gdf.to_parquet(GEOM_CACHE, index=False)
    log(f"Saved {GEOM_CACHE.name}: {len(gdf):,} rows")
    return gdf


def _signed_area(ring) -> float:
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:]))


def _esri_polygon(rings):
    """Esri JSON rings -> shapely. Exterior rings are clockwise (negative signed area), holes
    counter-clockwise; each hole belongs to the exterior that contains it."""
    rings = [[tuple(p[:2]) for p in rg] for rg in rings if len(rg) >= 4]
    if not rings:
        return None
    shells = [Polygon(rg) for rg in rings if _signed_area(rg) <= 0]
    holes = [Polygon(rg) for rg in rings if _signed_area(rg) > 0]
    if not shells:  # a lone ring wound the "wrong" way is still the parcel
        shells, holes = holes, []
    polys = []
    for sh in shells:
        mine = [h.exterior.coords for h in holes if sh.contains(h.representative_point())]
        polys.append(Polygon(sh.exterior.coords, mine))
    g = polys[0] if len(polys) == 1 else MultiPolygon(polys)
    return g if g.is_valid else g.buffer(0)


# ── 2. values: the City's 2026 tax rolls ───────────────────────────────────────
def load_roll() -> pd.DataFrame:
    if ROLL_CACHE.exists():
        log(f"Tax-roll cache: {ROLL_CACHE.name}")
        return pd.read_parquet(ROLL_CACHE)
    ROLL_PDF_DIR.mkdir(exist_ok=True)
    for dist in nola_taxroll.DISTRICTS:
        dst = ROLL_PDF_DIR / f"2026-{dist}.pdf"
        if not dst.exists():
            log(f"Downloading 2026 tax roll, district {dist}")
            r = requests.get(nola_taxroll.taxroll_url(dist), headers=HEADERS, timeout=600)
            r.raise_for_status()
            if not r.content.startswith(b"%PDF"):
                raise SystemExit(f"{dist}: not a PDF. The City renames these files; re-check "
                                 "https://nola.gov/tax-rolls/ and update nola_taxroll.TAXROLL_2026")
            dst.write_bytes(r.content)
    log("Parsing the nine district books (about 39,000 pages; 10-20 minutes)...")
    roll = nola_taxroll.parse_books(ROLL_PDF_DIR, log=log)
    roll.to_parquet(ROLL_CACHE, index=False)
    return roll


def check_roll(roll: pd.DataFrame) -> pd.DataFrame:
    """Abort unless the parse reproduces the roll's own arithmetic, then drop exact repeats."""
    bad = roll[~roll["roll_consistent"]]
    log(f"Roll: {len(roll):,} records; GROSS == LAND + IMPROVEMENTS fails on {len(bad):,}")
    if len(bad) > 0.001 * len(roll):
        raise SystemExit("Tax-roll parse does not reconcile; the book layout may have changed.")
    roll = roll[roll["roll_consistent"]].copy()
    n0 = len(roll)
    roll = roll.drop_duplicates(["tax_bill_number", "parcel_id", "assessed_land",
                                 "assessed_improvements", "assessed_total"])
    log(f"Roll: {n0 - len(roll):,} exact repeated records dropped")
    for c in ("assessed_land", "assessed_improvements", "homestead_exemption"):
        roll[c] = roll[c].fillna(0.0)
    log(f"Roll totals: land ${roll.assessed_land.sum():,.0f}  improvements "
        f"${roll.assessed_improvements.sum():,.0f}  gross ${roll.assessed_total.sum():,.0f} (assessed)")
    return roll.reset_index(drop=True)


def join_roll(gis: gpd.GeoDataFrame, roll: pd.DataFrame) -> pd.DataFrame:
    """Give every roll record the GIS row it belongs to. Returns roll + `gis_idx` (NaN if none).

    The tax bill number is not unique on either side: one bill can cover several roll records
    (each its own parcel id and values) and several GIS rows. Matching runs from the most to
    the least specific key, and each GIS row and roll record is used once:
      1. tax bill number + parcel id, both equal;
      2. within one tax bill number, the roll's parcel id is a truncation of the GIS PARID
         (the roll column is narrower than some ids);
      3. a tax bill number with exactly one unmatched record on each side;
      4. parcel id alone, where it is unique on both sides (the GIS tax bill number is stale).
    """
    g = gis[["PARID", "TAXBILLID"]].copy()
    g["PARID"] = g["PARID"].fillna("").astype(str).str.strip()
    g["TAXBILLID"] = g["TAXBILLID"].fillna("").astype(str).str.strip()
    g["gis_idx"] = np.arange(len(g))
    r = roll[["tax_bill_number", "parcel_id"]].copy()
    r["roll_idx"] = np.arange(len(r))
    match = pd.Series(np.nan, index=r["roll_idx"])
    how = pd.Series("", index=r["roll_idx"], dtype=object)

    def take(pairs: pd.DataFrame, label: str):
        pairs = pairs.drop_duplicates("roll_idx").drop_duplicates("gis_idx")
        match.loc[pairs["roll_idx"]] = pairs["gis_idx"].to_numpy()
        how.loc[pairs["roll_idx"]] = label
        log(f"  join step {label}: {len(pairs):,}")

    def left():
        used = set(match.dropna().astype(int))
        return r[match.isna().to_numpy()], g[~g["gis_idx"].isin(used)]

    # 1. both keys
    rr, gg = left()
    take(rr.merge(gg, left_on=["tax_bill_number", "parcel_id"], right_on=["TAXBILLID", "PARID"]),
         "1 bill+parcel")
    # 2. truncated parcel id within the bill
    rr, gg = left()
    c = rr[rr["parcel_id"].str.len() >= 6].merge(gg, left_on="tax_bill_number", right_on="TAXBILLID")
    c = c[[b.startswith(a) or a.startswith(b) for a, b in zip(c["parcel_id"], c["PARID"])]]
    c = c[~c["roll_idx"].duplicated(keep=False) & ~c["gis_idx"].duplicated(keep=False)]
    take(c, "2 bill+truncated parcel")
    # 3. one record on each side of a bill
    rr, gg = left()
    r1 = rr[~rr["tax_bill_number"].duplicated(keep=False)]
    g1 = gg[~gg["TAXBILLID"].duplicated(keep=False) & gg["TAXBILLID"].ne("")]
    take(r1.merge(g1, left_on="tax_bill_number", right_on="TAXBILLID"), "3 bill, one each side")
    # 4. parcel id alone
    rr, gg = left()
    r1 = rr[~rr["parcel_id"].duplicated(keep=False) & rr["parcel_id"].str.len().ge(6)]
    g1 = gg[~gg["PARID"].duplicated(keep=False)]
    take(r1.merge(g1, left_on="parcel_id", right_on="PARID"), "4 parcel id only")

    out = roll.copy()
    out["gis_idx"] = match.to_numpy()
    out["join_step"] = how.to_numpy()
    return out


def merge_sites(p: gpd.GeoDataFrame, max_gap_m: float = 200.0) -> pd.Series:
    """One assessment drawn as several lots -> one footprint (skill §2a, the fragment twin).

    A site assembled from several lots is often assessed as ONE record: the roll prints the
    whole land + improvement value against one parcel id and lists the tax bill's other parcel
    ids at $0 / $0 / $0 (3508 Tulane Ave: $101,700 assessed land on a 3,150 sqft lot, six more
    lots on the same bill at $0; the layer's ASS_SQFT for the valued lot is the 33,901 sqft of
    all seven). Left alone, the value lands on one fragment ($323/sqft against $18 next door)
    and the rest of the site is dropped as unvalued.

    Rule: when a tax bill number has exactly ONE valued GIS row, every $0 or record-less row
    with the same tax bill number, within `max_gap_m` of it, and not sharing its polygon with
    some other valued record, joins that row's footprint. Bills with two or more valued rows
    are left alone: there is no telling which one a $0 lot belongs to.
    """
    fp = p["_fp"].copy()
    valued = p["status"].isin(["taxable", "exempt"])
    bill = p["TAXBILLID"].fillna("").astype(str)
    fp_has_value = set(p.loc[valued, "_fp"])
    cent = p.geometry.to_crs(p.estimate_utm_crs()).representative_point()
    n_sites = n_rows = n_far = n_ambiguous = 0
    shared = bill[bill.ne("") & bill.duplicated(keep=False)]
    for _, idx in shared.groupby(shared).groups.items():
        v = [i for i in idx if valued[i]]
        z = [i for i in idx if not valued[i] and p.at[i, "_fp"] not in fp_has_value]
        if not z:
            continue
        if len(v) != 1:
            n_ambiguous += len(z) if len(v) > 1 else 0
            continue
        near = [i for i in z if cent[i].distance(cent[v[0]]) <= max_gap_m]
        n_far += len(z) - len(near)
        if near:
            fp.loc[near] = fp.at[v[0]]
            n_sites += 1
            n_rows += len(near)
    log(f"Multi-lot sites: {n_rows:,} unvalued lots joined to {n_sites:,} valued records on the "
        f"same tax bill ({n_far:,} skipped as >{max_gap_m:.0f} m away, {n_ambiguous:,} left on "
        f"bills with several valued records)")
    return fp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-only", action="store_true", help="pull the geometry and stop")
    args = ap.parse_args()
    gis = fetch_parcels()
    if args.fetch_only:
        return
    gis = gis[gis.geometry.notna() & ~gis.geometry.is_empty].reset_index(drop=True)
    log(f"GIS parcels with geometry: {len(gis):,}")

    # skill §2a preflight on the raw geometry
    d = gis[gis["PARID"].duplicated(keep=False)]
    log(f"Preflight: PARIDs with >1 geometry row: {d['PARID'].nunique():,}")
    if len(d):  # one parcel drawn as several rows: union the pieces, never keep one (§2a)
        keep = gis[~gis["PARID"].duplicated(keep="first")].set_index("PARID")
        keep["geometry"] = gis.groupby("PARID")["geometry"].agg(lambda s: unary_union(list(s)))
        gis = gpd.GeoDataFrame(keep.reset_index(), geometry="geometry", crs="EPSG:4326")
        log(f"  unioned -> {len(gis):,} rows")

    roll = check_roll(load_roll())
    roll = join_roll(gis, roll)

    # ── 3. roll status per record ──────────────────────────────────────────────
    # The roll lists exempt property with its assessed value and bills it $0.00.
    # A blank TOTAL TAX is not $0.00: on a few dozen records the tax cell runs into a printed
    # note ("6,288.69Special Dis") and doesn't parse; those are billed, so they stay taxable.
    roll["status"] = np.select(
        [roll["assessed_total"] <= 0, roll["total_tax"].eq(0)], ["zero", "exempt"], "taxable")
    log(f"Roll records whose TOTAL TAX cell did not parse (kept as taxable): "
        f"{int((roll['total_tax'].isna() & roll['assessed_total'].gt(0)).sum()):,}")
    un = roll[roll["gis_idx"].isna()]
    log(f"Roll records by status: {roll['status'].value_counts().to_dict()}")
    log(f"Roll records with NO parcel polygon: {len(un):,} "
        f"({un['status'].value_counts().to_dict()}); taxable among them carry "
        f"${un.loc[un.status.eq('taxable'), 'assessed_land'].sum():,.0f} assessed land, "
        f"${un.loc[un.status.eq('taxable'), 'assessed_improvements'].sum():,.0f} assessed improvements")
    un.sort_values("assessed_total", ascending=False).drop(columns=["gis_idx"]).to_csv(
        DATA_DIR / "neworleans-la-roll-unmapped.csv", index=False)

    m = roll.dropna(subset=["gis_idx"]).copy()
    m["gis_idx"] = m["gis_idx"].astype(int)
    if m["gis_idx"].duplicated().any():
        raise SystemExit("a GIS row matched two roll records")
    cols = ["assessed_land", "assessed_improvements", "assessed_total", "homestead_exemption",
            "total_tax", "status", "join_step"]
    p = gis.join(m.set_index("gis_idx")[cols])
    p["status"] = p["status"].fillna("no_record")
    log(f"GIS rows by status: {p['status'].value_counts().to_dict()}")

    # ── 4. stacked footprints: condo units -> ONE parcel, values SUMMED ────────
    # Each condo unit is its own tax bill with its own land + improvement value, drawn as a
    # copy of the building's lot polygon. Distinct value records on one footprint -> sum
    # (skill §2a). Exempt / $0 / unmatched rows on a stack add nothing.
    p["_fp"] = p.geometry.apply(lambda x: x.normalize().wkb)
    p["_fp"] = p.groupby("_fp", sort=False).ngroup()
    p["_fp"] = merge_sites(p)
    tax = p["status"].eq("taxable")
    for c in ("assessed_land", "assessed_improvements", "homestead_exemption"):
        p[c] = p[c].where(tax, 0.0).fillna(0.0)
    p["_tax"] = tax.astype(int)
    p["_piece"] = p.geometry.apply(lambda x: x.normalize().wkb)
    p["_unit"] = (p["UNIT"].notna() & tax).astype(int)
    p["_exempt"] = p["status"].eq("exempt").astype(int)
    p["_rank"] = p["assessed_land"] + p["assessed_improvements"]
    # the record that speaks for the footprint (address, link) is its most valuable taxable one
    p = p.sort_values(["_fp", "_tax", "_rank"], ascending=[True, False, False])
    agg = p.groupby("_fp", sort=False).agg(
        PARID=("PARID", "first"), TAXBILLID=("TAXBILLID", "first"),
        SITEADDRESS=("SITEADDRESS", "first"), ASS_SQFT=("ASS_SQFT", "first"),
        assessed_land=("assessed_land", "sum"),
        assessed_improvements=("assessed_improvements", "sum"),
        homestead_exemption=("homestead_exemption", "sum"),
        value_records=("_tax", "sum"), unit_records=("_unit", "sum"),
        exempt_records=("_exempt", "sum"), rows=("_tax", "size"),
        pieces=("_piece", "nunique"),
        geometry=("geometry", lambda s: s.iloc[0] if s.map(lambda q: q.wkb).nunique() == 1
                  else unary_union(list(s))))
    parcel = gpd.GeoDataFrame(agg, geometry="geometry", crs="EPSG:4326").reset_index(drop=True)
    log(f"Footprints: {len(p):,} GIS rows -> {len(parcel):,}; stacks: "
        f"{int((parcel.rows > 1).sum()):,} (max {int(parcel.rows.max())} rows), holding "
        f"{int(parcel.loc[parcel.rows > 1, 'rows'].sum()):,} rows")
    land_before = p.loc[tax, "assessed_land"].sum()
    if abs(parcel["assessed_land"].sum() - land_before) > 0.5:
        raise SystemExit("stack sum changed the taxable land total")

    # ── 5. exempt / unvalued footprints are dropped ────────────────────────────
    parcel["exemption_flag"] = (parcel["value_records"].eq(0)).astype(int)
    parcel["geom_area_sqft"] = parcel.geometry.apply(gis_area_sqft)
    ex = parcel[parcel.exemption_flag.eq(1)]
    log(f"Dropped (no taxable record): {len(ex):,} footprints, "
        f"{ex.geom_area_sqft.sum() / SQFT_PER_ACRE:,.0f} acres of "
        f"{parcel.geom_area_sqft.sum() / SQFT_PER_ACRE:,.0f}; of them roll-exempt (billed $0): "
        f"{int((ex.exempt_records > 0).sum()):,}")
    ex.assign(acres=ex.geom_area_sqft / SQFT_PER_ACRE)[
        ["PARID", "TAXBILLID", "SITEADDRESS", "acres", "exempt_records", "rows"]
    ].sort_values("acres", ascending=False).to_csv(
        DATA_DIR / "neworleans-la-dropped-footprints.csv", index=False)
    parcel = parcel[parcel.exemption_flag.eq(0)].reset_index(drop=True)

    # Taxable improvements standing on land with NO assessed land value: hangars at Lakefront
    # Airport, port tenants along France Road, boathouses on levee-district land, the towers at
    # the foot of Canal and Poydras on City / port ground leases, housing-authority
    # redevelopments. The land under them is public and untaxed, so painting it as "$0 land"
    # would be wrong; they are left off like other exempt land (Harrisonburg leaseholds).
    lease = parcel["assessed_land"].le(0)
    log(f"Dropped (taxable improvements on untaxed land): {int(lease.sum()):,} footprints, "
        f"{parcel.loc[lease, 'geom_area_sqft'].sum() / SQFT_PER_ACRE:,.0f} acres, "
        f"${parcel.loc[lease, 'assessed_improvements'].sum():,.0f} assessed improvements")
    land_before -= parcel.loc[lease, "assessed_land"].sum()
    parcel = parcel[~lease].reset_index(drop=True)

    # ── 6. canonical fields ────────────────────────────────────────────────────
    parcel.loc[parcel["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    single = parcel["rows"].eq(1) & parcel["pieces"].eq(1)
    check_area_agreement(parcel.loc[single, "geom_area_sqft"],
                         pd.to_numeric(parcel.loc[single, "ASS_SQFT"], errors="coerce"),
                         label="the layer's ASS_SQFT (single-record parcels)", log=log)
    # ASS_SQFT is 0, 1 or blank on thousands of rows and is a unit's floor area on condos, so
    # the polygon is the denominator everywhere.
    parcel["land_area_sqft"] = parcel["geom_area_sqft"]
    parcel["area_source"] = "gis"
    parcel["land_area_acres"] = parcel["land_area_sqft"] / SQFT_PER_ACRE
    parcel["likely_remnant"] = (parcel["land_area_sqft"] < 500).astype(int)

    parcel["assessed_land_value"] = parcel["assessed_land"].astype(float)
    parcel["assessed_improvement_value"] = parcel["assessed_improvements"].astype(float)
    parcel["land_value"] = parcel["assessed_land_value"] / LAND_RATIO
    parcel["improvement_value"] = parcel["assessed_improvement_value"] / IMPROVEMENT_RATIO_RESIDENTIAL
    parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]
    den = parcel["land_area_sqft"].replace(0, np.nan)
    parcel["full_market_value_per_sqft"] = parcel["full_market_value"] / den
    parcel["land_value_per_sqft"] = parcel["land_value"] / den
    parcel["improvement_value_per_sqft"] = parcel["improvement_value"] / den
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value",
                                          improvement_col="improvement_value")

    # ── 7. classification ──────────────────────────────────────────────────────
    # Neither source has a land-use class, so the categories are the few things the roll does
    # say: no improvements, several unit tax bills on one footprint, a homestead exemption.
    parcel["property_land_use_category"] = np.select(
        [parcel["assessed_improvement_value"] <= 0,
         parcel["unit_records"] >= 2,
         parcel["homestead_exemption"] > 0],
        ["Vacant Land", "Condominium", "Residential (homestead exemption)"],
        "Improved (class not published)")
    # One cutoff for everything (single-family can't be told apart). At 0.50 the test is
    # "improvements <= land" on the 10% ratio, which also holds if the building is really
    # assessed at 15%.
    parcel["property_land_use_refined"] = classify_property_refined(
        parcel, sf_cutoff=0.50, other_cutoff=0.50, exclude_categories=(),
        category_col="property_land_use_category", land_col="land_value",
        improvement_col="improvement_value", fetch_footprints=False)

    parcel["address"] = (parcel["SITEADDRESS"].fillna("").astype(str)
                         .str.replace(r",\s*LA\b", "", regex=True).str.strip(" ,"))
    parcel["parcel_id"] = parcel["TAXBILLID"].fillna("").astype(str)
    # The assessor's own per-parcel page (a browser challenge guards it; fine for a person).
    parcel["link"] = BEACON + parcel["PARID"].astype(str)

    # ── 8. export ──────────────────────────────────────────────────────────────
    columns = ["geometry", "exemption_flag", "property_land_use_category",
               "property_land_use_refined", "full_market_value", "full_market_value_per_sqft",
               "land_value", "land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "assessed_land_value", "assessed_improvement_value",
               "TLLDIMPROV", "IMPR_LAND_RATIO", "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "address",
               "parcel_id", "value_records", "link", "land_area_acres", "area_source",
               "likely_remnant"]
    final = parcel[columns].rename(columns={"land_value": "current_full_land_value"})
    final["geometry"] = final["geometry"].apply(
        lambda x: x if x is None or x.is_valid else x.buffer(0))
    final = gpd.GeoDataFrame(final, geometry="geometry", crs="EPSG:4326")
    out = DATA_DIR / "neworleans-la-parcels.parquet"
    final.to_parquet(out, index=False)
    final.to_parquet(DATA_DIR / f"neworleans-la-parcels_{datetime.now().strftime('%Y_%m_%d')}.parquet",
                     index=False)
    log(f"SAVED {out} | rows {len(final):,}")
    log(f"land ${final.current_full_land_value.sum():,.0f} (market)  improvements "
        f"${final.improvement_value.sum():,.0f} (est.)  acres {final.land_area_acres.sum():,.0f}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"likely_remnant: {int(final['likely_remnant'].sum()):,}")

    # Post-flight (skill §2a): shipped land == the taxable roll's land for the mapped records.
    assert abs(final["assessed_land_value"].sum() - land_before) < 0.5

    # ── §6a smoke alarms ───────────────────────────────────────────────────────
    log("--- condo/stub smoke alarms (skill §6a) ---")
    a = parcel["geom_area_sqft"]
    lv = pd.to_numeric(final["land_value_per_sqft"], errors="coerce")
    log(f"  footprint sqft p1/p5/p10: {[round(a.quantile(q)) for q in (.01, .05, .10)]}")
    log(f"  sub-500 / sub-1000 sqft footprints: {int((a < 500).sum()):,} / {int((a < 1000).sum()):,}")
    log(f"  land $/sqft p50/p95/p99/max: ${lv.median():,.2f} / ${lv.quantile(.95):,.2f} / "
        f"${lv.quantile(.99):,.2f} / ${lv.max():,.2f}")
    rp = final.geometry.representative_point()
    vc = (rp.x.round(5).astype(str) + "," + rp.y.round(5).astype(str)).value_counts()
    log(f"  stacked clusters: {int((vc > 1).sum())}, max stack: {int(vc.max())}")
    holes = final.geometry.apply(lambda g: 0 if g is None else sum(
        len(q.interiors) for q in (g.geoms if g.geom_type == "MultiPolygon" else [g])))
    log(f"  parcels with interior rings (holes): {int((holes > 0).sum()):,}")
    log(f"  zero land value (renders as gp-error): "
        f"{int((final['current_full_land_value'].fillna(0) <= 0).sum()):,}")
    log(f"  bounds: {[round(v, 4) for v in final.total_bounds]}")

    # Singularity sweep (skill §10): land $/sqft far above the parcel's own neighbourhood.
    sweep = land_value_singularities(final[final.likely_remnant.eq(0)])
    sweep = sweep.join(final[["address", "parcel_id", "value_records",
                              "property_land_use_category"]])
    sweep.to_csv(DATA_DIR / "neworleans-la-singularities.csv")
    log(f"  singularities (>=4x the 300 m median, city top 10%): {len(sweep):,} "
        f"-> neworleans-la-singularities.csv")
    log("DONE")


if __name__ == "__main__":
    main()
