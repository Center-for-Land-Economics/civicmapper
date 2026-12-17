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


def test_merge_condos_sums_values_and_keeps_land_once():
    footprint = box(-84.39, 33.75, -84.389, 33.751)
    raw = gpd.GeoDataFrame({
        "ParcelID": ["unit-1", "unit-2", "house"],
        "LUCode": ["106", "106", "101"],
        "LandAppr": [20_000, 30_000, 100_000],
        "ImprAppr": [80_000, 120_000, 300_000],
        "TotAppr": [100_000, 150_000, 400_000],
        "geometry": [footprint, footprint, box(-84.40, 33.75, -84.399, 33.751)],
    }, crs="EPSG:4326")
    merged = fc._merge_condos(raw)
    condo = merged[merged["LUCode"] == "106"].iloc[0]
    assert len(merged) == 2
    assert condo["LandAppr"] == 50_000
    assert condo["ImprAppr"] == 200_000
    assert condo["condo_units"] == 2
