"""City of Vancouver, BC. Contains information licensed under the Open Government Licence – Vancouver.
https://opendata.vancouver.ca/explore/assets/property-tax-report/
https://opendata.vancouver.ca/explore/assets/property-parcel-polygons/

Fetch just the 2026 report. The City updates its exports weekly. Remove both
cached inputs together to refresh the source snapshot.
"""
import urllib.request

import geopandas as gpd
import pandas as pd
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

API = "https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets/"


def export(folder, dataset, fmt, query=""):
    path = folder / f"{dataset}.{fmt}"
    if not path.exists():
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(f"{API}{dataset}/exports/{fmt}/{query}", tmp)
        tmp.replace(path)
    return path


def build(folder):
    tax = export(folder, "property-tax-report", "csv", "?delimiter=%3B&refine=report_year%3A2026")
    roll = pd.read_csv(tax, sep=";", dtype=str)
    roll.columns = roll.columns.str.lower()
    shapes = gpd.read_file(export(folder, "property-parcel-polygons", "geojson"))
    return sites(roll, shapes)


def shared_sites(p):
    """Group overlapping assessment interests before computing land area.

    Several land coordinates can cover the same ground (e.g. 351 Abbott).
    Some outlines differ by centimetres, others are nested air-space lots.
    Merge when >=99% of the smaller footprint lies inside the larger. Do
    not merge ordinary adjacent lots or a whole street sharing an address.
    """
    geom = p.geometry
    i, j = p.sindex.query(geom.representative_point(), predicate="within")
    area = geom.area.to_numpy()
    keep = (i != j) & (area[i] <= area[j])
    i, j = i[keep], j[keep]
    overlap = shapely.area(shapely.intersection(geom.array[i], geom.array[j]))
    same = overlap >= 0.99 * area[i]
    graph = coo_matrix((overlap[same], (i[same], j[same])), shape=(len(p), len(p)))
    _, labels = connected_components(graph, directed=False)
    p = p.assign(site=labels)
    stacked = p.site.duplicated(keep=False)
    print(f"Combining {stacked.sum():,} coordinates on {p.loc[stacked, 'site'].nunique():,} shared sites")
    if stacked.any():
        shared = p[stacked].dissolve("site", aggfunc={
            "parcel_id": ", ".join, "address": "first", "tax_rows": "sum", "strata_folios": "sum",
            "current_full_land_value": "sum", "improvement_value": "sum",
            "property_land_use_category": lambda z: z.iloc[0] if z.nunique() == 1 else "Multiple zones",
        })
        p = pd.concat([p[~stacked].set_index("site"), shared]).sort_index()
    return p.reset_index(drop=True).drop(columns="site", errors="ignore")


def sites(roll, shapes):
    if not roll.report_year.eq("2026").all() or roll.folio.isna().any() or not roll.folio.is_unique:
        raise ValueError("Expected a single 2026 report with unique folios")
    values = ["current_land_value", "current_improvement_value"]
    roll = roll.copy()
    roll[values] = roll[values].apply(pd.to_numeric)
    # The report has no exemption flag. Use a positive tax notice as a
    # proxy, retaining the actual assessment (not the levy or taxable value).
    roll = roll[pd.to_numeric(roll.tax_levy).gt(0)].copy()
    if roll[values].isna().any().any() or not roll.tax_assessment_year.eq("2026").all():
        raise ValueError("Missing values or mixed assessment years on billed folios")
    roll["strata"] = roll.legal_type.eq("STRATA")
    groups = roll.groupby("land_coordinate")
    totals = groups[values].sum().rename(columns={
        "current_land_value": "current_full_land_value",
        "current_improvement_value": "improvement_value"})
    totals["tax_rows"] = groups.size()
    totals["strata_folios"] = groups.strata.sum()
    totals["property_land_use_category"] = groups.zoning_classification.first().fillna("Unknown")
    totals.loc[groups.zoning_classification.nunique() > 1, "property_land_use_category"] = "Multiple zones"

    # Each strata folio contributes its own share. Union the geometry pieces
    # separately so a multi-part site never multiplies those assessments.
    polys = shapes.loc[shapes.tax_coord.isin(totals.index)].copy()
    print(f"Multi-part coordinates: {(polys.tax_coord.value_counts() > 1).sum():,}")
    polys["address"] = (polys.civic_number.fillna("") + " " + polys.streetname.fillna("")).str.strip().replace("", None)
    p = polys[["tax_coord", "address", "geometry"]].dissolve("tax_coord").join(totals, validate="1:1")
    p.index.name = "parcel_id"
    p = shared_sites(p.reset_index().to_crs(26910))
    area = p.area
    if not (area > 0).all() or not p.geometry.is_valid.all() or not p.parcel_id.is_unique:
        raise ValueError("Invalid or duplicate sites")
    p["land_area_sqm"] = area
    p["land_area_sqft"] = area / 0.3048**2
    p["land_area_acres"] = p.land_area_sqft / 43560
    land = p.current_full_land_value
    matched = roll[roll.land_coordinate.isin(polys.tax_coord)]
    for key, col in zip(values, ["current_full_land_value", "improvement_value"]):
        if p[col].sum() != matched[key].sum() or not p[col].sum() >= 0.99 * roll[key].sum() > 0:
            raise ValueError(f"Duplicated or missing {key} or coverage below 99%")
        print(f"{key}: {p[col].sum():,.0f} of {roll[key].sum():,.0f} CAD on billed folios")
    p["full_market_value"] = land + p.improvement_value
    p["land_value_per_sqm"] = land / area
    for key, val in [("land_value", land), ("improvement_value", p.improvement_value),
                     ("full_market_value", p.full_market_value)]:
        p[key + "_per_sqft"] = val / p.land_area_sqft
    # Zoning alone cannot establish actual use or vacancy.
    p["property_land_use_refined"] = None
    p["exemption_flag"] = 0
    p["likely_remnant"] = (p.land_area_sqft < 500).astype(int)
    return p.to_crs(4326)
