"""
Oslo (Norway) parcel ETL: first Norwegian CivicMapper city.

Norway publishes NO land valuation. What Oslo publishes is its property-tax list
(eiendomsskattelisten): one row per taxed unit with the tax base (skattegrunnlag), which is a
value for the WHOLE property, land and buildings together. So this is a combined-value city
(`combinedValueOnly` in viz/src/cities/oslo.json): `current_full_land_value` holds TOTAL
property value and the app never calls it land value.

SOURCES (both public, no login)
  VALUES    Oslo kommune, "Eiendomsskattelisten for utskrevet eiendomsskatt 2026" (XLSX) and
            "Eiendommer som er fritatt for eiendomsskatt 2026" (XLSX), published 26 Feb 2026 at
            oslo.kommune.no/skatt-og-naring/skatt-og-avgift/eiendomsskatt/eiendomsskattelisten/
            State as of 25 Feb 2026; not updated for later corrections or appeals.
            Columns: GnrBnr ("gnr.bnr.fnr.snr"), address, method, exemption types, tax base,
            exemption, basic deduction, taxable amount, rate, tax. No owner names.
  GEOMETRY  Kartverket, "Matrikkelen - Eiendomskart Teig", Oslo (0301), FGDB via Geonorge.
            CC BY 4.0. Layer `teig` (parcel polygons, EPSG:25832) + table `matrikkelenhet`
            (cadastral unit -> teig).
  DISTRICTS Oslo's 15 bydeler + Sentrum + Marka from Overture Maps divisions (OpenStreetMap, ODbL).

VALUE BASIS (read this before comparing homes with offices)
  Dwellings are taxed on 70% of market value: eiendomsskatteloven § 8 A-2 makes a 30% reduction
  mandatory for dwellings and holiday homes, whether the value is Skatteetaten's computed market
  value from the 2024 tax return ("Formuesgrunnlag") or a municipal valuation ("Bolig/fritid").
  Everything else (commercial property, undeveloped plots, power/telecom) is taxed on the full
  municipal valuation. Publishing the raw tax base would show homes 30% too low against the
  offices next door, so:
      current_full_land_value = dwelling rows / 0.70 + all other rows   (market basis)
      tax_base                = the list's own skattegrunnlag, summed    (as published)
  Municipal valuations date from the current valuation period (extended to the end of 2027).

HOW ROWS BECOME PARCELS (skill §2 / §2a / §6)
  * The list is per UNIT (154k of 197k rows are sections, snr > 0). Units are distinct value
    records, so they are SUMMED onto their property gnr/bnr/fnr. A mixed-use property has one
    dwelling row and one commercial row under the same key: also summed.
  * A property (matrikkelenhet) can own several teiger: all of them are unioned, the value is
    taken once. A section with its own outdoor teig is unioned into its parent property.
  * 34 teiger are shared by 2-3 properties (undivided land). Those properties cannot be told
    apart on the ground, so they merge into one feature (values summed, all numbers listed).
  * Leaseholds (feste, fnr > 0) almost never have their own teig (cabins on the fjord islands,
    allotment gardens): their value goes onto the parent gnr/bnr they stand on.
  * Volume properties (anleggseiendom: underground garages, buildings over tracks) have no teig,
    only a projection polygon. Their value is allocated to the ground parcels beneath it by
    overlap area rather than drawn as a second polygon stacked on the same spot.
  * Rows that match nothing are written to oslo-oslo-no-tax-unmapped.csv on every run. The
    biggest is the citywide power/telecom network (gnr 299), which has no location.
  * Land with no row in either list (roads, parks, Marka forest, most public property) ships
    with no value, as "Not assessed (public or unvalued)". Nothing is dropped: per the non-US
    product decision everything is visible and filterable, and exemption_flag is 0.

Run (downloads + caches the three source files under data/oslo/cache/):
  PYTHONUTF8=1 python data/jurisidictions/run_oslo.py
  PYTHONUTF8=1 python data/jurisidictions/run_oslo.py --tax-xlsx <file> --exempt-xlsx <file> --gdb <dir>
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.request
import zipfile

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..")))

TAX_YEAR = 2026
OSLO_FILES = "https://www.oslo.kommune.no/get-file/"
TAX_LIST_URL = OSLO_FILES + "2772/51570dd894ced6b7997041c22724c6b4cc311957cc8495b737dbf2408ef0a895"
EXEMPT_LIST_URL = OSLO_FILES + "2770/e36cde0164326a1bec25c86b2e90d4fe158c86f6b2e5dbd9947f3f6d9130fc6d"
TEIG_URL = ("https://nedlasting.geonorge.no/geonorge/Basisdata/MatrikkelenEiendomskartTeig/FGDB/"
            "Basisdata_0301_Oslo_25832_MatrikkelenEiendomskartTeig_FGDB.zip")

UTM = "EPSG:25832"                 # the delivery CRS of the Oslo file (ETRS89 / UTM 32N)
SQM_TO_SQFT = 10.76391041671
SQM_TO_ACRES = 1.0 / 4046.8564224

# eiendomsskatteloven § 8 A-2: dwellings and holiday homes are taxed on 70% of their value.
DWELLING_METHODS = {"Formuesgrunnlag", "Bolig/fritid"}
DWELLING_TAX_SHARE = 0.70
METHOD_GROUP = {
    "Formuesgrunnlag": "res", "Bolig/fritid": "res", "Næring": "com",
    "Boligtomt": "lot_res", "Næringstomt": "lot_com",
    "Kraft og tele": "util", "Vannkraft": "util",
}
GROUPS = ["res", "com", "lot_res", "lot_com", "util"]

BYDELER = {
    "Alna", "Bjerke", "Frogner", "Gamle Oslo", "Grorud", "Grünerløkka", "Nordre Aker",
    "Nordstrand", "Sagene", "St. Hanshaugen", "Stovner", "Søndre Nordstrand", "Ullern",
    "Vestre Aker", "Østensjø", "Sentrum", "Marka",
}
OSLO_BBOX = (10.48, 59.80, 10.96, 60.14)

# A valued parcel smaller than this is a sliver whose value-per-m² means nothing (skill §3).
REMNANT_SQM = 20.0


def key3(gnr, bnr, fnr) -> pd.Series:
    """Property key 'gnr/bnr/fnr' (a string: tuple keys turn into a MultiIndex in pandas)."""
    return gnr.astype(str) + "/" + bnr.astype(str) + "/" + fnr.astype(str)


def knum(k: str) -> tuple:
    return tuple(int(x) for x in k.split("/"))


# ── downloads ────────────────────────────────────────────────────────────────────────────
def fetch(url: str, path: str) -> str:
    if not os.path.exists(path):
        print(f"⬇️  {url}\n    -> {path}")
        req = urllib.request.Request(url, headers={"User-Agent": "civicmapper-etl"})
        with urllib.request.urlopen(req, timeout=600) as r, open(path + ".part", "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        os.replace(path + ".part", path)
    return path


def resolve_gdb(arg: str | None, cache: str) -> str:
    if arg:
        return arg
    for f in os.listdir(cache):
        if f.lower().endswith(".gdb"):
            return os.path.join(cache, f)
    z = fetch(TEIG_URL, os.path.join(cache, "oslo-teig-fgdb.zip"))
    with zipfile.ZipFile(z) as zf:
        zf.extractall(cache)
    return next(os.path.join(cache, f) for f in os.listdir(cache) if f.lower().endswith(".gdb"))


# ── tax lists ────────────────────────────────────────────────────────────────────────────
def read_list(path: str) -> pd.DataFrame:
    """One of Oslo's two lists -> tidy rows. The header is on the 4th row; the sheet ends with
    blank rows and a page-number footer, which have no GnrBnr."""
    df = pd.read_excel(path, header=3).dropna(axis=1, how="all")
    df.columns = [str(c).replace("-\n", "").replace("-", "") for c in df.columns]
    df = df[df["GnrBnr"].astype("string").str.fullmatch(r"\d+\.\d+\.\d+\.\d+").fillna(False)].copy()
    parts = df["GnrBnr"].str.split(".", expand=True).astype(int)
    df["gnr"], df["bnr"], df["fnr"], df["snr"] = (parts[i] for i in range(4))
    for c in ("Skattegrunnlag", "Fritak", "Bunnfradrag", "Beregningsgrunnlag", "Promille", "Eiendomsskatt"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    df["Fritakstyper"] = df["Fritakstyper"].astype("string").str.strip()
    return df.reset_index(drop=True)


def clean_address(a: pd.Series) -> pd.Series:
    """'Lilleakerveien 36-U0101' -> 'Lilleakerveien 36'. Placeholders ('GnrBnr: 299.3.0.0',
    'Matrikkeladresse: ...', 'Ukjent') are not addresses."""
    a = a.astype("string").str.strip()
    a = a.str.replace(r"-[A-Z]\d{4}$", "", regex=True)
    bad = a.str.contains(r"^(?:GnrBnr|Matrikkeladresse|Gnr:|Ukjent)", regex=True, na=True)
    return a.mask(bad)


def load_tax(tax_path: str, exempt_path: str) -> pd.DataFrame:
    tax = read_list(tax_path)
    ex = read_list(exempt_path)
    tax["exempt_listed"] = False
    # A handful of exemption-list records are partial exemptions that are ALSO on the tax list
    # (same unit, same method). Those are one record: keep the tax-list copy.
    on_tax = set(zip(tax["GnrBnr"], tax["Beregningsmetode"]))
    dup = pd.Series([k in on_tax for k in zip(ex["GnrBnr"], ex["Beregningsmetode"])], index=ex.index)
    ex = ex[~dup].copy()
    ex["exempt_listed"] = True
    ex["Eiendomsskatt"] = 0.0
    print(f"tax list: {len(tax):,} rows, tax base {tax['Skattegrunnlag'].sum()/1e9:,.1f} bn kr, "
          f"tax {tax['Eiendomsskatt'].sum()/1e9:,.2f} bn kr")
    print(f"exemption list: {len(ex) + int(dup.sum()):,} rows, {int(dup.sum())} already on the tax list; "
          f"adding {len(ex):,} rows, tax base {ex['Skattegrunnlag'].sum()/1e9:,.1f} bn kr")
    rows = pd.concat([tax, ex], ignore_index=True)

    unknown = set(rows["Beregningsmetode"].dropna()) - set(METHOD_GROUP)
    assert not unknown, f"new Beregningsmetode values, classify them: {unknown}"
    rows["group"] = rows["Beregningsmetode"].map(METHOD_GROUP)
    dwelling = rows["Beregningsmetode"].isin(DWELLING_METHODS)
    # The dwelling rate marks exactly the rows the 30% reduction applies to.
    low = rows["Promille"] == rows.loc[dwelling, "Promille"].min()
    assert (low == dwelling).all(), "dwelling methods and the dwelling rate disagree"
    rows["market"] = np.where(dwelling, rows["Skattegrunnlag"] / DWELLING_TAX_SHARE, rows["Skattegrunnlag"])
    rows["address"] = clean_address(rows["Adresse"])
    rows["k3"] = key3(rows["gnr"], rows["bnr"], rows["fnr"])
    return rows


def aggregate_properties(rows: pd.DataFrame) -> pd.DataFrame:
    """Unit rows -> one record per property gnr/bnr/fnr. Units are distinct value records, so
    values are summed (skill §2a: sum vs first is decided by what is duplicated)."""
    g = rows.groupby("k3", sort=False)
    prop = g.agg(tax_base=("Skattegrunnlag", "sum"), market=("market", "sum"),
                 property_tax=("Eiendomsskatt", "sum"), exempt_amount=("Fritak", "sum"),
                 tax_rows=("GnrBnr", "size"))
    for grp in GROUPS:
        prop[f"m_{grp}"] = rows["market"].where(rows["group"] == grp, 0.0).groupby(rows["k3"]).sum()
    prop["m_exempt_listed"] = rows["market"].where(rows["exempt_listed"], 0.0).groupby(rows["k3"]).sum()
    prop["m_skatteetaten"] = (rows["market"].where(rows["Beregningsmetode"] == "Formuesgrunnlag", 0.0)
                              .groupby(rows["k3"]).sum())
    # Address of the most valuable unit that has one.
    with_addr = rows[rows["address"].notna()].sort_values("market", ascending=False)
    prop["address"] = with_addr.groupby("k3")["address"].first()
    codes = (rows[rows["Fritakstyper"].notna() & (rows["Fritakstyper"] != "")]
             .assign(code=lambda d: d["Fritakstyper"].str.split(r",\s*")).explode("code"))
    prop["tax_exemption"] = codes.groupby("k3")["code"].agg(lambda s: ", ".join(sorted(set(s))))
    return prop


# ── geometry ─────────────────────────────────────────────────────────────────────────────
def load_geometry(gdb: str):
    """Teig polygons + the cadastral units on each. Returns (teig gdf, unit table, volume gdf)."""
    teig = gpd.read_file(gdb, layer="teig", columns=["teigid", "matrikkelnummertekst"])
    me = gpd.read_file(gdb, layer="matrikkelenhet", ignore_geometry=True)
    for c in ("gardsnummer", "bruksnummer", "festenummer"):
        me[c] = pd.to_numeric(me[c], errors="coerce").fillna(0).astype(int)
    me["k3"] = key3(me["gardsnummer"], me["bruksnummer"], me["festenummer"])
    assert set(me["teig_fk"]) == set(teig["teigid"]), "teig <-> matrikkelenhet keys disagree"

    vol = gpd.read_file(gdb, layer="anleggsprojeksjonsflate")
    for c in ("gardsnummer", "bruksnummer", "festenummer"):
        vol[c] = pd.to_numeric(vol[f"matrikkelenhet_{c}"], errors="coerce").fillna(0).astype(int)
    vol["k3"] = key3(vol["gardsnummer"], vol["bruksnummer"], vol["festenummer"])
    vol = vol[["k3", "geometry"]]

    teig["geometry"] = shapely.make_valid(teig.geometry.values)
    teig = teig[~teig.geometry.is_empty & (teig.geometry.area > 0)].copy()
    return teig, me[["k3", "teig_fk", "matrikkelenhetstype"]], vol


def group_properties(me: pd.DataFrame) -> dict:
    """Properties that share a teig cannot be separated on the ground: union-find them into one
    component. Returns {k3: component id}; a component's id is its lowest-numbered k3."""
    parent: dict = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for k in me["k3"].unique():
        find(k)
    shared = me[me["teig_fk"].duplicated(keep=False)]
    for _, ks in shared.groupby("teig_fk")["k3"]:
        ks = sorted(set(ks), key=knum)
        for other in ks[1:]:
            a, b = find(ks[0]), find(other)
            if a != b:
                lo, hi = sorted((a, b), key=knum)
                parent[hi] = lo
    return {k: find(k) for k in list(parent)}


