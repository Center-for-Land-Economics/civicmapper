"""Fetch Rochester's final assessment rolls (default 2021-2025; usage: <out_dir> [first_year] [last_year]) from New York State's
"Property Assessment Data from Local Assessment Rolls" (data.ny.gov, 7vem-aaz7).

Usage: python fetch_state_rolls.py <out_dir>

Only value and parcel-shape columns are requested; owner and mailing fields are
not. Rochester is SWIS 261400.
"""
import sys
from pathlib import Path

import requests

OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
URL = "https://data.ny.gov/resource/7vem-aaz7.csv"
COLS = ("roll_year,swis_code,print_key_code,property_class,roll_section,front,depth,"
        "assessment_land,assessment_total,full_market_value")
Y0, Y1 = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (2021, 2025)
for y in range(Y0, Y1 + 1):
    r = requests.get(URL, params={"$select": COLS, "$limit": 100000,
                                  "$where": f"swis_code like '2614%' AND roll_year='{y}'"},
                     timeout=300)
    r.raise_for_status()
    (OUT / f"roc_{y}.csv").write_bytes(r.content)
    print(y, r.content.count(b"\n") - 1, "parcels")
