"""python -m pytest test_michigan_sev.py"""
import geopandas as gpd
import pytest
from shapely.geometry import box

from michigan_sev import kent_parcels


def row(pnum, x, sev, cls="401", **kw):
    flags = dict(CONDO_FLAG="No", HYDRO_FLAG="No", INROW_FLAG="No", RAILRDROW_FLAG="No",
                 COMMONELEMENT_FLAG="No")
    return {"PNUM": pnum, "PROPERTYADDRESS": f"{pnum}  MAIN  ST", "PROPERTYCLASS": cls + "  ",
            "SEVTRIBUNAL1": sev, "geometry": box(x, 42.9, x + .001, 42.901), **flags, **kw}


def run(*rows):
    return kent_parcels(gpd.GeoDataFrame(list(rows), geometry="geometry", crs=4326)).set_index("parcel_number")


def test_total_value_is_twice_sev_and_exempt_dropped():
    out = run(row("A", -85.6, 100.0), row("B", -85.5, 0), row("C", -85.4, 50, HYDRO_FLAG="Yes"))
    assert list(out.index) == ["A"]
    assert out.loc["A", "current_full_land_value"] == 200
    assert out.loc["A", "address"] == "A MAIN ST"


def test_condo_units_on_one_polygon_are_summed():
    out = run(row("A", -85.6, 100, "407", CONDO_FLAG="Yes"), row("B", -85.6, 150, "407", CONDO_FLAG="Yes"))
    assert len(out) == 1 and out.loc["B", "units"] == 2
    assert out.loc["B", "current_full_land_value"] == 500
    assert out.loc["B", "property_land_use_category"] == "Residential Condo"


def test_multi_piece_parcel_counts_value_once():
    out = run(row("A", -85.6, 100), row("A", -85.5, 100))
    assert out.loc["A", "current_full_land_value"] == 200
    assert out.loc["A", "geometry"].geom_type == "MultiPolygon"


def test_repeated_parcel_with_different_values_is_refused():
    with pytest.raises(ValueError):
        run(row("A", -85.6, 100), row("A", -85.5, 101))


def test_only_the_assessor_class_says_vacant():
    out = run(row("A", -85.6, 10, "402"), row("B", -85.5, 10))
    assert out.loc["A", "property_land_use_refined"] == "Vacant"
    assert out["property_land_use_refined"].isna().tolist() == [False, True]