def fmt_k3(k: str) -> str:
    """'207/446/0' -> '207/446'; a leasehold keeps its number: '204/1/12'."""
    return k[:-2] if k.endswith("/0") else k


def dissolve(teig: gpd.GeoDataFrame, me: pd.DataFrame, comp_of: dict) -> gpd.GeoDataFrame:
    """Every teig of every property in a component -> one footprint (skill §2a: union, never
    keep one piece)."""
    link = me.assign(comp=me["k3"].map(comp_of))[["teig_fk", "comp"]].drop_duplicates()
    assert not link["teig_fk"].duplicated().any(), "a teig landed in two components"
    t = teig.merge(link, left_on="teigid", right_on="teig_fk", how="inner")
    multi = t["comp"].duplicated(keep=False)
    print(f"teiger: {len(t):,}; properties with >1 teig: {t.loc[multi, 'comp'].nunique():,} "
          f"({int(multi.sum()):,} teiger unioned)")
    single = t.loc[~multi, ["comp", "geometry"]]
    merged = (t.loc[multi].groupby("comp")["geometry"]
              .agg(lambda s: shapely.union_all(s.values)).reset_index())
    out = gpd.GeoDataFrame(pd.concat([single, merged], ignore_index=True), geometry="geometry", crs=teig.crs)
    members = (pd.DataFrame({"k3": list(comp_of), "comp": list(comp_of.values())})
               .groupby("comp")["k3"].agg(lambda s: sorted(s, key=knum)))
    out["members"] = out["comp"].map(members)
    assert not out["comp"].duplicated().any()
    return out


