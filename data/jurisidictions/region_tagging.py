"""Tag county parcels with every standard region they fall in, from Census TIGER/Line 2025.

Standard region columns (all categorical strings, int-encoded at bake time by
parquet_to_pmtiles.encode_categoricals; H3_CATEGORICAL_FIELDS lists them):

    county                 "Collin County"
    jurisdiction           incorporated place ("Plano"), else "Unincorporated Collin County"
    congressional_district "TX-3"            (119th Congress)
    state_senate           "State Senate District 8"
    state_house            "State House District 66"
    school_district        "Plano Independent School District"   (unified districts)

Assignment is by each parcel's representative point (always inside the polygon, unlike the
centroid), so a parcel straddling a line goes wholly to one side and region totals near edges
are approximate. The UI says so under the region list.

Names are statewide-unique, so regions never collide across counties in one bake. Local layers
(council districts, neighborhoods) are NOT standard: add them per view, prefixed with the city
("Plano · District 1"), so "District 1" in Dallas and Plano stay distinct.

CLI (smoke test, no parcels needed):  python region_tagging.py 48085
"""
from __future__ import annotations

import sys
import urllib.request
import urllib.error
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely

HERE = Path(__file__).resolve().parent
TIGER_DIR = HERE / "data" / "tiger"
TIGER_BASE = "https://www2.census.gov/geo/tiger/TIGER2025"
NONE = "(None)"

# field -> (TIGER folder, file suffix, human group label)
LAYERS = {
    "county": ("COUNTY", "us_county", "County"),
    "jurisdiction": ("PLACE", "{st}_place", "City / Town"),
    "congressional_district": ("CD", "{st}_cd119", "Congressional District"),
    "state_senate": ("SLDU", "{st}_sldu", "State Senate District"),
    "state_house": ("SLDL", "{st}_sldl", "State House District"),
    "school_district": ("UNSD", "{st}_unsd", "School District"),
}
GROUP_LABELS = {f: v[2] for f, v in LAYERS.items()}


def group_label(field: str, county_fips) -> str:
    """Region group label for a bake. "Municipality" where municipalities come from county
    subdivisions (PA has boroughs and townships, not "city / town")."""
    states = {f[:2] for f in county_fips}
    if field == "jurisdiction" and states and states <= JURISDICTION_FROM_COUSUB:
        return "Municipality"
    return GROUP_LABELS[field]

USPS = {"48": "TX", "11": "DC", "24": "MD", "51": "VA", "42": "PA", "08": "CO", "29": "MO", "22": "LA"}

# States whose municipalities are county subdivisions (MCDs), not all Census places. In
# Pennsylvania townships are general-purpose governments but not places, so tagging from
# PLACE would file ~40 Allegheny townships as "Unincorporated". There is no unincorporated
# land there: every parcel is in a city, borough, township or home-rule municipality, and
# COUSUB has all of them. Add NJ, New England, NY, MI, WI ... here when counties there arrive.
JURISDICTION_FROM_COUSUB = {"42"}


def log(msg: str) -> None:
    print(msg, flush=True)


def _download(url: str, dest: Path) -> Path:
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"  downloading {url}")
    tmp = dest.with_suffix(".part")
    with urllib.request.urlopen(url) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.rename(dest)
    return dest


def tiger(field: str, state_fips: str) -> gpd.GeoDataFrame:
    """The TIGER layer behind a region field, for one state, in EPSG:4326 (cached as parquet)."""
    folder, suffix, _ = LAYERS[field]
    if field == "jurisdiction" and state_fips in JURISDICTION_FROM_COUSUB:
        folder, suffix = "COUSUB", "{st}_cousub"
    stem = f"tl_2025_{suffix.format(st=state_fips)}"
    cache = TIGER_DIR / f"{stem}{'_' + state_fips if field == 'county' else ''}.parquet"
    if cache.exists():
        return gpd.read_parquet(cache)
    try:
        z = _download(f"{TIGER_BASE}/{folder}/{stem}.zip", TIGER_DIR / f"{stem}.zip")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        # No such layer for this state (DC and Nebraska have no lower house): no regions.
        log(f"  no TIGER {folder} layer for state {state_fips}; treating it as empty")
        return gpd.GeoDataFrame({"GEOID": [], "name": []}, geometry=[], crs=4326)
    g = gpd.read_file(f"zip://{z}")
    if "STATEFP" in g.columns:
        g = g[g["STATEFP"] == state_fips]
    g = g.to_crs(4326)
    g["name"] = _names(field, g, state_fips)
    g = g[g["name"].notna()][["GEOID", "name", "geometry"]].reset_index(drop=True)
    g.to_parquet(cache)
    return g


