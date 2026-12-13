"""Build the King County pilot frames from fetch.py and prep_history.py output.

Usage: python prep.py <raw_dir> <frames_dir>

Needs in <frames_dir>: value_history.parquet (prep_history.py) and locations.parquet
(pid, lat, lon: point on surface of each King parcel in CivicMapper's pugetsound-wa
parquet, read-only). Writes to <frames_dir>:
  parcels.parquet   the suite's standard parcel frame; values are tax year 2027
                    (as of 2026-01-01, posted Jul-Sep 2026)
  sales.parquet     every residential transfer since 2014 with the validity flags below
  vintages.parquet  L and I per parcel for tax years 2014-2027 (value_history, wide years)

Owner, buyer, seller and mailing fields are never read (usecols throughout).

Sales validity (the county publishes no qualified flag in the extract; its sale warning
codes are the screen its sales-identification group applies):
  f_valid   price > 0, a warranty deed (instrument 2-5), sale reason "None", and no sale
            warning other than 26 (improvement characteristics changed since sale)
  f_single  the excise tax number covers one parcel
  new_bldg  warning 26, a "land with new building" sale, a house built or renovated in
            the year of sale or later, or a land-only sale of a parcel now built on
"""
import sys
import zipfile
from pathlib import Path

import h3
import numpy as np
import pandas as pd

RAW, FR = Path(sys.argv[1]), Path(sys.argv[2])
CUR = 2027                                    # tax year of the current values


def extract(zname, member, cols):
    with zipfile.ZipFile(RAW / zname) as z, z.open(member) as f:
        d = pd.read_csv(f, usecols=cols, dtype=str, encoding="latin-1")
    return d.apply(lambda c: c.str.strip())


def pid(d):
    return d.Major.str.zfill(6) + d.Minor.str.zfill(4)


VIEW = ["MtRainier", "Olympics", "Cascades", "Territorial", "SeattleSkyline", "PugetSound",
        "LakeWashington", "LakeSammamish", "SmallLakeRiverCreek", "OtherView"]
pc = extract("Parcel.zip", "EXTR_Parcel.csv",
             ["Major", "Minor", "PropType", "Area", "SubArea", "DistrictName", "CurrentZoning",
              "PresentUse", "SqFtLot", "WfntLocation", "TrafficNoise", "AirportNoise", "PowerLines",
              "Topography", "Unbuildable"] + VIEW)
pc["pid"] = pid(pc)
pc = pc.drop_duplicates("pid").set_index("pid")

rb = extract("Residential_Building.zip", "EXTR_ResBldg.csv",
             ["Major", "Minor", "BldgNbr", "NbrLivingUnits", "Stories", "BldgGrade", "SqFtTotLiving",
              "YrBuilt", "YrRenovated", "Condition"])
rb["pid"] = pid(rb)
for c in ["NbrLivingUnits", "Stories", "BldgGrade", "SqFtTotLiving", "YrBuilt", "YrRenovated", "Condition"]:
    rb[c] = pd.to_numeric(rb[c], errors="coerce")
rb = rb.sort_values(["pid", "BldgNbr"])
b1 = rb.drop_duplicates("pid").set_index("pid")
agg = rb.groupby("pid").agg(n_bldg=("BldgNbr", "size"), sqft=("SqFtTotLiving", "sum"),
                            units=("NbrLivingUnits", "sum"), yr_reno=("YrRenovated", "max"))

vh = pd.read_parquet(FR / "value_history.parquet")
vh = vh[vh.tax_yr.between(2014, CUR)]
cur = vh[vh.tax_yr == CUR].set_index("pid")

p = pd.DataFrame(index=pc.index)
p["pid"] = pc.index
pu, pt = pc.PresentUse, pc.PropType
nb = agg.n_bldg.reindex(p.index).fillna(0)
g = pd.Series("Commercial", index=p.index)
g[pu.isin(["11", "16", "17", "18", "10"])] = "Apartments"
g[pu.isin(["3", "4", "5"])] = "2-4 family"
g[pu == "8"] = "Manufactured"
g[pu.isin(["2", "6", "9"]) & (nb == 1)] = "1-family"
g[pu.isin(["2", "6", "9"]) & (nb > 1)] = "Several houses"
g[pu == "29"] = "Townhouse"
g[pu == "300"] = "Vacant residential"
g[pu.isin(["301", "309", "316"])] = "Vacant other"
g[pt == "K"] = "Condo complex"
g[cur.TaxStatus.reindex(p.index).eq("X") | cur.TaxStatus.reindex(p.index).eq("E")] = "Exempt"
p["grp"] = g
p["L"] = cur.L.reindex(p.index)
p["I"] = cur.I.reindex(p.index)
p["T"] = p.L + p.I
p["lot_sqft"] = pd.to_numeric(pc.SqFtLot, errors="coerce").where(lambda x: x > 0)
p["zone"] = pc.CurrentZoning.replace("", None)
p["city"] = pc.DistrictName
p["area"] = pc.Area                           # the assessor's residential appraisal area
p["subarea"] = pc.Area + "-" + pc.SubArea
p["sqft"] = agg.sqft.reindex(p.index).where(lambda x: x > 0)
p["yr_built"] = b1.YrBuilt.reindex(p.index).where(lambda x: x > 1800)
p["yr_reno"] = agg.yr_reno.reindex(p.index).where(lambda x: x > 1800)
p["grade"] = b1.BldgGrade.reindex(p.index).astype("Int64").astype(str).replace("<NA>", None)
p["grade_band"] = pd.cut(b1.BldgGrade.reindex(p.index), [0, 6, 7, 8, 9, 99],
                         labels=["<=6", "7", "8", "9", ">=10"]).astype(str)
