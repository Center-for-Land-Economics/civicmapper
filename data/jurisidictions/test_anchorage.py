"""Anchorage appraisal reconciliation on multi-part and shared parcels."""
import geopandas as gpd
import pytest
from shapely.geometry import box

from anchorage import sites


def record(pin, x, land, building=0, taxable=1):
    return dict(Parcel_ID=pin, Appraisal_Year=2026, Parcel_ID_URL=f"https://example.org/{pin}",
                Parcel_Address="1 MAIN ST", Land_Use="Residential", Lot_Size=650,
                Appraised_Land_Value=land, Appraised_Building_Value=building,
                Appraised_Total_Value=land + building, NetTaxableValue=taxable,
                geometry=box(x, 61.2, x + 0.0001, 61.2001))


def test_account_and_footprint_each_count_once():
    raw = gpd.GeoDataFrame([
        record("001", -149.9, 70000, 10000),
        record("001", -149.8, 70000, 10000),
        record("002", -149.8, 0, 220000),
        record("003", -149.8, 0, 310000, taxable=0),
        record("004", -149.7, 90000),
    ], crs=4326)
    p = sites(raw).set_index("parcel_id")
    assert set(p.index) == {"001", "004"}
    assert p.loc["001", "account_count"] == 2
    assert p.loc["001", "current_full_land_value"] == 70000
    assert p.loc["001", "full_market_value"] == 300000
    assert p.loc["001", "land_area_sqft"] == pytest.approx(2 * p.loc["004", "land_area_sqft"])
    assert p.loc["001", "land_value_per_sqft"] == pytest.approx(70000 / p.loc["001", "land_area_sqft"])


def test_reject_conflicting_appraisals():
    raw = gpd.GeoDataFrame([record("001", -149.9, 1), record("001", -149.8, 2)], crs=4326)
    with pytest.raises(ValueError, match="Conflicting"):
        sites(raw)
