#!/usr/bin/env python3
"""Wake County, NC (FIPS 37183) canonical parcels: the county source for the `raleighmetro`
bake (Raleigh, Cary, Wake Forest, Apex, Holly Springs, Fuquay-Varina, Garner, ...).

County-first (docs/county-primitive.md): there is no legacy Raleigh build. This replaces the
unmerged single-city `run_raleigh.py` (branch claude/adoring-keller-2b8b72, 2026-11-17), whose
data handling it keeps, minus the city-limits clip. Run through the registry:

    python build_county.py 37183

Raleigh's small Research Triangle Park sliver lies in Durham County, which is not loaded; the
app shows Raleigh as partly loaded there.

UPSTREAM CHECK: every build compares the pinned parcels with the live layer (record count, max
OBJECTID, LAND_VAL / BLDG_VAL sums: the service publishes no edit date) and the pinned roll with
the newest extract on the roll index, and logs what changed. It only warns: nightly edits are
routine, and a build must not depend on the county's server being up. To check on its own, or
to pull a new snapshot (then upload both files under a new raw-sources name and point
Source.raw_files at them):

    python wake_county.py --check-upstream
    python wake_county.py --refresh

SOURCES (public, no token):
- Parcels: Wake County GIS, refreshed nightly; one row per REID with geometry, PIN_NUM,
  LAND_VAL / BLDG_VAL, TYPE_AND_USE, LAND_CLASS, BILLCLASS, DEED_ACRES:
    https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0
  (maps.wakegov.com, the older host AGOL search points at, is blocked from the cloud build
  host; maps.wake.gov is the same server.) Owner / mailing fields are not requested.
  Pulled whole-county by OBJECTID chunks as GeoJSON, cached to wake-nc-parcels-gis.parquet.
  The pull the build uses is pinned in raw-sources (Source.raw_files) next to the roll, so a
  rebuild reads the same parcels as the roll it is joined to, not whatever the nightly layer
  holds that day.
- Real-estate roll: Wake Tax Administration's daily fixed-width extract
  (https://services.wake.gov/realdata_extracts/RealEstData<MMDDYYYY>.zip, layout from the
  "Record Layout.pdf" on wake.gov's Real Estate Property Data Files page). The snapshot used
  is stored in raw-sources us/us-nc/37183-wake/2024/ (Source.raw_files; the folder is the
  valuation year) so a rebuild reads
  the same roll; the build fetches it to data/wake/.

VALUES: North Carolina assesses at 100% of market value as of the county's last general
reappraisal; LAND_VAL / BLDG_VAL are those assessed values.

WHY THE ROLL (add-city skill §6c / §6d): the GIS layer holds ONE polygon per PIN. Condo units
and leasehold improvements (buildings on someone else's land) are separate REIDs with no
polygon. Every such record's PIN (first 10 digits of the roll's 19-character PIN) is the host
parcel's PIN_NUM, so they are summed onto it: an exact key, no spatial heuristic. Wake values a
condo unit entirely as building (unit land = $0), so condo master parcels ship with the
assessor's (near-)$0 land, as for Providence and Hartford (§6d; §6c': not imputed).

ROLL GRAIN (§2): a multi-card REID repeats the REID-level values on every card; that is
asserted, then `first` is taken (never summed).

EXEMPT (exemption_flag = 1, dropped by the bake):
  * BILLCLASS 3 "Exempt" (government, schools, religious, charitable, ...).
  * BILLCLASS 6 "HOME ASSOC" common areas, except condo master parcels that received units:
    NC assesses HOA common area at ~$0 (G.S. 105-277.8); left in, it maps as acres of Vacant.
  * BILLCLASS 4 "Public" (state-assessed utilities, railroads) is categorised Utility and
    dropped with the other non-land categories.
  Polygon-less records that are themselves exempt are not summed, and taxable leaseholds on an
  exempt host (RDU airport, state land) go with the host.

AREA CHECK (skill, 2026-12): DEED_ACRES >= 20x the polygon means the record sits on the wrong
shape; those are flagged likely_remnant (Wake ships no bare lots to move them onto).
"""
from __future__ import annotations

import io
import json
import re
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
sys.path.append(str(Path(__file__).resolve().parent))

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "wake"
GEOM_CACHE = DATA_DIR / "wake-nc-parcels-gis.parquet"
CHUNK_DIR = DATA_DIR / "gis_chunks"