def _names(field: str, g: gpd.GeoDataFrame, state_fips: str) -> pd.Series:
    if field == "county":
        return g["NAMELSAD"]
    if field == "jurisdiction" and "COUSUBFP" in g.columns:
        # Municipalities as county subdivisions (JURISDICTION_FROM_COUSUB). FUNCSTAT 'A' is an
        # active government; 'F' is a subdivision coextensive with an incorporated place
        # (Pittsburgh city, every borough). "Township" is kept in the name: a county can have a
        # borough and a township of the same name (Elizabeth, Baldwin, Springdale in Allegheny).
        ok = g["FUNCSTAT"].isin(["A", "F"])
        name = g["NAME"].where(g["LSAD"].ne("44"), g["NAME"] + " Township")
        return name.where(ok)
    if field == "jurisdiction":
        # Incorporated places only: FUNCSTAT 'A' = active government. CDPs ('S') are statistical
        # areas with no city government, so their parcels count as unincorporated.
        # DC's one place, Washington, is FUNCSTAT 'N' (the District itself is the government).
        ok = g["FUNCSTAT"].eq("A") | (state_fips == "11")
        return g["NAME"].where(ok)
    if field == "congressional_district":
        cd = g["CD119FP"].astype(str)
        st = USPS.get(state_fips, state_fips)
        # "ZZ" = water/undefined; "00"/"98" = at-large / non-voting delegate.
        return cd.map(lambda v: None if v == "ZZ" else f"{st}-AL" if v in ("00", "98") else f"{st}-{int(v)}")
    if field in ("state_senate", "state_house"):
        col = "SLDUST" if field == "state_senate" else "SLDLST"
        names = g["NAMELSAD"].where(g[col].astype(str).str.upper().ne("ZZZ"))
        # Outside Texas, prefix the state so a bake spanning states (the DC region) keeps MD and
        # VA "State Senate District 15" apart. Texas names predate multi-state bakes and are
        # view focus values (v-txhd67), so they stay unprefixed.
        return names if state_fips == "48" else USPS.get(state_fips, state_fips) + " " + names
    if field == "school_district":
        return g["NAME"].where(~g["NAME"].str.contains("not defined", case=False, na=False))
    raise KeyError(field)


def county_boundary(fips: str):
    """The county polygon (shapely, EPSG:4326)."""
    g = tiger("county", fips[:2])
    row = g[g["GEOID"] == fips]
    if row.empty:
        raise SystemExit(f"County FIPS {fips} not in TIGER 2025")
    return row.geometry.iloc[0]


def county_name(fips: str) -> str:
    g = tiger("county", fips[:2])
    return str(g.loc[g["GEOID"] == fips, "name"].iloc[0])


def tag_regions(parcels: gpd.GeoDataFrame, county_fips: str,
                fields: tuple[str, ...] = tuple(LAYERS)) -> gpd.GeoDataFrame:
    """Add one column per region field (in place; returns the frame). Parcels outside every
    region of a layer get "(None)"; for `jurisdiction`, "Unincorporated <County>"."""
    st = county_fips[:2]
    pts = gpd.GeoDataFrame(geometry=parcels.geometry.to_crs(4326).representative_point(),
                           crs=4326, index=parcels.index)
    cname = county_name(county_fips)
    for f in fields:
        if f == "county":
            parcels[f] = cname
            continue
        layer = tiger(f, st)
        layer = layer[layer.intersects(county_boundary(county_fips))]
        hit = gpd.sjoin(pts, layer[["name", "geometry"]], how="left", predicate="within")
        hit = hit[~hit.index.duplicated(keep="first")]["name"]
        fill = f"Unincorporated {cname}" if f == "jurisdiction" else NONE
        parcels[f] = hit.reindex(parcels.index).fillna(fill).astype(str)
        vc = parcels[f].value_counts()
        log(f"  {f}: {len(vc)} regions; top {vc.head(4).to_dict()}")
    return parcels


def tag_local(parcels: gpd.GeoDataFrame, layers) -> gpd.GeoDataFrame:
    """Tag parcels with a county's local region layers (County.local_layers): one column per
    field, by representative point; parcels outside the layer get "(None)"."""
    if not layers:
        return parcels
    root = HERE.parents[1]
    pts = gpd.GeoDataFrame(geometry=parcels.geometry.to_crs(4326).representative_point(),
                           crs=4326, index=parcels.index)
    for field, _label, path in layers:
        layer = gpd.read_file(root / path).to_crs(4326)[["name", "geometry"]]
        hit = gpd.sjoin(pts, layer, how="left", predicate="within")
        hit = hit[~hit.index.duplicated(keep="first")]["name"]
        parcels[field] = hit.reindex(parcels.index).fillna(NONE).astype(str)
        vc = parcels[field].value_counts()
        log(f"  {field} (local): {len(vc)} regions; top {vc.head(3).to_dict()}")
    return parcels


