import geopandas as gpd
from shapely.geometry import box

import fulton_county as fc


def test_categorize_published_codes():
    assert fc.categorize("100", 0) == "Vacant Land"
    assert fc.categorize("101", 100_000) == "Single Family"
    assert fc.categorize("106", 100_000) == "Condominium"
    assert fc.categorize("107", 100_000) == "Townhome"
    assert fc.categorize("206", 100_000) == "Mixed Use"
    assert fc.categorize("211", 100_000) == "Multifamily"
    assert fc.categorize("338", 100_000) == "Parking Garage"
    assert fc.categorize("339", 0) == "Parking Lot"
    assert fc.categorize("355", 100_000) == "Commercial Condominium"
    assert fc.categorize("701", 100_000) == "Utility"


def _frame(rows):
    df = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:32616")
    for col, default in (("exempt_class", False), ("is_common", False), ("LandAcres", float("nan")),
                         ("condo_units", float("nan")), ("LUCode", "106"), ("Address", "1 TEST ST")):
        if col not in df:
            df[col] = default
    return df


def test_sum_stacks_sums_partial_values_on_one_polygon():
    lot = box(0, 0, 50, 50)
    p = _frame({
        "ParcelID": ["u1", "u2", "house"],
        "land_val": [20_000.0, 30_000.0, 100_000.0],
        "bld_val": [80_000.0, 120_000.0, 300_000.0],
        "geometry": [lot, lot, box(100, 0, 150, 50)],
    })
    out = fc.sum_stacks(p, p["ParcelID"].ne("house"))
    condo = out[out["ParcelID"] == "u2"].iloc[0]
    assert len(out) == 2
    assert condo["land_val"] == 50_000 and condo["bld_val"] == 200_000
    assert condo["condo_units"] == 2


def _square(x, y, side=3.0):
    return box(x - side / 2, y - side / 2, x + side / 2, y + side / 2)


def test_merge_stubs_puts_tower_units_on_the_undrawn_lot():
    # A 60 x 60 m hole in the parcel map ringed by four neighbours; three 100 sq ft unit
    # squares stacked in it, plus one slightly larger unit square at the same spot.
    ring = [box(-100, -100, 160, 0), box(-100, 60, 160, 160), box(-100, 0, 0, 60), box(60, 0, 160, 60)]
    stub = _square(30, 30)
    p = _frame({
        "ParcelID": ["n1", "n2", "n3", "n4", "a", "b", "c", "d"],
        "LUCode": ["101"] * 4 + ["106"] * 4,
        "land_val": [1.0, 1.0, 1.0, 1.0, 100_000.0, 200_000.0, 300_000.0, 50_000.0],
        "bld_val": [0.0] * 4 + [1e6, 1e6, 1e6, 5e5],
        "geometry": ring + [stub, stub, stub, _square(30, 30, side=4.0)],
    })
    streets = gpd.GeoDataFrame({"FuncClass": []}, geometry=[], crs="EPSG:32616")
    out = fc.merge_stubs(p, streets)
    dev = out[out["LUCode"].eq("106")]
    assert len(dev) == 1
    dev = dev.iloc[0]
    assert dev["land_val"] == 650_000
    assert dev["condo_units"] == 4
    assert abs(dev.geometry.area - 3600) < 50  # the whole undrawn lot, not the unit squares
    assert abs(out["land_val"].sum() - p["land_val"].sum()) < 1