PARCELS_URL = "https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0/query"
ROLL_INDEX = "https://services.wake.gov/realdata_extracts/"
LINK = "https://services.wake.gov/realestate/Account.asp?id="
HEADERS = {"User-Agent": "civicmapper-etl/1.0", "Accept": "application/json, */*"}
# Owner / mailing fields (OWNER, ADDR1-3) are deliberately not requested.
FIELDS = ["OBJECTID", "PIN_NUM", "REID", "CALC_AREA", "DEED_ACRES", "LAND_VAL", "BLDG_VAL",
          "TOTAL_VALUE_ASSD", "BILLCLASS", "HEATEDAREA", "SITE_ADDRESS", "CITY",
          "PLANNING_JURISDICTION", "TYPE_AND_USE", "LAND_CLASS", "EXEMPTDESC", "UNITS"]
SQFT_PER_ACRE = 43560.0
UTM = 32617  # UTM 17N
CHUNK = 1000

# Wake roll record layout (1-based start, width), from "Record Layout.pdf" (wake.gov).
ROLL_SPEC = [("REID", 176, 7), ("CARD", 183, 3), ("BLDG", 295, 11), ("LAND", 306, 11),
             ("PIN", 317, 19), ("BILLCLASS", 345, 1), ("PROPDESC", 346, 40),
             ("LANDCLASS", 386, 1), ("CITY", 612, 3), ("TU", 654, 3)]


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def _req(method, url, **kw):
    for attempt in range(6):
        try:
            r = requests.request(method, url, headers=HEADERS, timeout=300, **kw)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            log(f"  retry {attempt + 1}: {type(e).__name__} {e}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"request failed: {url}")


# ── 1. Parcels (geometry + values), whole county, chunk-cached ───────────────────────────
def fetch_parcels(fresh: bool = False) -> gpd.GeoDataFrame:
    """The pinned pull (raw-sources, via build_county's ensure_raw) when present; else, or with
    fresh=True, a new whole-county pull from the live layer."""
    if GEOM_CACHE.exists() and not fresh:
        log(f"Using cached Wake GIS pull: {GEOM_CACHE.name}")
        return gpd.read_parquet(GEOM_CACHE)
    if fresh and CHUNK_DIR.exists():  # chunks resume a pull; stale ones must not mix in
        for f in CHUNK_DIR.glob("*.geojson"):
            f.unlink()
    CHUNK_DIR.mkdir(parents=True, exist_ok=True)
    ids = sorted(_req("GET", PARCELS_URL, params={"where": "1=1", "returnIdsOnly": "true",
                                                  "f": "json"}).json()["objectIds"])
    chunks = [ids[i:i + CHUNK] for i in range(0, len(ids), CHUNK)]
    log(f"Pulling {len(ids):,} Wake parcels in {len(chunks)} chunks (GeoJSON, by OBJECTID)...")

    def one(k):
        out = CHUNK_DIR / f"c{k:04d}.geojson"
        if out.exists():
            return
        r = _req("POST", PARCELS_URL, data={
            "objectIds": ",".join(map(str, chunks[k])), "outFields": ",".join(FIELDS),
            "returnGeometry": "true", "outSR": 4326, "f": "geojson"})
        n = len(json.loads(r.content).get("features", []))
        if n != len(chunks[k]):
            raise RuntimeError(f"chunk {k}: {n} features for {len(chunks[k])} ids")
        out.write_bytes(r.content)
        if k % 50 == 0:
            log(f"  chunk {k}/{len(chunks)}")

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, range(len(chunks))))
    pages = [gpd.read_file(CHUNK_DIR / f"c{k:04d}.geojson") for k in range(len(chunks))]
    g = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), crs="EPSG:4326")
    assert len(g) == len(ids), f"pulled {len(g):,} of {len(ids):,}"
    g.to_parquet(GEOM_CACHE, index=False)
    for f in CHUNK_DIR.glob("*.geojson"):
        f.unlink()
    CHUNK_DIR.rmdir()
    log(f"  cached -> {GEOM_CACHE.name} ({len(g):,})")
    return g


# ── 1b. Is upstream newer than the pinned snapshot? ────────────────────────────────────
REAPPRAISAL_SHIFT = 0.10   # a county-wide value sum moving this much is a new valuation


def _pinned_roll_blob() -> str:
    from county_registry import COUNTIES
    return next(iter(COUNTIES["37183"].sources[0].raw_files.values()))