def local_polygons(path: str, county_fips: list[str]) -> gpd.GeoDataFrame:
    """A local layer's outlines clipped to the bake's counties (no partial flag: local layers
    belong to one county's city)."""
    root = HERE.parents[1]
    g = gpd.read_file(root / path).to_crs(4326)[["name", "geometry"]]
    extent = _counties(county_fips).union_all()
    g["geometry"] = g.geometry.intersection(extent)
    g = g[~g.is_empty].dissolve(by="name").reset_index()
    g["partial"] = False
    g["geometry"] = g.geometry.apply(_areal)
    return gpd.GeoDataFrame(g[~g.is_empty], geometry="geometry", crs=4326).reset_index(drop=True)


def _counties(county_fips: list[str]) -> gpd.GeoDataFrame:
    """The bake's county polygons, across however many states they span."""
    g = pd.concat([tiger("county", st) for st in sorted({f[:2] for f in county_fips})], ignore_index=True)
    g = gpd.GeoDataFrame(g, geometry="geometry", crs=4326)
    return g[g["GEOID"].isin(county_fips)]


def region_polygons(field: str, county_fips: list[str], simplify_m: float = 15.0) -> gpd.GeoDataFrame:
    """Boundary polygons for one region field across a set of counties, CLIPPED to their union
    (a region reaching past the loaded counties is drawn only where we have parcels) and tagged
    `partial` when clipping cut it. Includes the synthetic "Unincorporated <County>" regions."""
    counties = _counties(county_fips)
    extent = counties.union_all()
    if field == "county":
        out = counties[["name", "geometry"]].copy()
        out["partial"] = False
    else:
        # A bake can span states (the DC region): one TIGER layer per state, stacked.
        layer = pd.concat([tiger(field, st) for st in sorted({f[:2] for f in county_fips})], ignore_index=True)
        layer = gpd.GeoDataFrame(layer, geometry="geometry", crs=4326)
        layer = layer[layer.intersects(extent)].copy()
        full_area = layer.to_crs(6933).area
        layer["geometry"] = layer.intersection(extent)
        layer = layer[~layer.is_empty]
        layer["partial"] = (layer.to_crs(6933).area < full_area.loc[layer.index] * 0.995)
        out = layer.dissolve(by="name", aggfunc={"partial": "max"}).reset_index()[["name", "partial", "geometry"]]
        if field == "jurisdiction":
            places = out.union_all() if len(out) else None
            uninc = []
            for _, c in counties.iterrows():
                geom = c.geometry.difference(places) if places is not None else c.geometry
                if not geom.is_empty:
                    uninc.append({"name": f"Unincorporated {c['name']}", "partial": False, "geometry": geom})
            if uninc:
                out = pd.concat([out, gpd.GeoDataFrame(uninc, crs=4326)], ignore_index=True)
    out = gpd.GeoDataFrame(out, geometry="geometry", crs=4326)
    out["geometry"] = out.to_crs(3857).simplify(simplify_m).to_crs(4326).make_valid()
    out = out[~out.is_empty & out.geom_type.isin(["Polygon", "MultiPolygon", "GeometryCollection"])]
    # make_valid can emit collections with stray lines; keep only the areal parts.
    out["geometry"] = out.geometry.apply(_areal)
    # ~1 m coordinate grid: full-precision GeoJSON is ~3x larger for no visible difference.
    out["geometry"] = shapely.set_precision(out.geometry.values, 1e-5)
    return out[~out.is_empty].reset_index(drop=True)


def _areal(geom):
    from shapely.geometry import MultiPolygon
    if geom.geom_type in ("Polygon", "MultiPolygon"):
        return geom
    polys = [g for g in getattr(geom, "geoms", []) if g.geom_type in ("Polygon", "MultiPolygon")]
    flat = [p for g in polys for p in (g.geoms if g.geom_type == "MultiPolygon" else [g])]
    return MultiPolygon(flat) if flat else MultiPolygon()


if __name__ == "__main__":
    fips = sys.argv[1] if len(sys.argv) > 1 else "48085"
    log(f"{county_name(fips)} ({fips})")
    for f in LAYERS:
        g = region_polygons(f, [fips])
        log(f"  {f}: {len(g)} regions ({int(g['partial'].sum())} partial): {sorted(g['name'])[:6]} ...")
