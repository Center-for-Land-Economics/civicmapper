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


def test_mixed_use_shared_geometry_conserves_every_account():
    footprint = box(-84.39, 33.75, -84.389, 33.751)
    raw = gpd.GeoDataFrame({
        "ParcelID": ["residential", "commercial", "garage"],
        "LUCode": ["106", "356", "338"],
        "LandAppr": [20_000, 30_000, 5_000],
        "ImprAppr": [80_000, 120_000, 15_000],
        "TotAppr": [100_000, 150_000, 20_000],
        "geometry": [footprint] * 3,
    }, crs="EPSG:4326")
    merged = fc._merge_condos(raw)
    assert len(merged) == 1
    assert merged.iloc[0].LandAppr == raw.LandAppr.sum()
    assert merged.iloc[0].ImprAppr == raw.ImprAppr.sum()
    assert merged.iloc[0].condo_units == 3


def test_common_area_requires_spatial_and_account_match():
    from shapely.geometry import Polygon
    stub = box(750_000, 3_740_000, 750_003, 3_740_003)
    parent = box(749_990, 3_739_990, 750_030, 3_740_030)
    raw = gpd.GeoDataFrame({
        "ParcelID": ["17 010600050001", "18 010600050001"],
        "LUCode": ["106", "106"],
        "LandAppr": [50_000, 10_000], "ImprAppr": [100_000, 30_000],
        "TotAppr": [150_000, 40_000],
        "geometry": [stub, box(750_010, 3_740_010, 750_013, 3_740_013)],
    }, crs=fc.UTM)
    common = gpd.GeoDataFrame({"ParcelID": ["17 010600050099"], "geometry": [
        Polygon(parent.exterior, [stub.exterior.coords])]}, crs=fc.UTM)
    fixed = fc._merge_onto_parents(fc._merge_condos(raw), common)
    assert fixed.LandAppr.sum() == raw.LandAppr.sum()
    assert len(fixed) == 2
    recovered = fixed[fixed._geometry_source.eq("common_area")].iloc[0]
    assert recovered.ParcelID == raw.ParcelID.iloc[0]
    assert abs(recovered.geometry.area - parent.area) < 0.01
    assert fixed[fixed.ParcelID.eq(raw.ParcelID.iloc[1])].iloc[0]._geometry_source == "gis"


def test_reference_requires_matching_area_and_no_overlap():
    stub = box(750_000, 3_740_000, 750_003, 3_740_003)
    footprint = box(749_990, 3_739_990, 750_030, 3_740_030)
    p = gpd.GeoDataFrame({"ParcelID": ["a"], "LandAcres": [footprint.area * 10.7639 / 43560],
                         "condo_units": [float("nan")], "_geometry_source": ["gis"],
                         "geometry": [stub]}, crs=fc.UTM)
    reference = gpd.GeoDataFrame({"PARCELID": ["a"], "geometry": [footprint]}, crs=fc.UTM)
    fixed = fc._recover_reference_geometry(p, reference)
    assert fixed.iloc[0]._geometry_source == "reference_parcel"
    assert fixed.geometry.iloc[0].equals(footprint)
    p.loc[0, "LandAcres"] = 20
    assert fc._recover_reference_geometry(p, reference).iloc[0]._geometry_source == "gis"


def test_building_proxy_rejects_overlap_with_other_taxable_parcel():
    stub = box(750_000, 3_740_000, 750_003, 3_740_003)
    footprint = box(749_990, 3_739_990, 750_030, 3_740_030)
    p = gpd.GeoDataFrame({"ParcelID": ["a"], "LUCode": ["106"], "LandAppr": [100],
                         "ImprAppr": [500], "TotAppr": [600], "condo_units": [2],
                         "_unit_count": [2], "_geometry_source": ["gis"], "geometry": [stub]}, crs=fc.UTM)
    b = gpd.GeoDataFrame(geometry=[footprint], crs=fc.UTM)
    fixed = fc._recover_building_footprints(p, b)
    assert fixed.iloc[0]._geometry_source == "building_proxy"
    assert fixed.iloc[0].LandAppr == 100
    other = p.copy()
    other.loc[0, "ParcelID"] = "b"
    other.loc[0, "condo_units"] = float("nan")
    other.geometry = [footprint]
    both = gpd.GeoDataFrame(__import__("pandas").concat([p, other], ignore_index=True), crs=fc.UTM)
    assert fc._recover_building_footprints(both, b)._geometry_source.eq("gis").all()