# ── tax -> parcels ───────────────────────────────────────────────────────────────────────
def allocate(prop: pd.DataFrame, parcels: gpd.GeoDataFrame, comp_of: dict, vol: gpd.GeoDataFrame):
    """Decide which parcel(s) carry each property's value. Returns (alloc, unmapped keys):
    alloc has one row per (property, parcel) with a weight; weights sum to 1 per property."""
    keys = pd.Series(prop.index, index=prop.index)
    direct = keys.map(comp_of)
    how = pd.Series("own teig", index=prop.index)

    # Leaseholds without their own teig stand on the parent gnr/bnr.
    parent = keys[direct.isna()].map(
        lambda k: None if k.endswith("/0") else comp_of.get(k.rsplit("/", 1)[0] + "/0"))
    direct = direct.fillna(parent)
    how[parent.dropna().index] = "leasehold on parent parcel"
    alloc = pd.DataFrame({"k3": direct.dropna().index, "comp": direct.dropna().values, "w": 1.0})

    # Volume properties: split over the ground parcels under the projection polygon, by area.
    missing = set(keys[direct.isna()])
    v = vol[vol["k3"].isin(missing)]
    if len(v):
        v = v.dissolve(by="k3", as_index=False)
        ov = gpd.overlay(v, parcels[["comp", "geometry"]], how="intersection", keep_geom_type=True)
        ov["a"] = ov.geometry.area
        ov = ov[ov["a"] > 1.0]
        ov["w"] = ov["a"] / ov.groupby("k3")["a"].transform("sum")
        alloc = pd.concat([alloc, ov[["k3", "comp", "w"]]], ignore_index=True)
        how[list(set(ov["k3"]))] = "volume property, split over the ground beneath"
    alloc["how"] = alloc["k3"].map(how)
    unmapped = sorted(missing - set(alloc["k3"]))
    return alloc, unmapped