p["cond"] = b1.Condition.reindex(p.index).astype("Int64").astype(str).replace("<NA>", None)
p["stories"] = b1.Stories.reindex(p.index).astype(str)
p["view"] = (pc[VIEW].apply(pd.to_numeric, errors="coerce").fillna(0) > 0).any(axis=1)
p["waterfront"] = pc.WfntLocation.fillna("0").ne("0")
loc = pd.read_parquet(FR / "locations.parquet").dropna(subset=["pid"]).drop_duplicates("pid").set_index("pid")
p["lat"] = loc.lat.reindex(p.index)
p["lon"] = loc.lon.reindex(p.index)
for k in (7, 8, 9):
    p[f"h{k}"] = [h3.latlng_to_cell(a, o, k) if np.isfinite(a) else None for a, o in zip(p.lat, p.lon)]
p = p[p.L.notna()].reset_index(drop=True)
p.to_parquet(FR / "parcels.parquet", index=False)
print(len(p), "parcels; located", round(p.lat.notna().mean(), 4))
print(p.grp.value_counts().to_dict())

# ---------------------------------------------------------------- sales
s = pd.read_parquet(FR / "sales_raw.parquet") if (FR / "sales_raw.parquet").exists() else extract(
    "Real_Property_Sales.zip", "EXTR_RPSale.csv",
    ["ExciseTaxNbr", "Major", "Minor", "DocumentDate", "SalePrice", "PropertyType", "PrincipalUse",
     "SaleInstrument", "SaleReason", "PropertyClass", "SaleWarning"])
s = s.apply(lambda c: c.str.strip())
s["pid"] = pid(s)
s["sale_date"] = pd.to_datetime(s.DocumentDate, errors="coerce")
s["price"] = pd.to_numeric(s.SalePrice, errors="coerce")
s = s[(s.sale_date >= "2014-01-01") & s.PrincipalUse.isin(["6", "2"])].copy()
warn = s.SaleWarning.fillna("").str.split()
s["f_single"] = ~s.ExciseTaxNbr.duplicated(keep=False)
s["f_valid"] = ((s.price > 0) & s.SaleInstrument.isin(["2", "3", "4", "5"]) & (s.SaleReason == "1")
                & warn.map(lambda w: set(w) <= {"26"}))
yr = s.sale_date.dt.year
pp = p.set_index("pid")
yb = pp.yr_built.reindex(s.pid).to_numpy(); yrn = pp.yr_reno.reindex(s.pid).to_numpy()
built_now = ~pp.grp.reindex(s.pid).fillna("").str.startswith("Vacant").to_numpy()
s["new_bldg"] = (warn.map(lambda w: "26" in w).to_numpy()
                 | s.PropertyType.isin(["2", "10"]).to_numpy()
                 | (yb >= yr.to_numpy() - 0) | (yrn >= yr.to_numpy())
                 | (s.PropertyType.isin(["1"]).to_numpy() & built_now))
s["prop_type"] = s.PropertyType; s["prop_class"] = s.PropertyClass; s["warning"] = s.SaleWarning
s = s[["pid", "sale_date", "price", "f_valid", "f_single", "new_bldg", "prop_type", "prop_class", "warning"]]
s.to_parquet(FR / "sales.parquet", index=False)
print(len(s), "residential transfers since 2014;",
      s[["f_valid", "f_single", "new_bldg"]].mean().round(3).to_dict())

# ---------------------------------------------------------------- vintages
vh[["pid", "tax_yr", "L", "I", "L_reval", "I_reval", "reval_date", "last_reason"]].to_parquet(
    FR / "vintages.parquet", index=False)
print("done")