def test_transform_corrects_independent_area_but_not_condo_unit_acreage():
    # 600 sq ft mapped parcel, 6,000 sq ft reported; separate 97 sq ft condo stub.
    independent = box(750_000, 3_740_000, 750_008, 3_740_007)
    condo = box(750_100, 3_740_100, 750_103, 3_740_103)
    raw = gpd.GeoDataFrame({
        "ParcelID": ["independent", "unit-1", "unit-2"],
        "Address": ["Independent", "Unit 1", "Unit 2"],
        "LUCode": ["321", "106", "106"], "ClassCode": ["C3", "R3", "R3"],
        "LandAppr": [600_000, 20_000, 30_000],
        "ImprAppr": [800_000, 80_000, 120_000],
        "TotAppr": [1_400_000, 100_000, 150_000],
        "LandAcres": [6000/43560, 1000/43560, 2000/43560],
        "LivUnits": [1, 1, 1], "TaxYear": [2027]*3,
        "geometry": [independent, condo, condo],
    }, crs=fc.UTM).to_crs(4326)
    fixed = fc.transform(raw).set_index("parcel_id")
    assert fixed.current_full_land_value.sum() == raw.LandAppr.sum()
    assert fixed.loc["independent", "area_source"] == "reported"
    assert abs(fixed.loc["independent", "land_value_per_sqft"] - 100) < .01
    assert fixed.loc["unit-1", "area_source"] == "gis"
    assert fixed.loc["unit-1", "likely_remnant"] == 1
    assert fixed.loc["unit-1", "condo_units"] == 2
    assert fixed.loc["unit-1", "current_full_land_value"] == 50_000


def test_city_cadastral_merges_buildings_and_same_site_commercial_account():
    foot = box(750000, 3740000, 750100, 3740100)
    p = gpd.GeoDataFrame({
        'ParcelID': ['17 010600010001', '17 010600010002', '17 010600010003'],
        'Address': ['75 FIFTH ST UNIT 1','75 FIFTH ST UNIT 2','75 FIFTH ST'],
        'LUCode': ['106','355','374'], 'LandAppr': [100,200,300],
        'ImprAppr': [1000,2000,3000], 'TotAppr': [1100,2200,3300],
        '_unit_count': [2,1,1], 'condo_units': [2,1,float('nan')],
        '_geometry_source': ['building_proxy','gis','gis'],
        'geometry': [box(750010,3740010,750040,3740040), box(750050,3740050,750053,3740053),
                     box(750080,3740080,750090,3740090)],
    }, crs=fc.UTM)
    lots = gpd.GeoDataFrame({'STATUS':['A','A'],'FCODE':['CITY LOT','CONDO MULTI'],
                             'PIN':['one','two'],'geometry':[foot,foot]},crs=fc.UTM)
    merged=fc._recover_city_lots(p,lots)
    assert len(merged)==1 and merged.iloc[0]._geometry_source=='city_cadastral'
    assert merged.iloc[0].LandAppr==600 and merged.iloc[0].ImprAppr==6000
    assert merged.geometry.iloc[0].equals(foot)
    p.loc[2,'Address']='77 FIFTH ST'
    assert len(fc._recover_city_lots(p,lots))==3  # different site, do not swallow


def test_existing_full_condo_footprint_takes_priority_over_partial_city_lot():
    foot = box(750000,3740000,750050,3740050)
    p = gpd.GeoDataFrame({'ParcelID':['14 007800140001','14 007800140002'],
        'Address':['300 WEST PEACHTREE ST UNIT 1','300 WEST PEACHTREE ST UNIT 2'],
        'LUCode':['106','106'],'LandAppr':[1000,100], 'ImprAppr':[5000,500],
        'TotAppr':[6000,600], 'condo_units':[20,1], '_unit_count':[20,1],
        '_geometry_source':['gis','gis'], 'geometry':[foot,box(750010,3740010,750013,3740013)]},crs=fc.UTM)
    fixed=fc._merge_onto_existing_condos(p)
    assert len(fixed)==1 and fixed.iloc[0]._geometry_source=='gis_parent'
    assert fixed.iloc[0].LandAppr==1100 and fixed.iloc[0].condo_units==21
    assert fixed.geometry.iloc[0].equals(foot)


def test_wren_site_requires_all_audited_accounts_and_building_coverage():
    ids = [fc.WREN_ANCHOR, *sorted(fc.WREN_ACCOUNTS - {fc.WREN_ANCHOR})]
    # Thirteen contiguous 10 m x 65 m parcels total ~2.09 acres.
    parcels = gpd.GeoDataFrame({'ParcelID': ids, 'Address': ['site'] * 13,
        'LUCode': ['2B0'] + ['300'] * 12, 'LandAppr': [100] * 13,
        'ImprAppr': [200] * 13, 'TotAppr': [300] * 13,
        'condo_units': [float('nan')] * 13, '_unit_count': [1] * 13,
        '_geometry_source': ['gis'] * 13,
        'geometry': [box(750000 + i*10,3740000,750010+i*10,3740065) for i in range(13)]},crs=fc.UTM)
    buildings = gpd.GeoDataFrame(geometry=[box(750001,3740010,750129,3740055)],crs=fc.UTM)
    merged = fc._recover_wren_site(parcels, buildings)
    assert len(merged) == 1 and merged.iloc[0].ParcelID == fc.WREN_ANCHOR
    assert merged.iloc[0].LandAppr == 1300 and merged.iloc[0].ImprAppr == 2600
    assert merged.iloc[0]._geometry_source == 'development_union'
    assert len(fc._recover_wren_site(parcels.iloc[:-1], buildings)) == 12