def check_upstream() -> dict:
    """Compare the pinned parcel pull and roll with what Wake publishes now; log and return
    the differences. Never raises: a server outage is reported as 'unknown'."""
    out: dict = {}
    try:
        mine = pd.read_parquet(GEOM_CACHE, columns=["OBJECTID", "LAND_VAL", "BLDG_VAL"])
        stats = [("count", "OBJECTID", "n"), ("max", "OBJECTID", "maxoid"),
                 ("sum", "LAND_VAL", "land"), ("sum", "BLDG_VAL", "bldg")]
        r = _req_once("POST", PARCELS_URL, data={"where": "1=1", "f": "json", "outStatistics": json.dumps(
            [{"statisticType": t, "onStatisticField": f, "outStatisticFieldName": o} for t, f, o in stats])})
        live = {k.lower(): float(v) for k, v in r.json()["features"][0]["attributes"].items()}
        pinned = {"n": float(len(mine)), "maxoid": float(mine["OBJECTID"].max()),
                  "land": float(pd.to_numeric(mine["LAND_VAL"], errors="coerce").sum()),
                  "bldg": float(pd.to_numeric(mine["BLDG_VAL"], errors="coerce").sum())}
        shift = {k: (live[k] - pinned[k]) / pinned[k] if pinned[k] else 0.0 for k in ("land", "bldg")}
        if live == pinned:
            out["parcels"] = "same"
            log("Upstream parcels: identical to the pinned snapshot")
        else:
            reval = max(abs(v) for v in shift.values()) >= REAPPRAISAL_SHIFT
            out["parcels"] = "reappraisal" if reval else "edited"
            log(f"Upstream parcels CHANGED since the pinned snapshot: "
                f"{int(live['n'] - pinned['n']):+,} records, {int(live['maxoid'] - pinned['maxoid']):+,} "
                f"new OBJECTIDs, land {shift['land']:+.2%}, buildings {shift['bldg']:+.2%}")
            log("  looks like a NEW VALUATION: refresh the parcels and the roll together and rebuild"
                if reval else "  routine nightly edits (splits, new construction); the snapshot is still usable")
        out["parcel_detail"] = {"pinned": pinned, "live": live}
    except Exception as e:  # noqa: BLE001
        out["parcels"] = "unknown"
        log(f"Upstream parcel check skipped: {type(e).__name__} {e}")
    try:
        pinned_roll = _pinned_roll_blob()
        names = sorted(set(re.findall(r"RealEstData(\d{8})\.zip", _req_once("GET", ROLL_INDEX).text)),
                       key=lambda d: (d[4:], d[:4]))   # MMDDYYYY -> sort by year, then month-day
        newest = f"RealEstData{names[-1]}.zip" if names else None
        out["roll"] = "same" if newest == pinned_roll else ("unknown" if not newest else "newer")
        out["roll_newest"] = newest
        log(f"Upstream roll: pinned {pinned_roll}, newest {newest}"
            + ("" if out["roll"] != "newer" else " (a newer extract exists)"))
    except Exception as e:  # noqa: BLE001
        out["roll"] = "unknown"
        log(f"Upstream roll check skipped: {type(e).__name__} {e}")
    return out


def _req_once(method, url, **kw):
    r = requests.request(method, url, headers=HEADERS, timeout=60, **kw)
    r.raise_for_status()
    return r


# ── 2. Roll (fixed width) ────────────────────────────────────────────────────────────────
ROLL_LOCAL = "wake-nc-realestdata.zip"   # Source.raw_files local name (raw-sources snapshot)


