#!/usr/bin/env python3
"""Build one county's canonical parcel parquet: python build_county.py 48085

  1. Boundary = the Census TIGER 2025 county polygon (region_tagging.county_boundary); outside
     the US, the country's local unit (regions_intl.py: python build_county.py no-0301).
  2. Each Source in county_registry fills its own assessment area: the whole county minus any
     area a city assessor `covers`, or exactly that city's place polygon. Rows are kept by
     representative point, so every parcel lands in exactly one source.
  3. Coverage check: logs each source's share of the county's parcels, and any parcel area
     outside all sources (gaps) or claimed twice (overlap).
  4. The shared Texas pipeline (tx_pipeline.process) runs once on the combined rows, with the
     county polygon as the clip, writing data/counties/<slug>/<slug>-parcels.parquet.
  5. region_tagging.tag_regions adds the standard region columns in place, plus any optional
     ones (school_district_secondary) the county's bake lists in region_fields.

Outputs feed bake_cluster.py, which concatenates a bake's counties into one PMTiles archive.
The `city` argument tx_pipeline takes is only a filename stem here (county slug).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import geopandas as gpd
import pandas as pd

from county_registry import COUNTIES, County, bake_for_county
from region_tagging import STANDARD_FIELDS, county_boundary, tag_local, tag_regions, tiger
from region_tagging import places as rt_places
from tx_common import log

HERE = Path(__file__).resolve().parent
COUNTY_DATA = HERE / "data" / "counties"


def county_dir(c: County) -> Path:
    return COUNTY_DATA / c.slug


def parquet_path(c: County) -> Path:
    return county_dir(c) / f"{c.slug}-parcels.parquet"


def source_areas(c: County, boundary) -> dict[str, object]:
    """Assessment area per source key: city assessors get their place polygon (within the
    county); the county-wide source gets what is left."""
    areas, carved = {}, []
    for s in c.sources:
        if s.covers:
            places = rt_places(c.fips[:2])  # US only: `covers` is a Census place GEOID (also in COUSUB states: MI, PA)
            hit = places[places["GEOID"] == s.covers]
            if hit.empty:
                raise SystemExit(f"{s.label}: place GEOID {s.covers} not found")
            areas[s.key] = hit.geometry.iloc[0].intersection(boundary)
            carved.append(areas[s.key])
    rest = [s for s in c.sources if not s.covers]
    if len(rest) != 1:
        raise SystemExit(f"{c.label}: need exactly one county-wide source, have {len(rest)}")
    areas[rest[0].key] = boundary.difference(gpd.GeoSeries(carved, crs=4326).union_all()) if carved else boundary
    return areas


def build(c: County) -> Path:
    data_dir = county_dir(c)
    data_dir.mkdir(parents=True, exist_ok=True)
    boundary = county_boundary(c.fips)
    areas = source_areas(c, boundary)
    if any(s.frame for s in c.sources):
        if not all(s.frame for s in c.sources):
            raise SystemExit(f"{c.label}: mixing finished-frame and Texas-row sources isn't supported")
        return _build_frames(c, data_dir, boundary, areas)
    from tx_pipeline import process  # heavy import; keep --help fast

    raws, offs, codeds, exempt, links = [], [], [], {}, {}
    from raw_sources import ensure_raw
    for s in c.sources:
        log(f"=== {s.label} ({s.year}) -> {c.label} ===")
        ensure_raw(c, s)  # manual downloads: pulled from the private container when missing
        raw, off, coded, ex = s.rows(areas[s.key], data_dir)
        raw = raw.reset_index(drop=True)
        coded = coded.reset_index(drop=True)
        if not raw["COUNTYNAME"].eq(s.key).all():
            raise SystemExit(f"{s.label}: rows must carry COUNTYNAME == {s.key!r}")
        # Keep only this source's own assessment area (by representative point).
        inside = raw.geometry.representative_point().within(areas[s.key])
        log(f"  {int(inside.sum()):,} of {len(raw):,} rows inside this source's assessment area")
        raws.append(raw[inside].reset_index(drop=True))
        codeds.append(coded[inside].reset_index(drop=True))
        offs.append(off)
        exempt[s.key], links[s.key] = ex, s.link

    raw = gpd.GeoDataFrame(pd.concat(raws, ignore_index=True), geometry="geometry", crs=4326)
    off_roll = gpd.GeoDataFrame(pd.concat(offs, ignore_index=True), geometry="geometry", crs=4326)
    coded = pd.concat(codeds, ignore_index=True)
    _coverage_report(c, raw, boundary)

    def exempt_fn(p):
        out = pd.Series(False, index=p.index)
        for key, fn in exempt.items():
            sub = p["COUNTYNAME"].eq(key)
            if sub.any():
                out[sub] = fn(p[sub]).reindex(p.index[sub]).fillna(False).astype(bool)
        return out

    process(raw, off_roll, boundary, city=c.slug.rsplit("-", 1)[0], state=c.state,
                      data_dir=data_dir, public_names=list(c.public_names), exempt_fn=exempt_fn,
                      link_fn=lambda key, acct: links[key](acct), coded=coded,
                      strip_max_sqft=c.strip_max_sqft)

    out = parquet_path(c)  # tx_pipeline wrote <city>-<state>-parcels.parquet == this path
    return _tag_and_write(c, gpd.read_parquet(out), data_dir)


def _build_frames(c: County, data_dir: Path, boundary, areas) -> Path:
    """Sources that hand back finished canonical parcels: keep each source's own assessment
    area (by representative point, which also clips to the county), then tag."""
    from datetime import datetime
    from raw_sources import ensure_raw
    parts = []
    for s in c.sources:
        log(f"=== {s.label} ({s.year}) -> {c.label} ===")
        ensure_raw(c, s)  # manual downloads: pulled from the private container when missing
        g = s.frame(data_dir).to_crs(4326).reset_index(drop=True)
        inside = g.geometry.representative_point().within(areas[s.key])
        log(f"  {int(inside.sum()):,} of {len(g):,} parcels inside this source's assessment area")
        parts.append(g[inside])
    parcels = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs=4326)
    parcels = parcels.drop(columns=["jurisdiction"], errors="ignore")  # re-tagged from TIGER below
    parcels.to_parquet(data_dir / f"{c.slug}-parcels_{datetime.now():%Y_%m_%d}.parquet", index=False)
    return _tag_and_write(c, parcels, data_dir)


def _tag_and_write(c: County, parcels: gpd.GeoDataFrame, data_dir: Path) -> Path:
    out = parquet_path(c)
    log(f"=== Region tagging ({len(parcels):,} parcels) ===")
    bake = bake_for_county(c.fips)
    extra = tuple(f for f in (bake.region_fields if bake else ()) if f not in STANDARD_FIELDS)
    # Non-US units have only `county` (regions_intl.py); the other standard fields are TIGER's.
    fields = STANDARD_FIELDS + extra if c.country == "us" else ("county",)
    tag_regions(parcels, c.fips, fields=fields)
    tag_local(parcels, c.local_layers)
    parcels["county_fips"] = c.fips
    parcels.to_parquet(out, index=False)
    (data_dir / f"{c.slug}-sources.json").write_text(json.dumps(
        [{"label": s.label, "year": s.year, "covers": s.covers} for s in c.sources], indent=2))
    log(f"Wrote {out}")
    return out


def _coverage_report(c: County, raw: gpd.GeoDataFrame, boundary) -> None:
    by = raw["COUNTYNAME"].value_counts()
    log(f"Coverage: {by.to_dict()} ({len(raw):,} rows)")
    pts = raw.geometry.representative_point()
    outside = int((~pts.within(boundary)).sum())
    if outside:
        log(f"  WARNING {outside:,} rows fall outside the county polygon (dropped by the clip)")
    county_ac = gpd.GeoSeries([boundary], crs=4326).to_crs(6933).area.iloc[0] / 4046.86
    covered = raw.to_crs(6933).area.sum() / 4046.86  # sum, not union: fast; stacked rows overcount
    log(f"  parcel footprint ~{covered:,.0f} of {county_ac:,.0f} county acres ({covered / county_ac:.0%}); "
        f"a low share means a gap in the sources (roads + water are normally 10-25%)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fips", nargs="+", help="county FIPS code(s), e.g. 48085 48121; non-US ids like no-0301")
    args = ap.parse_args()
    for f in args.fips:
        if f not in COUNTIES:
            raise SystemExit(f"{f} is not in county_registry.COUNTIES ({sorted(COUNTIES)})")
        build(COUNTIES[f])


if __name__ == "__main__":
    main()