def test_split_interest_recovers_exempt_ground_and_taxable_parent():
    import numpy as np
    ground = box(750000,3740000,750100,3740100)
    other = box(750200,3740000,750300,3740100)
    p = gpd.GeoDataFrame({
        'ParcelID':['14 005300010001','14 005300010002','17 010700040001','17 010700040002'],
        'LUCode':['2H1','2H2','888','88O'],
        'LandAppr':[0,0,1000,0],'ImprAppr':[300,400,0,500],'TotAppr':[300,400,1000,500],
        'LandAcres':[np.nan,np.nan,2,np.nan], 'condo_units':[np.nan]*4,
        '_geometry_source':['gis']*4,
        'geometry':[box(750010,3740010,750020,3740020),box(750030,3740030,750040,3740040),
                    other,box(750210,3740010,750220,3740020)]
    },crs=fc.UTM)
    e = gpd.GeoDataFrame({'ParcelID':['14 005300010099'],'LandAppr':[9000],'ImprAppr':[0],
                          'geometry':[ground]},crs=fc.UTM)
    fixed=fc._recover_split_interests(p,e)
    assert len(fixed)==2
    assert fixed._geometry_source.eq('split_interest_ground').all()
    assert fixed.LandAppr.sum()==1000 and fixed.ImprAppr.sum()==1200
    assert set(fixed.area)=={10000}


def test_split_interest_joins_multiple_exempt_lots_but_rejects_unrelated_overlap():
    import numpy as np
    p=gpd.GeoDataFrame({'ParcelID':['14 005300010001'],'LUCode':['2H1'],
        'LandAppr':[0],'ImprAppr':[100],'TotAppr':[100],'LandAcres':[np.nan],
        'condo_units':[np.nan],'_geometry_source':['gis'],
        'geometry':[box(750045,3740045,750055,3740055)]},crs=fc.UTM)
    e=gpd.GeoDataFrame({'ParcelID':['14 005300010099','14 005300020099'],
        'LandAppr':[1000,2000],'ImprAppr':[0,0],
        'geometry':[box(750000,3740000,750050,3740100),box(750050,3740000,750100,3740100)]},crs=fc.UTM)
    fixed=fc._recover_split_interests(p,e)
    assert fixed.iloc[0]._geometry_source=='split_interest_ground'
    assert fixed.area.iloc[0]==10000 and fixed.LandAppr.sum()==0
    e.loc[1,'ParcelID']='15 005300020099'
    assert fc._recover_split_interests(p,e).iloc[0]._geometry_source=='gis'


def test_split_interest_exact_hole_disambiguates_nested_cross_lot_ground():
    import numpy as np
    from shapely.geometry import Polygon
    stub = box(750020,3740020,750025,3740025)
    ground = box(750000,3740000,750050,3740050)
    outer = box(749950,3739950,750100,3740100)
    p=gpd.GeoDataFrame({'ParcelID':['17 014900090841','17 015000090730','17 015000090731'],
        'LUCode':['889','400','400'],'LandAppr':[0,1000,2000],'ImprAppr':[100,0,0],
        'TotAppr':[100,1000,2000],'LandAcres':[np.nan,.6,4],
        'condo_units':[np.nan]*3,'_geometry_source':['gis']*3,
        'geometry':[stub,Polygon(ground.exterior,[stub.exterior.coords]),
                    Polygon(outer.exterior,[ground.exterior.coords])]},crs=fc.UTM)
    e=p.iloc[:0].copy()
    fixed=fc._recover_split_interests(p,e)
    assert len(fixed)==2
    merged=fixed[fixed._geometry_source.eq('split_interest_ground')].iloc[0]
    assert merged.geometry.equals(ground) and merged.LandAppr==1000
    assert fixed.LandAppr.sum()==3000 and fixed.ImprAppr.sum()==100


def test_audited_air_rights_requires_all_accounts_and_shared_building(monkeypatch):
    import numpy as np
    monkeypatch.setattr(fc, "AIR_RIGHTS_SITES", {"a": {"a", "b"}})
    p=gpd.GeoDataFrame({'ParcelID':['a','b'],'LUCode':['88O','888'],
        'LandAppr':[100,200],'ImprAppr':[500,0],'TotAppr':[600,200],
        'condo_units':[np.nan]*2,'_geometry_source':['gis']*2,
        'geometry':[box(750000,3740000,750050,3740100),box(750050,3740000,750100,3740100)]},crs=fc.UTM)
    b=gpd.GeoDataFrame(geometry=[box(750010,3740010,750090,3740090)],crs=fc.UTM)
    fixed=fc._recover_audited_air_rights(p,b)
    assert len(fixed)==1 and fixed.area.iloc[0]==10000
    assert fixed.LandAppr.sum()==300 and fixed.ImprAppr.sum()==500
    assert fc._recover_audited_air_rights(p.iloc[:1],b).iloc[0]._geometry_source=='gis'
    b.geometry=[box(750010,3740010,750040,3740090)]
    assert len(fc._recover_audited_air_rights(p,b))==2