def districts(parcels: gpd.GeoDataFrame, overlay_path: str | None) -> pd.Series:
    """Bydel (or Sentrum / Marka) of each parcel, from Overture's OSM-derived division areas."""
    import pyarrow.compute as pc
    from data.scripts import overture_source as ovt

    rel = ovt.resolve_release(None)
    d = ovt.read("divisions", "division_area", OSLO_BBOX, release=rel,
                 columns=["names", "subtype", "country", "region", "is_land", "geometry"],
                 where=(pc.field("country") == "NO") & (pc.field("region") == "NO-03"))
    d["name"] = [(n or {}).get("primary") for n in d.pop("names")]
    d = d[d["name"].isin(BYDELER) & d["subtype"].isin(["macrohood", "neighborhood"]) & d["is_land"]]
    d = d.dissolve(by="name", as_index=False)[["name", "geometry"]]
    missing = BYDELER - set(d["name"])
    assert not missing, f"Overture {rel} lacks districts: {missing}"
    print(f"districts: {len(d)} from Overture {rel}")
    if overlay_path:
        o = d.copy()
        o["geometry"] = shapely.set_precision(o.to_crs(UTM).simplify(3).to_crs(4326).geometry.values, 1e-6)
        o.to_file(overlay_path, driver="GeoJSON")
        print(f"   overlay -> {overlay_path}")

    du = d.to_crs(UTM)
    pts = gpd.GeoDataFrame({"comp": parcels["comp"].values},
                           geometry=parcels.representative_point().values, crs=UTM)
    hit = gpd.sjoin(pts, du, predicate="within", how="left")
    hit = hit[~hit.index.duplicated()]
    out = hit["name"]
    miss = out.isna()
    if miss.any():   # fjord islands and shoreline parcels just outside the land polygons
        near = gpd.sjoin_nearest(pts[miss], du, how="left")
        out[miss] = near[~near.index.duplicated()]["name"]
    return pd.Series(out.values, index=parcels.index)


