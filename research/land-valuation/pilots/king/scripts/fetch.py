"""Download King County Assessor data extracts (public, aqua.kingcounty.gov/extranet/assessor/).

usage: python fetch.py <raw_dir>
Files: Real Property Sales (EXTR_RPSale), Parcel (EXTR_Parcel), Residential Building (EXTR_ResBldg),
Value History (EXTR_ValueHistory_V), Lookup (EXTR_LookUp).
The zips are kept as downloaded; prep.py reads only the columns it needs and never the
buyer/seller name columns of the sales file.
"""
import sys
import time
from pathlib import Path

import requests

BASE = "https://aqua.kingcounty.gov/extranet/assessor/"
FILES = ["Lookup.zip", "Parcel.zip", "Residential Building.zip",
         "Real Property Sales.zip", "Value History.zip"]
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
for f in FILES:
    p = out / f.replace(" ", "_")
    for i in range(4):
        try:
            with requests.get(BASE + f, stream=True, timeout=600) as r:
                r.raise_for_status()
                with open(p, "wb") as w:
                    for ch in r.iter_content(1 << 20):
                        w.write(ch)
            print(f, p.stat().st_size, flush=True)
            break
        except Exception as e:  # noqa: BLE001
            print("retry", f, e, flush=True); time.sleep(10 * (i + 1))
