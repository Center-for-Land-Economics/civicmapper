"""Parking lots take their parcel's regions (bake_cluster.tag_lots_from_parcels).

    cd data/jurisidictions && python -m pytest test_parking_regions.py -q

Regression for the stray-folding bug: region_tagging._fold_strays, meant for parcels, moved most
suburbs' lots into a big neighbour (LA County: Pomona -> Arcadia, Palmdale -> Lancaster).
"""
import geopandas as gpd
from shapely.geometry import box

from bake_cluster import check_lot_regions, tag_lots_from_parcels


def _parcels():
    # Two towns side by side near LA, each with four 0.01-degree parcels, plus a gap at x 0.04-0.05.
    rows = []
    for town, x0 in (("Big City", -118.10), ("Small Town", -118.05)):
        for i in range(4):
            rows.append({"jurisdiction": town, "school_district": f"{town} USD",
                         "geometry": box(x0 + i * 0.01, 34.0, x0 + (i + 1) * 0.01 - 0.001, 34.01)})
    return gpd.GeoDataFrame(rows, crs=4326)


def _lot(x, tag):
    return {"jurisdiction": tag, "school_district": "(None)",
            "geometry": box(x, 34.004, x + 0.0005, 34.0045)}


def test_lots_take_their_parcels_region():
    parcels = _parcels()
    # Mis-tagged as the folding did it: Small Town's lots carry "Big City".
    lots = gpd.GeoDataFrame([_lot(-118.045, "Big City"), _lot(-118.025, "Big City"),
                             _lot(-118.095, "Big City")], crs=4326)
    changed = tag_lots_from_parcels(lots, parcels, ["jurisdiction", "school_district"])
    assert list(lots["jurisdiction"]) == ["Small Town", "Small Town", "Big City"]
    assert list(lots["school_district"]) == ["Small Town USD", "Small Town USD", "Big City USD"]
    assert changed["jurisdiction"] == 2


def test_off_parcel_lot_with_unknown_region_takes_nearest_parcel():
    parcels = _parcels()
    # In the gap between parcels (x -118.0605) with a region no parcel uses (a folded stray).
    lots = gpd.GeoDataFrame([_lot(-118.0608, "Tiny Village")], crs=4326)
    tag_lots_from_parcels(lots, parcels, ["jurisdiction"])
    assert lots["jurisdiction"].iloc[0] in {"Big City", "Small Town"}


def test_off_parcel_lot_with_known_region_is_kept():
    parcels = _parcels()
    lots = gpd.GeoDataFrame([_lot(-118.0608, "Small Town")], crs=4326)
    tag_lots_from_parcels(lots, parcels, ["jurisdiction"])
    assert lots["jurisdiction"].iloc[0] == "Small Town"


def test_check_flags_a_region_whose_lots_all_moved():
    parcels = _parcels()
    lots = gpd.GeoDataFrame([_lot(-118.05 + i * 0.01 + 0.002, "Big City") for i in range(4)]
                            + [_lot(-118.05 + i * 0.01 + 0.004, "Big City") for i in range(2)], crs=4326)
    problems = check_lot_regions(lots, parcels, ["jurisdiction"])
    assert problems and "Small Town" in problems[0]
    tag_lots_from_parcels(lots, parcels, ["jurisdiction"])
    assert check_lot_regions(lots, parcels, ["jurisdiction"]) == []


def test_combined_value_bake_refuses_parking():
    # Oslo has total value only: lots would be priced at total value per area.
    import pytest
    from bake_cluster import BAKES, bake_parking, mark_parking_lots
    b = BAKES["oslometro"]
    assert b.combined_value_only
    for step in (bake_parking, mark_parking_lots):
        with pytest.raises(SystemExit, match="combined_value_only"):
            step(b)
