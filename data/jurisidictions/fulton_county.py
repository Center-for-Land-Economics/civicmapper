#!/usr/bin/env python3
"""Fulton County, GA (FIPS 13121) canonical parcels for the ``atlantametro`` bake.

County-first (docs/county-primitive.md): Atlanta is a view over this county bake. Atlanta also
extends into DeKalb County, but DeKalb's public IASWorld layer currently publishes total value
while its LNDVALUE field is empty. Until a public land/building split is available, the Atlanta
view is intentionally partial rather than deriving a fictional split.

SOURCE (public, no token): Fulton County's live basemap parcel layer (layer 105), which carries
the fields omitted from the lighter OpenData layer: 2027 appraised land and improvement values,
land use, class, exemption code, acreage, address and geometry.

  https://gismaps.fultoncountyga.gov/arcgispub/rest/services/
      Basemap/FultonStreetBaseMap/MapServer/105

Fulton publishes full appraised (fair-market) values in LandAppr and ImprAppr; the 40% Georgia
assessment fields are deliberately not used. Owner and mailing fields are not requested.

GRAIN: ParcelID and FeatureID are unit-level records. Condominium units have distinct ids and
per-unit values but often repeat an identical polygon. Shared condo geometries are grouped
with any co-located taxable accounts, including commercial units. Placeholder geometries may
be recovered from an enclosing common parcel or a documented reference/building footprint.
Independent accounts with major area discrepancies use reported acreage when appropriate.
Separately assessed improvement interests are grouped onto corroborated ground parcels;
exempt values remain excluded. Unresolved condo and rectangular improvement-only account
stubs without reported acreage are flagged as remnants.

Optional geometry inputs: run this module with --fetch-buildings to cache Overture real
building outlines. Set FULTON_GEOMETRY_REFERENCE to a prior official parcel GeoParquet
(PARCELID and geometry columns) for corroborated independent-account corrections. Neither
input changes appraised values, and neither cache should be committed to Git.
Run --fetch-city-lots for the City of Atlanta cadastral survey lot layer, including
active condo and stacked lots. These are independent of the tax-account polygons.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely import make_valid, union_all
from shapely.geometry import Polygon, MultiPolygon

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "fulton"
GEOM_CACHE = DATA_DIR / "fulton-ga-parcels-2027.parquet"
BUILDING_CACHE = DATA_DIR / "fulton-building-footprints.parquet"
CITY_LOT_CACHE = DATA_DIR / "atlanta-cadastral-lots.parquet"
CITY_CONDO_CACHE = DATA_DIR / "atlanta-cadastral-condos.parquet"
CITY_LOT_LAYER = ("https://gis.atlantaga.gov/dpcd/rest/services/"
                  "LandUsePlanning/CadastralLots/MapServer/17")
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


def _request(params, *, timeout=300, layer=LAYER):
    for attempt in range(6):
        try:
            response = requests.post(f"{layer}/query", data=params, headers=HEADERS,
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


def fetch_city_lots(condos=False):
    """Download official active City of Atlanta survey-based lots (not tax accounts)."""
    cache = CITY_CONDO_CACHE if condos else CITY_LOT_CACHE
    if cache.exists():
        log(f"Using cached city lots: {cache.name}")
        return gpd.read_parquet(cache)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    where = "STATUS = 'A' AND FCODE IN ('CONDO MULTI', 'STACKED LOT')" if condos else "STATUS = 'A' AND FCODE = 'CITY LOT'"
    _, body = _request({"where": where, "returnIdsOnly": "true", "f": "json"},
                       layer=CITY_LOT_LAYER)
    ids = sorted(body.get("objectIds") or [])
    if not ids:
        raise RuntimeError("Atlanta city lot query returned no IDs")
    fields = "OBJECTID,PIN,OLD_PIN,LOTID,STATUS,FCODE,ACRES,GIS_ACRES,PLAT_NAME,BOOK,PAGE,PLAT_ID,SITEADDRESS"
    chunks = [ids[i:i+500] for i in range(0, len(ids), 500)]
    log(f"Downloading {len(ids):,} active city cadastral lots ({len(chunks)} chunks)")
    def one(item):
        i, batch = item
        _, page = _request({"objectIds": ",".join(map(str, batch)), "outFields": fields,
                           "returnGeometry": "true", "outSR": 4326, "f": "geojson"},
                          layer=CITY_LOT_LAYER)
        features = page.get("features", [])
        if len(features) != len(batch):
            raise RuntimeError(f"City lots chunk {i}: {len(features)} of {len(batch)}")
        if i % 10 == 0:
            log(f"  city lot chunk {i+1}/{len(chunks)}")
        return gpd.GeoDataFrame.from_features(features, crs=4326)
    with ThreadPoolExecutor(5) as executor:
        pages = list(executor.map(one, enumerate(chunks)))
    lots = gpd.GeoDataFrame(pd.concat(pages, ignore_index=True), geometry="geometry", crs=4326)
    assert len(lots) == len(ids) and lots.OBJECTID.nunique() == len(ids)
    lots.to_parquet(cache, index=False)
    log(f"Saved {len(lots):,} active city cadastral lots to {cache}")
    return lots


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


def _shape_digest(geometry) -> str:
    return hashlib.blake2b(geometry.wkb, digest_size=16).hexdigest()


def _sum_accounts(group: gpd.GeoDataFrame, geometry=None):
    """Keep a representative account, but conserve each independently assessed value."""
    units = group.get("_unit_count", pd.Series(1, index=group.index)).fillna(1)
    condo = group["LUCode"].fillna("").astype(str).str.upper().isin(CONDO_CODES)
    row = group.loc[condo].iloc[0].copy() if condo.any() else group.iloc[0].copy()
    for column in ("LandAppr", "ImprAppr", "TotAppr"):
        row[column] = group[column].sum(min_count=1)
    row["_unit_count"] = int(units.sum())
    row["condo_units"] = int(units.sum()) if condo.any() else np.nan
    if geometry is not None:
        row.geometry = geometry
    return row


def _merge_condos(parcel: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """One geometry per development, including mixed commercial/parking accounts.

    A shared polygon with at least one condo code is evidence of a stacked development.
    Do not merge arbitrary neighbouring properties or unrelated non-condo records.
    """
    p = parcel.copy().reset_index(drop=True)
    p["_shape"] = p.geometry.apply(_shape_digest)
    p["_shared_geometry"] = p["_shape"].duplicated(keep=False)
    p["_unit_count"] = 1
    p["condo_units"] = np.nan
    is_condo = p["LUCode"].fillna("").astype(str).str.upper().isin(CONDO_CODES)
    shapes = set(p.loc[is_condo, "_shape"])
    member = p["_shape"].isin(shapes)
    rows = [_sum_accounts(g) for _, g in p[member].groupby("_shape", sort=False)]
    rest = p[~member].copy()
    if rows:
        rest = pd.concat([rest, pd.DataFrame(rows)], ignore_index=True)
    return gpd.GeoDataFrame(rest.drop(columns="_shape"), geometry="geometry", crs=parcel.crs)


def _outer(g):
    if g.geom_type == "Polygon":
        return Polygon(g.exterior)
    if g.geom_type == "MultiPolygon":
        return MultiPolygon([Polygon(part.exterior) for part in g.geoms])
    return g


def _tax_map_prefix(ids):
    # Fulton identifiers encode the tax-map block, not a unique condominium plat.
    # Use only as corroboration of spatial enclosure, never as a sole join key.
    return ids.astype(str).str.replace(r"\s+", "", regex=True).str[:10]


def _merge_onto_parents(parcel, commons):
    """Recover official common-area geometry only for unambiguous enclosed condo stubs."""
    p = parcel.to_crs(UTM).reset_index(drop=True)
    p["_geometry_source"] = "gis"
    c = commons.to_crs(UTM).reset_index(drop=True)
    c = c[c.area * 10.7639 >= 1000].copy()
    stub = (p.geometry.area * 10.7639 < 1000) & p["condo_units"].notna()
    if not stub.any() or c.empty:
        return p.to_crs(parcel.crs)
    points = p.loc[stub, ["ParcelID", "geometry"]].copy()
    points["prefix"] = _tax_map_prefix(points["ParcelID"])
    points.geometry = points.representative_point()
    outer = c[["ParcelID", "geometry"]].copy()
    outer["prefix"] = _tax_map_prefix(outer["ParcelID"])
    outer.geometry = outer.geometry.map(_outer)
    hits = gpd.sjoin(points, outer[["prefix", "geometry"]], predicate="within")
    hits = hits[hits.prefix_left.eq(hits.prefix_right)]
    hits = hits.loc[~hits.index.duplicated(keep=False)]
    rows, used = [], []
    for parent_idx, match in hits.groupby("index_right"):
        members = p.loc[match.index]
        # Keep unrelated holes (e.g. separately owned fee-simple parcels). Only
        # union the actual matched unit polygons into the common-area geometry.
        foot = union_all([c.loc[parent_idx, "geometry"], *members.geometry])
        if foot.is_empty or not foot.is_valid or foot.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        other = [i for i in p.sindex.query(foot, predicate="intersects") if i not in match.index]
        if other and p.iloc[other].geometry.intersection(foot).area.sum() > 0.05 * foot.area:
            continue
        row = _sum_accounts(members, foot)
        row["_geometry_source"] = "common_area"
        rows.append(row)
        used.extend(match.index)
    log(f"Common-area recovery: {len(used):,} unit footprints -> {len(rows):,} developments")
    if rows:
        p = gpd.GeoDataFrame(pd.concat([p.drop(index=used), pd.DataFrame(rows)], ignore_index=True),
                             geometry="geometry", crs=UTM)
    return p.to_crs(parcel.crs)


def _recover_split_interests(parcel, exempt_land):
    """Recover ground parcels for independently assessed improvements/leaseholds.

    Fulton uses tiny account polygons (often squares) for improvements, while
    the ground is a separate taxable or exempt account. Match only missing-area,
    zero-land, non-condo improvement accounts to substantially larger enclosing
    land polygons, corroborated by tax-map land lot/block. A multi-lot match is
    allowed only across land-only exempt parcels fully covering the account.
    Never add exempt assessed values to the taxable totals.
    """
    p = parcel.to_crs(UTM).reset_index(drop=True)
    e = exempt_land.to_crs(UTM).reset_index(drop=True)
    e = e[e.LandAppr.gt(0)].copy()
    e["_exempt_parent"] = True
    base = p[p.LandAppr.gt(0) & p.condo_units.isna()].copy()
    base["_exempt_parent"] = False
    base["_pidx"] = base.index
    parents = gpd.GeoDataFrame(pd.concat([base, e], ignore_index=True), crs=UTM)
    parents = parents[parents.area.ge(1000)].reset_index(drop=True)
    parents["ground"] = parents.geometry
    parents.geometry = parents.geometry.map(_outer)
    parents = parents[parents.geometry.is_valid].reset_index(drop=True)
    split = (p.condo_units.isna() & p.LandAppr.eq(0) & p.ImprAppr.gt(0)
             & p.LandAcres.fillna(0).le(0) & p._geometry_source.eq("gis"))
    # Certain documented public-housing improvement accounts retain a nonzero
    # acreage; these are eligible too, but still require spatial proof.
    split |= (p.condo_units.isna() & p.LandAppr.eq(0) & p.ImprAppr.gt(0)
              & p.LUCode.isin({"2H1", "2H2"}) & p._geometry_source.eq("gis"))
    matched = {}
    def lot_key(pid):
        return "".join(str(pid).split())[:6]
    def block_key(pid):
        v = "".join(str(pid).split())
        return v[:8] if "LL" in v else v[:10]
    for idx, row in p.loc[split].iterrows():
        g = row.geometry
        if g.is_empty or not g.is_valid or g.area <= 0:
            continue
        candidates = parents.iloc[parents.sindex.query(g, predicate="intersects")].copy()
        candidates = candidates[candidates.area >= 2*g.area]
        if candidates.empty:
            continue
        shares = candidates.geometry.intersection(g).area / g.area
        # A matching interior ring is direct cadastral evidence even when the
        # account identifier uses a neighboring tax-map land lot. It also
        # distinguishes nested parcels whose filled envelopes overlap.
        exact_holes = []
        for j, candidate in candidates.loc[shares.ge(.95)].iterrows():
            ground = candidate.ground
            parts = [ground] if ground.geom_type == "Polygon" else (
                list(ground.geoms) if ground.geom_type == "MultiPolygon" else [])
            for part in parts:
                if any((hole := Polygon(ring)).intersection(g).area >= .98*max(hole.area, g.area)
                       for ring in part.interiors):
                    exact_holes.append(j)
                    break
        if len(exact_holes) == 1:
            matched[idx] = set(exact_holes)
            continue
        if exact_holes:
            continue
        candidates = candidates[candidates.ParcelID.map(lot_key).eq(lot_key(row.ParcelID))]
        shares = shares.loc[candidates.index]
        full = candidates.loc[shares.ge(.95)]
        # For improved exempt ground, require a matching site address or exact
        # cadastral hole; the latter was handled above.
        full = full[~full._exempt_parent | full.ImprAppr.fillna(0).eq(0)
                    | full.get("Address", pd.Series("", index=full.index)).map(_site_key).eq(_site_key(row.get("Address", "")))]
        if len(full) > 1:
            direct = full[full.ground.map(lambda ground: ground.intersection(g).area >= .95*g.area)]
            if len(direct) == 1:
                full = direct
        if len(full) == 1:
            parent = full.iloc[0]
            if not parent._exempt_parent and block_key(parent.ParcelID) != block_key(row.ParcelID):
                continue
            matched[idx] = set(full.index)
        elif full.empty:
            multi = candidates.loc[shares.ge(.05) & candidates._exempt_parent
                                   & candidates.ImprAppr.fillna(0).eq(0)]
            if len(multi) < 2:
                continue
            united = multi.geometry.union_all()
            if united.intersection(g).area < .95*g.area:
                continue
            if multi.area.sum() > 1.01*united.area:
                continue
            matched[idx] = set(multi.index)
    # Accounts sharing any ground parcel form one site, so land is never counted twice.
    groups = []
    for idx, ground_ids in matched.items():
        linked = [(members, ids) for members, ids in groups if ids & ground_ids]
        members = {idx}
        for old_members, old_ids in linked:
            members |= old_members
            ground_ids |= old_ids
            groups.remove((old_members, old_ids))
        groups.append((members, ground_ids))
    rows, used = [], set()
    for members, ground_ids in groups:
        grounds = parents.loc[sorted(ground_ids)]
        taxable = set(grounds.loc[~grounds._exempt_parent, "_pidx"].astype(int))
        ids = members | taxable
        foot = union_all([*grounds.ground, *p.loc[sorted(members)].geometry], grid_size=0.01)
        if foot.is_empty or not foot.is_valid or foot.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        other = [i for i in p.sindex.query(foot, predicate="intersects") if i not in ids]
        if other and p.iloc[other].geometry.intersection(foot).area.sum() > .05*foot.area:
            continue
        # Keep the real improvement account as the representative, not the exempt land.
        row = _sum_accounts(p.loc[[*sorted(members), *sorted(taxable)]], foot)
        row["_geometry_source"] = "split_interest_ground"
        rows.append(row)
        used.update(ids)
    log(f"Split-interest recovery: {len(used):,} taxable accounts -> {len(rows):,} ground sites")
    if rows:
        p = gpd.GeoDataFrame(pd.concat([p.drop(index=list(used)), pd.DataFrame(rows)],
                                     ignore_index=True), geometry="geometry", crs=UTM)
    result = p.to_crs(parcel.crs)
    # Reprojection can collapse minute ring fragments left by cadastral unions.
    bad = result._geometry_source.eq("split_interest_ground") & ~result.geometry.is_valid
    for idx, geometry in result.loc[bad, "geometry"].items():
        repaired = make_valid(geometry)
        if repaired.geom_type == "GeometryCollection":
            repaired = union_all([g for g in repaired.geoms if g.geom_type in ("Polygon", "MultiPolygon")])
        if repaired.is_empty or not repaired.is_valid or repaired.geom_type not in ("Polygon", "MultiPolygon"):
            raise ValueError("Invalid recovered split-interest ground")
        result.at[idx, "geometry"] = repaired
    return result


def _site_key(address):
    # A street number and first street token corroborate spatial matches. Not
    # a standalone identifier: shared sites may have multiple street addresses.
    return " ".join(str(address).upper().split()[:2])


def _merge_onto_existing_condos(parcel):
    """Keep an existing full county condo footprint when unit stubs lie inside it.

    An already mapped multi-account condominium is stronger evidence than a
    partial cadastral sublot or a building proxy. Require complete containment,
    matching street and tax-map block, and one unambiguous parent.
    """
    p = parcel.to_crs(UTM).reset_index(drop=True)
    gis = p["_geometry_source"].eq("gis")
    area = p.area * 10.7639
    stub = gis & p.condo_units.notna() & area.lt(1100)
    parent = gis & p.condo_units.gt(1) & area.ge(1100)
    if not stub.any() or not parent.any():
        return parcel
    fields = ["geometry", "Address", "ParcelID"]
    left, right = p.loc[stub, fields].copy(), p.loc[parent, fields].copy()
    for frame in (left, right):
        frame["site"] = frame.Address.map(_site_key)
        frame["block"] = _tax_map_prefix(frame.ParcelID)
    hits = gpd.sjoin(left[["geometry", "site", "block"]], right[["geometry", "site", "block"]], predicate="within")
    hits = hits[hits.site_left.eq(hits.site_right) & hits.block_left.eq(hits.block_right)]
    hits = hits.loc[~hits.index.duplicated(keep=False)]
    rows, used = [], set()
    for idx, match in hits.groupby("index_right"):
        ids = [idx, *match.index]
        foot = p.at[idx, "geometry"]
        other = p.iloc[[j for j in p.sindex.query(foot, predicate="intersects") if j not in ids]].geometry
        overlap = other.intersection(foot).area
        if overlap.sum() > .05 * foot.area or (overlap > .2 * other.area).any():
            continue
        row = _sum_accounts(p.loc[ids], foot)
        row["_geometry_source"] = "gis_parent"
        rows.append(row)
        used.update(ids)
    log(f"Existing county condo recovery: {len(used):,} features -> {len(rows):,} developments")
    if rows:
        p = gpd.GeoDataFrame(pd.concat([p.drop(index=list(used)), pd.DataFrame(rows)], ignore_index=True),
                             geometry="geometry", crs=UTM)
    return p.to_crs(parcel.crs)


def _recover_city_lots(parcel, city_lots):
    """Use a unique active cadastral lot enclosing condo units or their building.

    Include separately assessed accounts on the same documented site only when
    they are physically contained and have the same street address and land lot.
    Reject unrelated overlapping properties, not just nearby geometry.
    """
    if city_lots is None or city_lots.empty:
        return parcel
    p = parcel.to_crs(UTM).reset_index(drop=True)
    c = city_lots.to_crs(UTM).copy()
    c = c[c["STATUS"].eq("A") & c["FCODE"].isin({"CITY LOT", "CONDO MULTI", "STACKED LOT"})]
    c = c[c.geometry.notna() & ~c.geometry.is_empty & c.geometry.is_valid]
    c = c[c.geom_type.isin(["Polygon", "MultiPolygon"])].copy()
    # Some recorded condominium plats have a large common lot and many small
    # unit holes. Reassemble only contiguous, explicitly named condo plats with
    # identical book/page and one dominant lot. This is not a spatial buffer.
    if {"PLAT_NAME", "BOOK", "PAGE"}.issubset(c.columns):
        named = c[c.PLAT_NAME.fillna("").str.contains("CONDOMINIUM", case=False)
                  & c.BOOK.notna() & c.PAGE.notna()]
        plat_rows, plat_used = [], []
        for _, group in named.groupby(["PLAT_NAME", "BOOK", "PAGE"]):
            if len(group) < 2:
                continue
            areas = group.area
            if areas.max() < .8 * areas.sum():
                continue
            united = group.geometry.union_all()
            if united.geom_type != "Polygon" or not united.is_valid:
                continue
            row = group.loc[areas.idxmax()].copy()
            row.geometry = united
            plat_rows.append(row)
            plat_used.extend(group.index)
        if plat_rows:
            c = gpd.GeoDataFrame(pd.concat([c.drop(index=plat_used), pd.DataFrame(plat_rows)],
                                          ignore_index=True), geometry="geometry", crs=UTM)
    c = c[c.area * 10.7639 >= 1000].copy()
    c["_shape"] = c.geometry.normalize().to_wkb()
    c = c.drop_duplicates("_shape").drop(columns="_shape").reset_index(drop=True)
    suspect = (p["condo_units"].notna() & (p["_geometry_source"].eq("building_proxy")
               | (p["_geometry_source"].eq("gis") & (p.area * 10.7639 < 1100))))
    hits = gpd.sjoin(p.loc[suspect, ["geometry"]], c[["geometry"]], predicate="intersects")
    if hits.empty:
        return parcel
    # Calculate actual coverage, avoiding a point-only match. 90% tolerates
    # small digitization differences between assessor and city layers.
    overlap = hits.geometry.intersection(gpd.GeoSeries(c.loc[hits.index_right, "geometry"].array,
                                                      index=hits.index, crs=UTM), align=False).area
    hits = hits[(overlap / hits.geometry.area).ge(0.9)]
    hits = hits.loc[~hits.index.duplicated(keep=False)]
    rows, used = [], set()
    for lot_idx, match in hits.groupby("index_right"):
        foot = c.at[lot_idx, "geometry"]
        ids = set(match.index)
        if ids & used:
            continue
        members = p.loc[list(ids)]
        site_keys = set(members.Address.map(_site_key)) - {"", "NAN"}
        land_lots = set(_tax_map_prefix(members.ParcelID).str[:6])
        nearby_ids = set(p.sindex.query(foot, predicate="intersects")) - ids
        if nearby_ids:
            nearby = p.loc[list(nearby_ids)]
            share = nearby.geometry.intersection(foot).area / nearby.area
            # Extra condo units or independent commercial accounts are included
            # only if spatially and address corroborated; no arbitrary neighbours.
            same = nearby.Address.map(_site_key).isin(site_keys) & _tax_map_prefix(nearby.ParcelID).str[:6].isin(land_lots)
            unit = nearby.condo_units.notna() | nearby.LUCode.eq("107")
            # Never shrink a large, independently mapped condo polygon to a partial city sublot.
            full_gis = nearby._geometry_source.isin(["gis", "gis_parent"]) & nearby.condo_units.gt(1) & (nearby.area * 10.7639 >= 1100)
            extra = nearby.index[same & (share.ge(0.85) | (unit & ~full_gis & share.ge(0.5)))]
            ids.update(extra)
            if ids & used:
                continue
            other = nearby.drop(index=extra).geometry
            overlap = other.intersection(foot).area
            if overlap.sum() > 0.05 * foot.area or (overlap > 0.2 * other.area).any():
                continue
        near = [j for j in c.sindex.query(foot, predicate="intersects") if j != lot_idx]
        if near and (c.iloc[near].geometry.intersection(foot).area > 0.05 * foot.area).any():
            continue
        members = p.loc[sorted(ids)]
        row = _sum_accounts(members, foot)
        row["_geometry_source"] = "city_cadastral"
        row["_city_lot_pin"] = str(c.at[lot_idx, "PIN"]) if "PIN" in c else ""
        rows.append(row)
        used.update(ids)
    log(f"City cadastral recovery: {len(used):,} existing features -> {len(rows):,} developments")
    if rows:
        p = gpd.GeoDataFrame(pd.concat([p.drop(index=list(used)), pd.DataFrame(rows)], ignore_index=True),
                             geometry="geometry", crs=UTM)
    return p.to_crs(parcel.crs)


# Wren at 640 (City Lights North Block): documented block-spanning development.
# https://viridianstudiosatl.com/project/city-lights-north-block/ (2-acre site)
# https://dca.georgia.gov/document/applications/2020-577northblockmspdf/download (site plan)
# Explicit account set audited against the Overture building outline. A separate
# adjacent parking parcel with only 4.9% building overlap is deliberately excluded.
WREN_ANCHOR = "14 004800110150"
WREN_ACCOUNTS = {WREN_ANCHOR, *["14 004800110" + suffix for suffix in
    ("234", "242", "259", "267", "143", "135", "275", "283", "291", "911", "309", "127")]}


def _recover_wren_site(parcel, buildings):
    if buildings is None or buildings.empty:
        return parcel
    p = parcel.to_crs(UTM).reset_index(drop=True)
    members = p[p.ParcelID.isin(WREN_ACCOUNTS)]
    if set(members.ParcelID) != WREN_ACCOUNTS or members.condo_units.notna().any():
        return parcel
    anchor = members[members.ParcelID.eq(WREN_ANCHOR)]
    b = buildings.to_crs(UTM)
    hits = b.iloc[b.sindex.query(anchor.geometry.iloc[0], predicate="intersects")]
    site = members.geometry.union_all()
    # Reject mismatched vintage/footprint or changed development boundary.
    if not (1.6 <= site.area / 4046.8564 <= 2.4) or not site.is_valid:
        return parcel
    for foot in hits.geometry:
        if (foot.area * 10.7639 >= 30000 and site.intersection(foot).area >= 0.99 * foot.area
            and (members.geometry.intersection(foot).area / members.area).ge(0.25).all()):
            row = _sum_accounts(pd.concat([anchor, members.drop(index=anchor.index)]), site)
            row["_geometry_source"] = "development_union"
            log(f"Wren at 640: {len(members)} tax parcels aggregated onto documented site")
            return gpd.GeoDataFrame(pd.concat([p.drop(index=members.index), pd.DataFrame([row])],
                                      ignore_index=True), geometry="geometry", crs=UTM).to_crs(parcel.crs)
    return parcel


# These air-rights/ground accounts were audited against Overture building geometry.
# Same-building overlap is required on every run; do not merge neighboring sites
# merely because they have high assessed value densities.
AIR_RIGHTS_SITES = {
    "17 010800040415": {"17 010800040415", "17 010800040449", "17 010800040407"},
    "14 011200030615": {"14 011200030615", "14 011200030060", "14 011200030052",
                       "14 011200030649", "14 011200030664", "14 011200030144", "14 011200030136"},
    "14 007800080380": {"14 007800080380", "14 007800080257"},
}


def _recover_audited_air_rights(parcel, buildings):
    if buildings is None or buildings.empty:
        return parcel
    p = parcel.to_crs(UTM).reset_index(drop=True)
    b = buildings.to_crs(UTM)
    rows, used = [], set()
    for anchor_id, account_ids in AIR_RIGHTS_SITES.items():
        members = p[p.ParcelID.isin(account_ids)]
        if set(members.ParcelID) != account_ids or members.condo_units.notna().any():
            continue
        anchor = members[members.ParcelID.eq(anchor_id)]
        site = union_all(members.geometry, grid_size=.01)
        if site.is_empty or not site.is_valid or site.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        hits = b.iloc[b.sindex.query(anchor.geometry.iloc[0], predicate="intersects")]
        for foot in hits.geometry:
            if (foot.area <= 0 or site.intersection(foot).area < .8*foot.area
                    or (members.geometry.intersection(foot).area / foot.area < .025).any()):
                continue
            other = p.iloc[p.sindex.query(site, predicate="intersects")].drop(index=members.index, errors="ignore")
            if other.geometry.intersection(site).area.sum() > .05*site.area:
                continue
            row = _sum_accounts(pd.concat([anchor, members.drop(index=anchor.index)]), site)
            row["_geometry_source"] = "development_union"
            rows.append(row)
            used.update(members.index)
            log(f"Audited air-rights site {anchor_id}: {len(members)} taxable accounts combined")
            break
    if not rows:
        return parcel
    out = gpd.GeoDataFrame(pd.concat([p.drop(index=list(used)), pd.DataFrame(rows)], ignore_index=True),
                           geometry="geometry", crs=UTM).to_crs(parcel.crs)
    bad = ~out.geometry.is_valid
    for idx, geom in out.loc[bad, "geometry"].items():
        repaired = make_valid(geom)
        if repaired.geom_type == "GeometryCollection":
            repaired = union_all([g for g in repaired.geoms if g.geom_type in ("Polygon", "MultiPolygon")])
        if repaired.is_empty or not repaired.is_valid or repaired.geom_type not in ("Polygon", "MultiPolygon"):
            raise ValueError("Invalid recovered development geometry")
        out.at[idx, "geometry"] = repaired
    return out


def _recover_reference_geometry(parcel, reference):
    """Optional prior official parcel polygons, matched on exact account and area.

    A prior footprint is only accepted for an independent account, where it
    contains the current tiny polygon, agrees with current reported acreage,
    and does not materially overlap another mapped taxable parcel.
    """
    if reference is None or reference.empty:
        return parcel
    p = parcel.to_crs(UTM).reset_index(drop=True)
    ref = reference.to_crs(UTM).copy()
    key = "ParcelID" if "ParcelID" in ref else "PARCELID"
    ref["_pid"] = ref[key].astype(str).str.strip()
    ref = ref.loc[~ref["_pid"].duplicated(keep=False)].set_index("_pid")
    sqft = p.area * 10.7639
    reported = p["LandAcres"] * SQFT_PER_ACRE
    shared = p.get("_shared_geometry", pd.Series(False, index=p.index))
    suspect = p["condo_units"].isna() & ~shared & reported.ge(5 * sqft) & reported.ge(500)
    replacements = 0
    for idx in p.index[suspect]:
        pid = str(p.at[idx, "ParcelID"]).strip()
        if pid not in ref.index:
            continue
        old = ref.at[pid, "geometry"]
        current = p.at[idx, "geometry"]
        if old is None or old.is_empty or not old.is_valid or old.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        if not 0.8 <= old.area * 10.7639 / reported.at[idx] <= 1.25:
            continue
        if current.intersection(old).area < 0.9 * current.area:
            continue
        other = [i for i in p.sindex.query(old, predicate="intersects") if i != idx]
        if other and p.iloc[other].geometry.intersection(old).area.sum() > 0.05 * old.area:
            continue
        p.at[idx, "geometry"] = old
        p.at[idx, "_geometry_source"] = "reference_parcel"
        replacements += 1
    log(f"Reference parcel recovery: {replacements:,} independent accounts")
    return p.to_crs(parcel.crs)


def _recover_building_footprints(parcel, buildings):
    """Fallback for unmatched condo stubs: actual building outline, NOT cadastral land.

    Only use an unambiguous enclosing building, and reject overlap with other
    mapped taxable parcels. A building proxy is explicitly labelled; its $/sqft
    is a footprint-based estimate, not a surveyed land rate.
    """
    if buildings is None or buildings.empty:
        return parcel
    p = parcel.to_crs(UTM).reset_index(drop=True)
    b = buildings.to_crs(UTM).reset_index(drop=True)
    b = b[b.geometry.notna() & ~b.geometry.is_empty & b.geometry.is_valid].copy()
    b = b[b.area * 10.7639 >= 1000]
    stub = p["condo_units"].notna() & p["_geometry_source"].eq("gis") & (p.area * 10.7639 < 1000)
    points = p.loc[stub, ["geometry"]].copy()
    points.geometry = points.representative_point()
    hits = gpd.sjoin(points, b[["geometry"]], predicate="within")
    hits = hits.loc[~hits.index.duplicated(keep=False)]
    rows, used = [], []
    for bid, match in hits.groupby("index_right"):
        foot = b.loc[bid, "geometry"]
        members = p.loc[match.index]
        other = [i for i in p.sindex.query(foot, predicate="intersects") if i not in match.index]
        if other and p.iloc[other].geometry.intersection(foot).area.sum() > 0.05 * foot.area:
            continue
        if not foot.is_valid or foot.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        row = _sum_accounts(members, foot)
        row["_geometry_source"] = "building_proxy"
        rows.append(row)
        used.extend(match.index)
    log(f"Building proxy recovery: {len(used):,} unit footprints -> {len(rows):,} developments")
    if rows:
        p = gpd.GeoDataFrame(pd.concat([p.drop(index=used), pd.DataFrame(rows)], ignore_index=True),
                             geometry="geometry", crs=UTM)
    return p.to_crs(parcel.crs)


def transform(raw: gpd.GeoDataFrame, reference=None, buildings=None, city_lots=None) -> gpd.GeoDataFrame:
    """Convert a Fulton layer pull to the finished-frame county contract."""
    from parcel_calculations import add_improvement_ratio_fields, classify_property_refined, gis_area_sqft
    from publish_guard import strip_pii

    parcel = raw.copy()
    for column in ("LandAppr", "ImprAppr", "TotAppr", "LandAcres", "LivUnits", "TaxYear"):
        parcel[column] = pd.to_numeric(parcel[column], errors="coerce")
    parcel = parcel[parcel.geometry.notna() & ~parcel.geometry.is_empty].copy()
    bad = ~parcel.geometry.is_valid
    parcel.loc[bad, "geometry"] = parcel.loc[bad, "geometry"].apply(make_valid)
    assert not parcel["ParcelID"].duplicated().any(), "duplicate ParcelID before condo merge"
    log(f"Fulton GIS rows: {len(parcel):,} ({int(bad.sum()):,} geometries repaired)")

    class_code = parcel["ClassCode"].fillna("").astype(str).str.upper()
    land_use = parcel["LUCode"].fillna("").astype(str).str.upper()
    commons = parcel[land_use.isin(COMMON_AREA_CODES)].copy()
    exempt = class_code.str.startswith("E") | land_use.isin(COMMON_AREA_CODES)
    parcel["exemption_flag"] = exempt.astype(int)
    log(f"Exempt/common-area rows dropped: {int(exempt.sum()):,}")
    exempt_land = parcel[class_code.str.startswith("E")].copy()
    parcel = parcel[~exempt].copy()
    # Preserve existing scope: utility accounts are excluded before aggregating
    # stacked records, rather than accidentally counting them as condos.
    utility = parcel["LUCode"].fillna("").astype(str).str.upper().str.startswith("7")
    utility &= ~parcel["LUCode"].isin({"700"})
    parcel = parcel[~utility].copy()
    parcel = _merge_condos(parcel)
    parcel = _merge_onto_parents(parcel, commons)
    parcel = _merge_onto_existing_condos(parcel)
    parcel = _recover_reference_geometry(parcel, reference)
    parcel = _recover_building_footprints(parcel, buildings)
    parcel = _recover_city_lots(parcel, city_lots)
    parcel = _recover_wren_site(parcel, buildings)
    parcel = _recover_split_interests(parcel, exempt_land)
    parcel = _recover_audited_air_rights(parcel, buildings)

    parcel["land_value"] = parcel["LandAppr"].fillna(0).clip(lower=0)
    parcel["improvement_value"] = parcel["ImprAppr"].fillna(0).clip(lower=0)
    parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]
    no_value = parcel["full_market_value"].le(0)
    log(f"Taxable rows with no appraised value dropped: {int(no_value.sum()):,}")
    parcel = parcel[~no_value].copy()

    parcel["property_land_use_category"] = [categorize(code, building) for code, building in
        zip(parcel["LUCode"], parcel["improvement_value"])]
    parcel = parcel[~parcel["property_land_use_category"].eq("Utility")].copy()
    parcel["geom_area_sqft"] = parcel.geometry.apply(gis_area_sqft)
    parcel.loc[parcel["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    source_area = parcel["LandAcres"] * SQFT_PER_ACRE
    ratio = source_area / parcel["geom_area_sqft"]
    # Large divergence on an independently assessed account indicates the
    # cadastral polygon may be a placeholder. Reported acreage is the only
    # non-invented denominator available if no verified replacement exists.
    # Condo unit acreage can be floor area; never sum/use it as ground area.
    use_rep = (parcel["condo_units"].isna() & parcel["_geometry_source"].eq("gis")
               & ~parcel["_shared_geometry"] & parcel["geom_area_sqft"].ge(500)
               & source_area.ge(500) & ratio.ge(5))
    parcel["land_area_sqft"] = np.where(use_rep, source_area, parcel["geom_area_sqft"])
    parcel["land_area_acres"] = parcel["land_area_sqft"] / SQFT_PER_ACRE
    parcel["area_source"] = np.where(use_rep, "reported", parcel["_geometry_source"])
    unresolved = (parcel["condo_units"].notna() & parcel["_geometry_source"].eq("gis")
                  & (parcel["geom_area_sqft"].lt(500) | ratio.ge(20)))
    # A rectangular improvement-only account without a ground acreage is not
    # a surveyed land parcel. Keep its assessment in canonical data but exclude
    # the unsupported density from visual tiles until the ground is recovered.
    split_unknown = (parcel["condo_units"].isna() & parcel["_geometry_source"].eq("gis")
                     & parcel["LandAppr"].eq(0) & parcel["ImprAppr"].gt(0)
                     & parcel["LandAcres"].fillna(0).le(0))
    candidates = parcel.loc[split_unknown].to_crs(UTM)
    rectangular = candidates.area / candidates.geometry.minimum_rotated_rectangle().area
    split_unknown.loc[candidates.index] = rectangular.ge(.98)
    parcel.loc[split_unknown, "area_source"] = "unresolved_split_interest"
    parcel["likely_remnant"] = ((parcel["land_area_sqft"].fillna(0) < 500) | unresolved | split_unknown).astype(int)
    log(f"Unresolved rectangular improvement-only accounts: {int(split_unknown.sum()):,}; "
        f"improvements ${parcel.loc[split_unknown, 'improvement_value'].sum():,.0f}")
    log(f"Independent accounts with reported acreage denominator: {int(use_rep.sum()):,}")
    log(f"Unresolved condominium footprints: {int(unresolved.sum()):,}; "
        f"land value ${parcel.loc[unresolved, 'land_value'].sum():,.0f}")
    parcel["bld_ar"] = 0
    parcel["property_land_use_refined"] = classify_property_refined(
        parcel, fetch_footprints=False, exclude_state_class_prefixes=(),
        exclude_categories=("Utility", "Agricultural / Rural", "Institutional",
                            "Condominium", "Commercial Condominium"))

    denominator = parcel["land_area_sqft"].replace(0, np.nan)
    parcel["full_market_value_per_sqft"] = parcel["full_market_value"] / denominator
    parcel["land_value_per_sqft"] = parcel["land_value"] / denominator
    parcel["improvement_value_per_sqft"] = parcel["improvement_value"] / denominator
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value",
                                          improvement_col="improvement_value")
    search = ("https://qpublic.schneidercorp.com/Application.aspx?App=FultonCountyGA&"
              "Layer=Parcels&PageType=Search&KeyValue=")
    parcel["link"] = parcel["ParcelID"].astype(str).map(lambda value: search + quote(value))
    parcel["parcel_id"] = parcel["ParcelID"].astype(str).str.strip()
    parcel["address"] = parcel["Address"].fillna("").astype(str).str.strip()
    parcel["exemption_flag"] = 0

    columns = ["geometry", "parcel_id", "exemption_flag", "property_land_use_category",
               "property_land_use_refined", "full_market_value", "full_market_value_per_sqft",
               "land_value", "land_value_per_sqft", "improvement_value",
               "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
               "likely_remnant", "address", "condo_units"]
    final = gpd.GeoDataFrame(parcel[columns].rename(
        columns={"land_value": "current_full_land_value"}), geometry="geometry", crs="EPSG:4326")
    final = strip_pii(final, log=log)
    assert not final["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    return final


def build(write: bool = False) -> gpd.GeoDataFrame:
    ref_path = os.getenv("FULTON_GEOMETRY_REFERENCE")
    reference = gpd.read_parquet(ref_path, columns=["PARCELID", "geometry"]) if ref_path else None
    buildings = gpd.read_parquet(BUILDING_CACHE) if BUILDING_CACHE.exists() else None
    lots = [gpd.read_parquet(path) for path in (CITY_LOT_CACHE, CITY_CONDO_CACHE) if path.exists()]
    city_lots = gpd.GeoDataFrame(pd.concat(lots, ignore_index=True), geometry="geometry", crs=4326) if lots else None
    final = transform(fetch(), reference=reference, buildings=buildings, city_lots=city_lots)
    log(f"Parcels: {len(final):,}; land ${final['current_full_land_value'].sum() / 1e9:,.2f}B, "
        f"improvements ${final['improvement_value'].sum() / 1e9:,.2f}B")
    log(f"Category: {final['property_land_use_category'].value_counts().to_dict()}")
    if write:
        out = DATA_DIR / "fulton-ga-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


if __name__ == "__main__":
    if "--fetch-city-condos" in sys.argv:
        fetch_city_lots(condos=True)
    elif "--fetch-city-lots" in sys.argv:
        fetch_city_lots()
        fetch_city_lots(condos=True)
    elif "--fetch-buildings" in sys.argv:
        sys.path.insert(0, str(ROOT))
        from data.scripts.classify_parking_surface import fetch_overture_buildings
        raw = fetch()
        buildings = fetch_overture_buildings(tuple(raw.total_bounds))
        buildings.loc[buildings["bcat"].eq("real"), ["geometry"]].to_parquet(BUILDING_CACHE, index=False)
        log(f"Saved {len(buildings):,} building footprints to {BUILDING_CACHE}")
    else:
        build(write=True)