def classify(p: pd.DataFrame) -> pd.Series:
    tot = p["current_full_land_value"]
    share = lambda c: (p[c] / tot).where(tot > 0, 0.0)  # noqa: E731
    lots = share("m_lot_res") + share("m_lot_com")
    cat = np.select(
        [~(tot > 0),
         share("m_exempt_listed") >= 0.99,
         (lots >= 0.99) & (p["m_lot_res"] >= p["m_lot_com"]),
         lots >= 0.99,
         share("m_util") >= 0.5,
         share("m_res") >= 0.8,
         share("m_com") + share("m_lot_com") >= 0.8],
        ["Not assessed (public or unvalued)", "Tax-exempt (valued)", "Undeveloped plot (residential)",
         "Undeveloped plot (commercial)", "Power / telecom", "Residential", "Commercial"],
        default="Mixed use")
    return pd.Series(cat, index=p.index)


def build(tax_xlsx: str | None = None, exempt_xlsx: str | None = None, gdb: str | None = None,
          overlay: bool = True, write: bool = True) -> gpd.GeoDataFrame:
    """Build Oslo's canonical parcel frame (EPSG:4326).

    write=True also saves the legacy parquet; the review CSVs (unmapped rows, singularities) are
    written either way. The county build (county_registry "no-0301") calls build(write=False).
    """
    data_dir = os.path.join(HERE, "data", "oslo")
    cache = os.path.join(data_dir, "cache")
    os.makedirs(cache, exist_ok=True)
    slug = "oslo-oslo-no"

    tax_path = tax_xlsx or fetch(TAX_LIST_URL, os.path.join(cache, f"eiendomsskattelisten-{TAX_YEAR}.xlsx"))
    ex_path = exempt_xlsx or fetch(EXEMPT_LIST_URL, os.path.join(cache, f"fritakslisten-{TAX_YEAR}.xlsx"))
    gdb = resolve_gdb(gdb, cache)

    # ── 1. values: unit rows -> properties ───────────────────────────────────────────────
    rows = load_tax(tax_path, ex_path)
    prop = aggregate_properties(rows)
    print(f"properties (gnr/bnr/fnr) on the lists: {len(prop):,}; "
          f"market-basis value {prop['market'].sum()/1e9:,.1f} bn kr")

    # ── 2. geometry: teiger -> one footprint per property (or per group sharing a teig) ──
    teig, me, vol = load_geometry(gdb)
    d = me[me["teig_fk"].duplicated(keep=False)]
    print(f"teiger shared by several properties: {d['teig_fk'].nunique():,}")   # skill §2a preflight
    comp_of = group_properties(me)
    parcels = dissolve(teig, me, comp_of)
    print(f"parcels: {len(parcels):,} ({(parcels['members'].str.len() > 1).sum():,} merge several properties), "
          f"{parcels.area.sum()/1e6:,.1f} km²")

    # ── 3. join ──────────────────────────────────────────────────────────────────────────
    alloc, unmapped = allocate(prop, parcels, comp_of, vol)
    assert np.allclose(alloc.groupby("k3")["w"].sum(), 1.0), "allocation weights must sum to 1"
    num = [c for c in prop.columns if c not in ("address", "tax_exemption")]
    a = alloc.merge(prop[num], left_on="k3", right_index=True)
    a[num] = a[num].mul(a["w"], axis=0)
    by_parcel = a.groupby("comp")[num].sum()
    print(a.groupby("how").agg(properties=("k3", "nunique"), bn_kr=("market", lambda s: s.sum() / 1e9))
          .round(2).to_string())
    um = rows[rows["k3"].isin(unmapped)]
    um_path = os.path.join(data_dir, f"{slug}-tax-unmapped.csv")
    um[["GnrBnr", "Adresse", "Beregningsmetode", "Skattegrunnlag", "market", "exempt_listed"]].to_csv(um_path, index=False)
    print(f"UNMAPPED: {len(unmapped):,} properties, {len(um):,} rows, {um['market'].sum()/1e9:,.2f} bn kr "
          f"({um['market'].sum()/rows['market'].sum():.2%} of all value) -> {um_path}")
    print(um.groupby("Beregningsmetode")["market"].agg(["size", lambda s: round(s.sum() / 1e9, 2)]).to_string())
    # Post-flight (skill §2a): every krone on the lists is either on a parcel or in the CSV.
    assert abs(by_parcel["market"].sum() + um["market"].sum() - rows["market"].sum()) < 1.0

    # Text fields come from the property that stands on its own teig (largest first).
    own = alloc[alloc["w"] == 1.0].merge(prop[["market", "address", "tax_exemption"]], left_on="k3", right_index=True)
    own = own.sort_values("market", ascending=False)
    p = parcels.set_index("comp").join(by_parcel)
    p["address"] = own[own["address"].notna()].groupby("comp")["address"].first()
    p["tax_exemption"] = (own[own["tax_exemption"].notna()].groupby("comp")["tax_exemption"]
                          .agg(lambda s: ", ".join(sorted(set(", ".join(s).split(", "))))))
    p = p.reset_index()

    # ── 4. canonical fields ──────────────────────────────────────────────────────────────
    area = p.geometry.area
    assessed = p["tax_rows"].fillna(0) > 0
    value = p["market"].where(assessed)
    p["current_full_land_value"] = value            # -> REALLANDVA; TOTAL value (combinedValueOnly)
    p["tax_base"] = p["tax_base"].where(assessed)
    p["property_tax"] = p["property_tax"].where(assessed)
    p["tax_rows"] = p["tax_rows"].fillna(0).round().astype(int)
    for c in [f"m_{g}" for g in GROUPS] + ["m_exempt_listed", "m_skatteetaten"]:
        p[c] = p[c].fillna(0.0)
    p["land_area_sqm"] = area
    p["land_area_sqft"] = area * SQM_TO_SQFT
    p["land_area_acres"] = area * SQM_TO_ACRES
    p["land_value_per_sqm"] = (value / area).where(area > 0)
    p["land_value_per_sqft"] = p["land_value_per_sqm"] / SQM_TO_SQFT
    p["likely_remnant"] = ((area < REMNANT_SQM) & (value > 0)).astype(int)
    p["exemption_flag"] = 0   # non-US product decision: everything visible + filterable

    p["property_land_use_category"] = classify(p)
    vacant = p["property_land_use_category"].str.startswith("Undeveloped plot")
    p["property_land_use_refined"] = np.where(vacant, "Vacant", None)
    sk = (p["m_skatteetaten"] / value).where(value > 0)
    p["value_basis"] = np.select(
        [~(value > 0), sk >= 0.99, sk <= 0.01],
        [None, f"Skatteetaten market value ({TAX_YEAR - 2} tax return)", "Municipal valuation"],
        default="Skatteetaten market value + municipal valuation")

    first = p["members"].str[0]
    p["parcel_id"] = first.map(fmt_k3)
    p["matrikkel_numbers"] = p["members"].map(lambda ks: ", ".join(fmt_k3(k) for k in ks))
    p["link"] = "https://seeiendom.kartverket.no/eiendom/0301/" + first + "/0"
    p["district"] = districts(p, os.path.join(HERE, "..", "..", "viz", "public", "oslo-district-overlay.geojson")
                              if overlay else None)

    keep = ["geometry", "parcel_id", "matrikkel_numbers", "address", "district",
            "property_land_use_category", "property_land_use_refined", "value_basis", "tax_exemption",
            "tax_rows", "exemption_flag", "likely_remnant",
            "current_full_land_value", "tax_base", "property_tax",
            "land_value_per_sqm", "land_value_per_sqft",
            "land_area_sqm", "land_area_sqft", "land_area_acres", "link"]
    out = gpd.GeoDataFrame(p[keep].copy(), geometry="geometry", crs=UTM).to_crs(4326)
    for c in ("parcel_id", "matrikkel_numbers", "address", "district", "property_land_use_category",
              "property_land_use_refined", "value_basis", "tax_exemption", "link"):
        out[c] = out[c].astype("object").where(out[c].notna(), None)

    # ── 5. post-flight ───────────────────────────────────────────────────────────────────
    assert not out["parcel_id"].duplicated().any(), "duplicate parcel_id in output"
    assert out.geometry.geom_type.isin(["Polygon", "MultiPolygon"]).all()

    # Singularities: valued parcels far above their own block (skill §10). Reviewable list.
    from data.parcel_calculations import land_value_singularities
    sing = land_value_singularities(out[out["likely_remnant"] == 0])
    sing_path = os.path.join(data_dir, f"{slug}-singularities.csv")
    (out.loc[sing.index, ["parcel_id", "address", "property_land_use_category", "tax_rows",
                          "current_full_land_value", "land_area_sqm", "land_value_per_sqm"]]
     .join(sing[["nb_median", "ratio"]].assign(nb_median=sing["nb_median"] * SQM_TO_SQFT)
           .rename(columns={"nb_median": "neighbourhood_median_per_sqm"}))
     .sort_values("ratio", ascending=False).to_csv(sing_path, index=False))
    print(f"singularities (>= 4x the 300 m neighbourhood, top 10% citywide): {len(sing):,} -> {sing_path}")

    v = out["current_full_land_value"]
    if write:
        path = os.path.join(data_dir, f"{slug}-parcels.parquet")
        out.to_parquet(path, index=False)
        print(f"\n✅ {len(out):,} parcels -> {path}")
    else:
        print(f"\n✅ {len(out):,} parcels (not written)")
    print(f"   valued: {int((v > 0).sum()):,}; total value {v.sum()/1e9:,.1f} bn kr; "
          f"tax base {out['tax_base'].sum()/1e9:,.1f} bn kr; tax {out['property_tax'].sum()/1e9:,.2f} bn kr")
    print(f"   remnants (< {REMNANT_SQM:.0f} m², valued): {int(out['likely_remnant'].sum()):,}")
    print(out.groupby("property_land_use_category").agg(
        n=("parcel_id", "size"), bn_kr=("current_full_land_value", lambda s: s.sum() / 1e9),
        km2=("land_area_sqm", lambda s: s.sum() / 1e6),
        kr_m2_median=("land_value_per_sqm", "median")).round(1).to_string())
    print(out.groupby("district").agg(
        n=("parcel_id", "size"), bn_kr=("current_full_land_value", lambda s: s.sum() / 1e9),
        kr_m2=("current_full_land_value", lambda s: s.sum() / out.loc[s.index, "land_area_sqm"][s > 0].sum()),
    ).round(1).sort_values("kr_m2", ascending=False).to_string())
    print(out["value_basis"].value_counts(dropna=False).to_string())
    print(out["property_land_use_refined"].value_counts(dropna=False).to_string())
    print(f"bounds: {out.total_bounds.round(4)}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tax-xlsx", default=None, help="Eiendomsskattelisten (XLSX). Downloaded if omitted.")
    ap.add_argument("--exempt-xlsx", default=None, help="Fritakslisten (XLSX). Downloaded if omitted.")
    ap.add_argument("--gdb", default=None, help="Extracted Eiendomskart Teig .gdb. Downloaded if omitted.")
    ap.add_argument("--no-overlay", action="store_true", help="Don't rewrite viz/public/oslo-district-overlay.geojson.")
    args = ap.parse_args()
    build(args.tax_xlsx, args.exempt_xlsx, args.gdb, overlay=not args.no_overlay)


if __name__ == "__main__":
    main()
