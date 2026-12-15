"""Regression tests for strata and shared ground in the Vancouver tax report."""
import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from vancouver_bc import sites


def test_strata_and_multiple_coordinates_share_one_footprint():
    roll = pd.DataFrame({
        "report_year": "2026", "tax_assessment_year": "2026",
        "folio": ["01a", "01b", "02a", "03a", "03b", "04a"],
        "land_coordinate": ["01", "01", "02", "03", "03", "04"],
        "legal_type": ["STRATA", "STRATA", "LAND", "LAND", "LAND", "LAND"],
        "tax_levy": [10, 20, 30, 0, 40, None],
        "current_land_value": [100, 200, 300, 400, 500, None],
        "current_improvement_value": [15, 25, 30, 40, 50, None],
        "zoning_classification": "Residential",
    })
    shapes = gpd.GeoDataFrame({
        "tax_coord": ["01", "01", "02", "03", "04"],
        "civic_number": "23", "streetname": "MAIN ST",
    }, geometry=[box(0, 0, 5, 10), box(5, 0, 10, 10), box(0.001, 0, 10, 10),
                 box(10, 0, 20, 10), box(20, 0, 30, 10)], crs=26910)
    result = sites(roll, shapes).set_index("parcel_id")
    assert set(result.index) == {"01, 02", "03"}
    shared = result.loc["01, 02"]
    assert shared.strata_folios == 2 and shared.tax_rows == 3
    assert shared.current_full_land_value == 600 and shared.improvement_value == 70
    assert shared.land_area_sqm == 100 and shared.land_value_per_sqm == 6
    assert result.loc["03", "current_full_land_value"] == 500
    with pytest.raises(ValueError, match="unique folios"):
        sites(pd.concat([roll, roll.iloc[:1]]), shapes)