def fetch_roll() -> pd.DataFrame:
    src = DATA_DIR / ROLL_LOCAL
    if not src.exists():
        raise SystemExit(f"missing {src}: run `python raw_sources.py 37183` (raw-sources "
                         "us/us-nc/37183-wake/2024/), or download a RealEstData<MMDDYYYY>.zip "
                         f"from {ROLL_INDEX} to that path")
    z = zipfile.ZipFile(src)
    member = next(n for n in z.namelist() if n.lower().endswith(".txt"))
    log(f"Parsing roll {member} ...")
    df = pd.read_fwf(io.BytesIO(z.read(member)), colspecs=[(s - 1, s - 1 + w) for _, s, w in ROLL_SPEC],
                     names=[n for n, _, _ in ROLL_SPEC], dtype=str, encoding="latin-1")
    for c in ("LAND", "BLDG"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    # REID-level values are repeated on every card: assert, then take first (never sum; §2).
    varies = int(df.groupby("REID")[["LAND", "BLDG"]].nunique().gt(1).any(axis=1).sum())
    log(f"Roll: {len(df):,} card rows, {df['REID'].nunique():,} REIDs; "
        f"REIDs whose values differ across cards: {varies}")
    assert varies == 0, "roll values vary across cards; summing/first logic must be revisited"
    df = df.drop_duplicates("REID")
    # '1714.09 05 9993 000' -> PIN_NUM '1714059993' + suffix '000'
    parts = df["PIN"].fillna("").str.split()
    df["pin10"] = parts.str[0].str[:4] + parts.str[1].fillna("") + parts.str[2].fillna("")
    return df


def categorize(tu, landclass, bld: float) -> str:
    """Wake TYPE_AND_USE code + LAND_CLASS -> coarse category."""
    tu = tu.strip().lstrip("0") if isinstance(tu, str) else ""
    lc = landclass.strip() if isinstance(landclass, str) else ""
    if lc in ("STA", "WSS"):
        return "Utility"
    if lc == "COX":
        return "Condominium"
    if lc in ("AGR", "FOR", "HRT"):
        return "Agricultural / Rural"
    if lc == "VAC" or (not tu and bld <= 0):
        return "Vacant Land"
    if lc == "CEM":
        return "Cemetery"
    if lc == "MHP":
        return "Mobile Home Park"
    if not tu:
        return "Rural / Acreage" if lc in ("AWI", "AHS") else "Other"
    n = int(tu) if tu.isdigit() else -1
    if n in (1, 72):   # 72 "MOBILE": a manufactured home on its own lot, not a park
        return "Single Family"
    if n in (2, 3, 4, 5):
        return "Small Multifamily (2-4 units)"
    if n in (7, 8, 9, 100, 67, 104, 105):
        return "Multifamily"
    if n in (21, 210):
        return "Parking Garage / Deck"
    if n in (28, 29, 30, 31, 32):
        return "Hotel / Motel"
    if n in (11, 12, 34, 36, 37, 38):
        return "Office"
    if n in (79, 80, 83, 84, 85, 86, 88, 90, 92, 94, 95, 96):
        return "Industrial"
    if n in (66, 68, 70, 71, 73, 74, 76, 77, 102, 106, 107, 108, 111, 113, 114):
        return "Institutional"
    if n in (6, 35, 57, 58, 59):
        return "Mixed Use"
    return "Commercial"


# ── 3. Build ─────────────────────────────────────────────────────────────────────────────
def build(write: bool = False) -> gpd.GeoDataFrame:
    from parcel_calculations import (add_improvement_ratio_fields, classify_property_refined,
                                     gis_area_sqft)
    from publish_guard import strip_pii
    from shapely import make_valid

    geom = fetch_parcels()
    check_upstream()
    for c in ("LAND_VAL", "BLDG_VAL", "TOTAL_VALUE_ASSD", "BILLCLASS", "DEED_ACRES", "HEATEDAREA"):
        geom[c] = pd.to_numeric(geom[c], errors="coerce")
    geom = geom[geom.geometry.notna() & ~geom.geometry.is_empty].copy()
    bad = ~geom.geometry.is_valid
    geom.loc[bad, "geometry"] = geom.loc[bad, "geometry"].apply(make_valid)
    log(f"Wake GIS rows: {len(geom):,} ({int(bad.sum()):,} geometries repaired)")

    # Geometry grain preflight (§2a): one row per REID and per PIN expected; union any repeats.
    for key in ("REID", "PIN_NUM"):
        d = geom[geom[key].duplicated(keep=False)]
        log(f"  {key} with >1 geometry row: {d[key].nunique():,}")
    if geom["REID"].duplicated().any():
        same = geom.groupby("REID")[["LAND_VAL", "BLDG_VAL"]].nunique().le(1).all(axis=1)
        assert same.all(), "a REID's polygons carry different values: not a broadcast"
        geom = geom.dissolve(by="REID", aggfunc="first", as_index=False)

    # ── polygon-less roll records (condo units, leaseholds) -> host parcel ──────────────
    roll = fetch_roll()
    extra = roll[~roll["REID"].isin(set(geom["REID"]))].copy()
    log(f"Roll REIDs without a polygon: {len(extra):,} (land ${extra['LAND'].sum() / 1e6:,.1f}M, "
        f"bldg ${extra['BLDG'].sum() / 1e9:,.2f}B); land class "
        f"{extra['LANDCLASS'].value_counts().head(6).to_dict()}")
    ex_extra = extra["BILLCLASS"].eq("3")
    log(f"  of which exempt (not merged): {int(ex_extra.sum()):,}")
    extra = extra[~ex_extra]
    host = extra["pin10"].isin(set(geom["PIN_NUM"]))
    log(f"  host PIN found: {int(host.sum()):,}; orphan (dropped): {int((~host).sum()):,} "
        f"(${extra.loc[~host, 'BLDG'].sum() / 1e6:,.1f}M bldg)")
    extra = extra[host].copy()
    extra["is_unit"] = extra["LANDCLASS"].eq("N")
    agg = extra.groupby("pin10").agg(
        x_land=("LAND", "sum"), x_bldg=("BLDG", "sum"), x_n=("REID", "size"),
        x_units=("is_unit", "sum"),
        x_tu=("TU", lambda s: s.dropna().mode().iloc[0] if s.notna().any() else None))
    if geom["PIN_NUM"].duplicated().any():  # a PIN on two REID polygons: give the units to one
        first = ~geom["PIN_NUM"].duplicated()
        geom["_pin_key"] = geom["PIN_NUM"].where(first)
    else:
        geom["_pin_key"] = geom["PIN_NUM"]
    geom = geom.merge(agg, how="left", left_on="_pin_key", right_index=True)
    for c in ("x_land", "x_bldg", "x_n", "x_units"):
        geom[c] = geom[c].fillna(0)
    assert abs(geom["x_bldg"].sum() - extra["BLDG"].sum()) < 1, "unit value lost in the merge"
    geom["land_val"] = geom["LAND_VAL"].fillna(0) + geom["x_land"]
    geom["bld_val"] = geom["BLDG_VAL"].fillna(0) + geom["x_bldg"]
    geom["n_condo_units"] = geom["x_units"].astype(int)
    log(f"  hosts receiving records: {int((geom['x_n'] > 0).sum()):,} "
        f"(condo hosts {int((geom['x_units'] > 0).sum()):,})")

    # ── classification + exemption ──────────────────────────────────────────────────────
    geom["category"] = [categorize(t, lc, b) for t, lc, b in
                        zip(geom["TYPE_AND_USE"], geom["LAND_CLASS"], geom["bld_val"])]
    is_condo = geom["n_condo_units"] > 0
    unit_cat = geom["x_tu"].fillna("").astype(str).str.lstrip("0").map(
        lambda t: "Condominium" if t in ("", "1", "2", "3", "4", "5", "7", "8", "9")
        else "Commercial Condominium")
    geom.loc[is_condo, "category"] = unit_cat[is_condo]
    hoa = geom["BILLCLASS"].eq(6) & ~is_condo
    exempt = geom["BILLCLASS"].eq(3)
    geom["exemption_flag"] = (exempt | hoa).astype(int)
    log(f"Exempt: billing-class Exempt {int(exempt.sum()):,}, HOA common area {int(hoa.sum()):,}; "
        f"taxable leasehold/unit value on exempt hosts (dropped with them): "
        f"${geom.loc[geom['exemption_flag'].eq(1), 'x_bldg'].sum() / 1e6:,.1f}M")
    novalue = geom["land_val"].add(geom["bld_val"]).le(0) & geom["exemption_flag"].eq(0)
    log(f"Taxable rows with no value at all (dropped): {int(novalue.sum()):,}")
    p = geom[geom["exemption_flag"].eq(0) & ~novalue & ~geom["category"].eq("Utility")].copy()

    # ── areas, roll-acreage check ───────────────────────────────────────────────────────
    p["geom_area_sqft"] = p["geometry"].apply(gis_area_sqft)
    p.loc[p["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    p["land_area_sqft"] = p["geom_area_sqft"]
    p["land_area_acres"] = p["land_area_sqft"] / SQFT_PER_ACRE
    p["area_source"] = "gis"
    deed = p["DEED_ACRES"] * SQFT_PER_ACRE
    ratio = deed / p["geom_area_sqft"]
    log(f"Deed acres vs polygon: median ratio {ratio[deed > 0].median():.3f}; "
        f">5% off {int(((ratio - 1).abs() > 0.05).sum()):,} of {int((deed > 0).sum()):,}")
    wrong_shape = (ratio >= 20) & (p["n_condo_units"] == 0) & (deed > 0)
    log(f"  deed acres >= 20x polygon (record on the wrong shape -> likely_remnant): "
        f"{int(wrong_shape.sum()):,}, land ${p.loc[wrong_shape, 'land_val'].sum() / 1e6:,.1f}M")
    p["likely_remnant"] = ((p["land_area_sqft"].fillna(0) < 500) | wrong_shape).astype(int)

    # ── values + canonical fields ───────────────────────────────────────────────────────
    p["property_land_use_category"] = p["category"]
    p["land_value"] = p["land_val"]
    p["improvement_value"] = p["bld_val"]
    p["bld_ar"] = p["HEATEDAREA"].fillna(0)
    p["property_land_use_refined"] = classify_property_refined(
        p, fetch_footprints=False, exclude_state_class_prefixes=(),
        exclude_categories=("Utility", "Agricultural / Rural", "Cemetery",
                            "Condominium", "Commercial Condominium"))
    p["full_market_value"] = p["land_value"] + p["improvement_value"]
    den = p["land_area_sqft"].replace(0, np.nan)
    p["full_market_value_per_sqft"] = p["full_market_value"] / den
    p["land_value_per_sqft"] = p["land_value"] / den
    p["improvement_value_per_sqft"] = p["improvement_value"] / den
    p = add_improvement_ratio_fields(p, land_col="land_value", improvement_col="improvement_value")
    p["link"] = LINK + p["REID"].astype(str)
    p["parcel_id"] = p["PIN_NUM"]
    p["address"] = p["SITE_ADDRESS"].fillna("").str.strip()
    p["condo_units"] = p["n_condo_units"].where(p["n_condo_units"] > 0)

    COLUMNS = ["geometry", "parcel_id", "exemption_flag", "property_land_use_category",
               "property_land_use_refined", "full_market_value", "full_market_value_per_sqft",
               "land_value", "land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO", "IMPR_LAND_PCT",
               "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source", "likely_remnant",
               "address", "condo_units"]
    final = gpd.GeoDataFrame(p[COLUMNS].rename(columns={"land_value": "current_full_land_value"}),
                             geometry="geometry", crs="EPSG:4326")
    final = strip_pii(final, log=log)

    # ── post-flight checks (§2a, §6a) ───────────────────────────────────────────────────
    assert not final["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    gp = final.to_crs(UTM)
    a = gp.geometry.area * 10.7639
    lv = pd.to_numeric(final["land_value_per_sqft"], errors="coerce")[final["likely_remnant"] == 0]
    log(f"Parcels: {len(final):,}; land ${final['current_full_land_value'].sum() / 1e9:,.2f}B, "
        f"improvements ${final['improvement_value'].sum() / 1e9:,.2f}B")
    log(f"  footprint sqft p1/p5/p10: {[round(a.quantile(q)) for q in (.01, .05, .10)]}; "
        f"sub-500 / sub-1000: {int((a < 500).sum()):,} / {int((a < 1000).sum()):,}")
    log(f"  land $/sqft p50/p95/p99/max: ${lv.median():,.2f} / ${lv.quantile(.95):,.2f} / "
        f"${lv.quantile(.99):,.2f} / ${lv.max():,.2f}")
    c = gp.geometry.representative_point()
    vc = (c.x.round(1).astype(str) + "," + c.y.round(1).astype(str)).value_counts()
    log(f"  stacked footprints: {int((vc > 1).sum()):,} clusters, max stack {int(vc.max())}")
    log(f"  zero-land parcels with a building: "
        f"{int(((final['current_full_land_value'] <= 0) & (final['improvement_value'] > 0)).sum()):,}")
    log(f"  category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"  refined: {final['property_land_use_refined'].value_counts().to_dict()}")
    if write:
        out = DATA_DIR / "wake-nc-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


if __name__ == "__main__":
    if sys.argv[1:] == ["--fetch-only"]:
        fetch_parcels()
    elif sys.argv[1:] == ["--check-upstream"]:
        check_upstream()
    elif sys.argv[1:] == ["--refresh"]:
        fetch_parcels(fresh=True)
        log(f"New pull at {GEOM_CACHE}. Download the newest roll from {ROLL_INDEX} to "
            f"{DATA_DIR / ROLL_LOCAL}, upload both to raw-sources us/us-nc/37183-wake/<valuation "
            "year>/ under new names, and update Source.raw_files in county_registry.py.")
    else:
        build(write=True)
