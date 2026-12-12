"""Build the Wake pilot frames from fetch.py output.

Usage: python prep.py <raw_dir> <out_dir>

Writes to <out_dir>:
  parcels.parquet     the suite's standard parcel frame, current roll (2024 values)
  sales.parquet       the suite's standard sales frame: the county's qualified sales,
                      Dec 2024 - Dec 2026 (after the 2024 valuation date)
  hist_sales.parquet  each parcel's last recorded sale on the final pre-reappraisal rolls
                      (Nov 2019 and Dec 2023): the sales the 2020 and 2024 values were
                      built from
  vintages.parquet    land, building and heated area per parcel on the three rolls
                      (2016, 2020 and 2024 reappraisal values)
"""
import sys
from pathlib import Path

import h3
import numpy as np
import pandas as pd
from python_calamine import CalamineWorkbook

RAW, OUT = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
ROLLS = {2024: "RealEstData12092026", 2020: "Real_Est_Data_Final_Dec2023",
         2016: "Real_Est_Data_Final_Nov2019"}
NUM = ["Assessed_Land_Value", "Assessed_Building_Value", "HEATED_AREA", "Year_Built",
       "Effective_year", "Deeded_Acreage", "Total_sale_Price", "Accrued_Assessed_Condition_Pct",
       "UNITS"]


def xlsx(name, sheet=0):
    """First (or named) sheet of a county workbook as strings, cached as parquet."""
    pq = RAW / f"{name}.parquet"
    if not pq.exists():
        wb = CalamineWorkbook.from_path(str(RAW / f"{name}.xlsx"))
        rows = wb.get_sheet_by_index(sheet).to_python()
        df = pd.DataFrame(rows[1:], columns=[str(c) for c in rows[0]]).astype(str)
        df.replace({"": None, "nan": None}).to_parquet(pq, index=False)
    return pd.read_parquet(pq)


def roll(year):
    r = xlsx(ROLLS[year])
    for c in NUM:
        r[c] = pd.to_numeric(r[c], errors="coerce")
    # REID-level values repeat on every card; descriptors come from card 01;
    # heated area is summed over cards
    heat = r.groupby("REAL_ESTATE_ID").HEATED_AREA.sum()
    r1 = r[r.CARD_NUMBER == "01"].drop_duplicates("REAL_ESTATE_ID").set_index("REAL_ESTATE_ID")
    r1["heated"] = heat
    return r1


def group(r):
    tu, st, lc, b = r.TYPE_AND_USE, r.DESIGN_STYLE, r.Land_classification, r.Assessed_Building_Value
    tu = tu.fillna(""); st = st.fillna("")
    g = pd.Series("Commercial", index=r.index)
    g[tu.isin(["07", "08", "09", "100", "67"])] = "Apartments"
    g[tu.isin(["02", "03", "04", "05"])] = "2-4 family"
    g[(tu == "72") | ((tu == "01") & st.isin(["M", "N"]))] = "Manufactured"
    g[(tu == "01") & ~st.isin(["C", "D", "M", "N"])] = "1-family"
    g[(tu == "01") & (st == "C")] = "Townhouse"
    g[(tu == "01") & (st == "D")] = "Condo"
    vac = (b.fillna(0) == 0) & (tu == "")
    g[vac & lc.isin(["R", "V"])] = "Vacant residential"
    g[vac & ~lc.isin(["R", "V"])] = "Vacant other"
    g[r.BILLING_CLASS == "3"] = "Exempt"
    g[(r.BILLING_CLASS == "6") & (g != "Condo")] = "Common area"
    g[r.BILLING_CLASS == "4"] = "Public utility"
    return g


cur = roll(2024)
cen = pd.read_parquet(RAW / "centroids.parquet").dropna(subset=["lat"])
cen = cen[cen.lat.between(35.4, 36.3) & cen.lon.between(-79.3, -78.1)]   # drop degenerate shapes
by_reid = cen.drop_duplicates("REID").set_index("REID")[["lat", "lon"]]
by_pin = cen.drop_duplicates("PIN_NUM").set_index("PIN_NUM")[["lat", "lon"]]
p = pd.DataFrame(index=cur.index)
p["pid"] = cur.index
p["pin"] = cur.Parcel_Identification.str.replace(r"^(\d{4})\.\d\d (\d\d) (\d{4}).*$", r"\1\2\3", regex=True)
p["grp"] = group(cur)
p["L"] = cur.Assessed_Land_Value
p["I"] = cur.Assessed_Building_Value
p["T"] = p.L + p.I
p["lot_sqft"] = cur.Deeded_Acreage.where(cur.Deeded_Acreage > 0) * 43560
p["zone"] = cur.Zoning.fillna(cur.Land_classification)
p["vcs"] = cur.VCS                                   # the county's valuation neighbourhood
p["city"] = cur.PHYSICAL_CITY
p["sqft"] = cur.heated.where(cur.heated > 0)
p["yr_built"] = cur.Year_Built.where(cur.Year_Built > 1700)
p["style"] = cur.DESIGN_STYLE
p["grade"] = cur.GRADE.str.strip()
p["grade_letter"] = p.grade.str.extract(r"^([A-Z]+)")[0]
p["stories"] = cur.Story_Height
p["cond"] = pd.cut(cur.Accrued_Assessed_Condition_Pct, [-1, 60, 70, 78, 85, 1000],
                   labels=["<=60", "61-70", "71-78", "79-85", ">85"]).astype(str)
