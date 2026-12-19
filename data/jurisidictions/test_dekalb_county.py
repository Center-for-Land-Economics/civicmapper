import geopandas as gpd
import pandas as pd
from shapely.geometry import Polygon, box

import dekalb_county as dk


def test_street_strips_city_state_zip():
    addr = pd.Series(["4872 Twin Lakes Trail Doraville, GA 30360", "17 Prescott Walk Atlanta, GA 30307", None])
    city = pd.Series(["Doraville", "Atlanta", None])
    assert dk._street(addr, city).tolist() == ["4872 Twin Lakes Trail", "17 Prescott Walk", ""]


def _parcels():
    # A 100 m x 100 m common-area lot (UTM metres) with a building punched out of it; the
    # building's outline carries two stacked units, and a second building sits in another hole.
    b1, b2 = box(10, 10, 30, 30), box(60, 60, 80, 80)
    common = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)], holes=[b1.exterior.coords, b2.exterior.coords])
    rows = [
        ("15 001 01 001", "106", False, False, 50_000, 200_000, b1),
        ("15 001 01 002", "106", False, False, 30_000, 150_000, b1),
        ("15 001 01 003", "106", False, False, 40_000, 180_000, b2),
        ("15 001 01 099", "100", False, True, 0, 0, common),
        ("15 001 01 100", "101", False, False, 60_000, 250_000, box(200, 0, 260, 60)),
    ]
    cols = ["ParcelID", "LANDUSECODE", "exempt_class", "is_common", "land_val", "bld_val", "geometry"]
    g = gpd.GeoDataFrame(pd.DataFrame(rows, columns=cols), geometry="geometry", crs=32616)
    g["StatedArea"] = 1.0
    return g


def test_merge_condos_onto_common_area_fills_holes():
    g = _parcels()
    g["condo_units"] = float("nan")
    out = dk.merge_condos(g, g["LANDUSECODE"].eq("106"), g["ParcelID"].str.rsplit(" ", n=1).str[0])
    dev = out[out["condo_units"].gt(0)]
    assert len(dev) == 1 and len(out) == 2
    d = dev.iloc[0]
    assert d["land_val"] == 120_000 and d["bld_val"] == 530_000
    assert d["condo_units"] == 3
    assert d["land_source"] == "common_area_parcel"
    assert abs(d.geometry.area - 100 * 100) < 1  # holes filled: the whole lot
    assert out["land_val"].sum() == 180_000  # nothing lost or doubled
