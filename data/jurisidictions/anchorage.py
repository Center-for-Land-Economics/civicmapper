"""Anchorage Municipality, Alaska (02020), 2026 GIS appraisal roll."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from tx_common import fetch_arcgis_geojson

sys.path.append(str(Path(__file__).resolve().parents[1]))
from parcel_calculations import check_area_agreement, gis_area_sqft  # noqa: E402

LAYER = ("https://services2.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/services/"
         "PropertyInformation_Hosted/FeatureServer/0")
FIELDS = ("OBJECTID,Appraisal_Year,Parcel_ID,Parcel_ID_URL,Land_Use,Parcel_Address,"
          "Lot_Size,Appraised_Land_Value,Appraised_Building_Value,Appraised_Total_Value,"
          "NetTaxableValue")
VALUES = ["Appraised_Land_Value", "Appraised_Building_Value", "Appraised_Total_Value"]


def build(directory):
    cache = directory / "moa.parquet"
    raw = fetch_arcgis_geojson(LAYER, out_fields=FIELDS, cache=cache)
    count = requests.get(LAYER + "/query", params={"where": "1=1", "returnCountOnly": "true",
                                                  "f": "json"}, timeout=60).json()["count"]
    if raw.OBJECTID.nunique() != count or count < 90_000:
        raise ValueError(f"Check Anchorage source coverage and refresh {cache}")
    return sites(raw)


def sites(raw):
    # Net taxable value selects accounts, but we display the full appraisal.
    r = raw[raw.NetTaxableValue.gt(0)].sort_values("Parcel_ID").reset_index(drop=True)
    if (r.empty or not r.Appraisal_Year.eq(2026).all() or not r.Parcel_ID.fillna("").str.strip().ne("").all()
            or not r.geometry.is_valid.all() or r.geometry.is_empty.any()
            or r[VALUES].isna().any().any()
            or not (r.Appraised_Land_Value + r.Appraised_Building_Value == r.Appraised_Total_Value).all()):
        raise ValueError("Invalid Anchorage appraisal or geometry")

    # One account may span several polygons, and one polygon may have many
    # accounts (especially condominiums). Connect rows sharing either key.
    # An 8-digit base PIN alone would also merge unrelated airport leases.
    shapes = r.geometry.normalize().to_wkb()
    account, pins = pd.factorize(r.Parcel_ID)
    footprint, polygons = pd.factorize(shapes)
    n = len(pins) + len(polygons)
    graph = coo_matrix((np.ones(len(r), dtype=bool), (account, len(pins) + footprint)),
                       shape=(n, n))
    _, labels = connected_components(graph, directed=False)
    r["site"] = labels[account]
    if r.drop_duplicates(["Parcel_ID", *VALUES]).Parcel_ID.duplicated().any():
        raise ValueError("Conflicting appraisals for a repeated Anchorage account")
    accounts = r.drop_duplicates("Parcel_ID")
    groups = accounts.groupby("site")
    totals = groups[VALUES].sum()
    totals["account_count"] = groups.size()
    totals["parcel_id"] = groups.Parcel_ID.first()
    totals["link"] = groups.Parcel_ID_URL.first()
    totals["address"] = accounts.drop_duplicates("site").set_index("site").Parcel_Address
    totals["property_land_use_category"] = groups.Land_Use.first()
    totals.loc[groups.Land_Use.nunique() > 1, "property_land_use_category"] = "Multiple uses"

    footprints = r.loc[~shapes.duplicated(), ["site", "geometry"]]
    p = footprints.dissolve("site").join(totals, validate="1:1")
    if (not p.geometry.is_valid.all() or not p[VALUES].sum().eq(accounts[VALUES].sum()).all()
            or p.account_count.sum() != len(accounts)):
        raise ValueError("Invalid site or lost/duplicated Anchorage value")
    print(f"{len(accounts):,} taxable accounts on {len(p):,} sites")
    p = p.rename(columns=dict(zip(VALUES, ["current_full_land_value", "improvement_value",
                                         "full_market_value"])))
    p["land_area_sqft"] = p.geometry.apply(gis_area_sqft)
    if not p.land_area_sqft.gt(0).all():
        raise ValueError("Non-positive Anchorage site area")
    check_area_agreement(p.land_area_sqft, groups.Lot_Size.sum(), label="Anchorage Lot_Size")
    p["land_area_acres"] = p.land_area_sqft / 43560
    for key in ["land_value", "improvement_value", "full_market_value"]:
        col = "current_full_land_value" if key == "land_value" else key
        p[key + "_per_sqft"] = p[col] / p.land_area_sqft
    # Most condos have no separate land assessment. Keep the reported split
    # and avoid inferring vacancy or underuse from improvement ratios.
    p["property_land_use_refined"] = None
    p["exemption_flag"] = 0
    p["likely_remnant"] = (p.land_area_sqft < 500).astype(int)
    return p.reset_index(drop=True)