p["units"] = cur.UNITS
ll = by_reid.reindex(p.pid)
ll2 = by_pin.reindex(p.pin)                           # condo units and leaseholds: host parcel
p["lat"] = ll.lat.to_numpy(); p["lon"] = ll.lon.to_numpy()
miss = p.lat.isna().to_numpy()
p.loc[miss, "lat"] = ll2.lat.to_numpy()[miss]; p.loc[miss, "lon"] = ll2.lon.to_numpy()[miss]
p["located_by"] = np.where(~miss, "REID", np.where(p.lat.notna(), "PIN host", "none"))
for k in (7, 8, 9):
    p[f"h{k}"] = [h3.latlng_to_cell(a, o, k) if np.isfinite(a) else None for a, o in zip(p.lat, p.lon)]
p = p.reset_index(drop=True)
p.to_parquet(OUT / "parcels.parquet", index=False)
print(len(p), "parcels;", p.located_by.value_counts().to_dict())
print(p.grp.value_counts().to_dict())

# qualified sales after the valuation date
q = xlsx("Qualified_Sales_Past_24Months")
for c in q.columns:
    if any(k in c for k in ["VALUE", "PRICE", "HEATED", "ACREAGE"]):
        q[c] = pd.to_numeric(q[c], errors="coerce")
q["sale_date"] = pd.to_datetime(q.SALE_DATE)
deed = q.SALE_DEED_BOOK + "-" + q.SALE_DEED_PAGE
s = pd.DataFrame({"pid": q.REID, "sale_date": q.sale_date, "price": q.SALE_PRICE,
                  "sale_type": q.SALE_TYPE, "deed": deed})
s["f_single"] = ~deed.duplicated(keep=False)
# the roll changed after the sale (building finished, added to, or revalued): the
# record no longer describes what sold
changed = ((q.TOTAL_HEATED_AREA_ATSALE.fillna(0) != q.TOTAL_HEATED_AREA_CURRENT.fillna(0))
           | (q.PARCEL_ASSD_VALUE_ATSALE != q.PARCEL_ASSD_VALUE_CURRENT))
s["roll_changed"] = changed.to_numpy()
cur_grp = p.set_index("pid").grp.reindex(s.pid).to_numpy()
land_sale_now_built = (q.SALE_TYPE == "Land").to_numpy() & ~pd.Series(cur_grp).fillna("").str.startswith("Vacant").to_numpy()
# an improved ("Package") sale of a parcel the roll still lists as vacant: a new house
# finished after the last listing date, not yet on the roll
built_not_listed = (q.SALE_TYPE == "Package").to_numpy() & pd.Series(cur_grp).fillna("").str.startswith("Vacant").to_numpy()
s["new_bldg"] = s.roll_changed | land_sale_now_built | built_not_listed
s["value_changed_after_sale"] = (q.PARCEL_ASSD_VALUE_ATSALE != q.PARCEL_ASSD_VALUE_CURRENT).to_numpy()
s["av_at_sale"] = q.PARCEL_ASSD_VALUE_ATSALE.to_numpy()
s.to_parquet(OUT / "sales.parquet", index=False)
print(len(s), "qualified sales", s[["f_single", "new_bldg"]].mean().round(3).to_dict())

# last recorded sale on the pre-reappraisal rolls, and values on all three rolls
hist, vint = [], []
for yr, r in [(2024, cur), (2020, roll(2020)), (2016, roll(2016))]:
    v = pd.DataFrame({"pid": r.index, "year": yr, "L": r.Assessed_Land_Value.to_numpy(),
                      "I": r.Assessed_Building_Value.to_numpy(), "heated": r.heated.to_numpy(),
                      "yr_built": r.Year_Built.to_numpy(), "tu": r.TYPE_AND_USE.to_numpy(),
                      "billing": r.BILLING_CLASS.to_numpy()})
    vint.append(v)
    if yr != 2024:
        h = pd.DataFrame({"pid": r.index, "roll": yr, "sale_date": pd.to_datetime(r.Total_Sale_Date),
                          "price": r.Total_sale_Price.to_numpy(), "flag": r.Disq_and_Qual_flag.to_numpy(),
                          "deed": (r.DEED_BOOK.fillna("") + "-" + r.DEED_PAGE.fillna("")).to_numpy()})
        hist.append(h[h.sale_date.notna() & (h.price > 0)])
pd.concat(vint).to_parquet(OUT / "vintages.parquet", index=False)
pd.concat(hist).to_parquet(OUT / "hist_sales.parquet", index=False)
print("done")
