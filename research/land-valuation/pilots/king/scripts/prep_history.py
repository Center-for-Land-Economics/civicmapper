"""Reduce King County's value history extract to one value per parcel and tax year.

Usage: python prep_history.py <raw_dir> <out_dir> [first_tax_year]

EXTR_ValueHistory_V.csv has a row for every change to a parcel's values (revalue, new
construction, correction, segregation ...). Writes <out_dir>/value_history.parquet with,
for each parcel (pid = Major + Minor) and tax year from first_tax_year (default 2014):
the appraised land and improvement values as last changed, the date and reason of the
last change, and the reason and date of the annual revalue row where there is one.
Values for tax year Y are the assessor's values as of Jan 1 of Y-1.
"""
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pv

RAW, OUT = Path(sys.argv[1]), Path(sys.argv[2])
FIRST = int(sys.argv[3]) if len(sys.argv) > 3 else 2014
COLS = ["Major", "Minor", "TaxYr", "ApprLandVal", "ApprImpsVal", "ChangeDate", "Reason", "TaxStatus"]
types = {c: pa.string() for c in COLS}
parts = []
with zipfile.ZipFile(RAW / "Value_History.zip") as z, z.open("EXTR_ValueHistory_V.csv") as f:
    rd = pv.open_csv(f, read_options=pv.ReadOptions(block_size=64 << 20),
                     convert_options=pv.ConvertOptions(include_columns=COLS, column_types=types))
    for b in rd:
        t = pa.Table.from_batches([b])
        yr = pc.cast(t["TaxYr"], pa.int32(), safe=False)
        t = t.set_column(t.schema.get_field_index("TaxYr"), "TaxYr", yr).filter(pc.greater_equal(yr, FIRST))
        parts.append(t)
        print(sum(p.num_rows for p in parts), flush=True) if len(parts) % 10 == 0 else None
d = pa.concat_tables(parts).to_pandas()
d["pid"] = d.Major.str.strip().str.zfill(6) + d.Minor.str.strip().str.zfill(4)
d["L"] = pd.to_numeric(d.ApprLandVal, errors="coerce")
d["I"] = pd.to_numeric(d.ApprImpsVal, errors="coerce")
d["chg"] = pd.to_datetime(d.ChangeDate, errors="coerce")
d["Reason"] = d.Reason.str.strip()
d = d.sort_values(["pid", "TaxYr", "chg"], kind="stable")
last = d.drop_duplicates(["pid", "TaxYr"], keep="last")
rev = d[d.Reason == "REVALUE"].drop_duplicates(["pid", "TaxYr"], keep="last")
n_rows = d.groupby(["pid", "TaxYr"]).size().rename("n_changes")
out = (last.set_index(["pid", "TaxYr"])[["L", "I", "chg", "Reason", "TaxStatus"]]
       .rename(columns={"chg": "last_change", "Reason": "last_reason"})
       .join(rev.set_index(["pid", "TaxYr"])[["L", "I", "chg"]]
             .rename(columns={"L": "L_reval", "I": "I_reval", "chg": "reval_date"}))
       .join(n_rows).reset_index().rename(columns={"TaxYr": "tax_yr"}))
out.to_parquet(OUT / "value_history.parquet", index=False)
print(len(d), "rows;", len(out), "parcel-years")
print(out.groupby("tax_yr").agg(n=("pid", "size"), reval=("L_reval", lambda x: x.notna().mean())).to_string())
print(d.Reason.value_counts().head(20).to_string())
