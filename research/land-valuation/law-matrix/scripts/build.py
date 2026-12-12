import csv, sys
import os
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rows_priority import P
from rows_other import O

COLS = ["state", "state_name", "priority", "assessment_standard", "uniform_level", "classification",
        "reassessment_cycle", "assessment_caps", "land_valued_separately", "land_valuation_guidance",
        "current_use_ag", "sales_price_disclosure", "state_oversight", "ratio_standards",
        "split_rate_or_lvt", "assessor_selection", "confidence", "sources"]

rows = sorted(P + O, key=lambda r: r["state"])
def level(r):
    c = r["confidence"].strip()
    if c.startswith("high"):
        return "high"
    if c.startswith("medium"):
        return "medium"
    return "low"
for r in rows:
    r["confidence"] = level(r) + " | " + r["confidence"]
assert len(rows) == 51, len(rows)
assert len({r["state"] for r in rows}) == 51
for r in rows:
    missing = set(COLS) - set(r)
    extra = set(r) - set(COLS)
    assert not missing and not extra, (r["state"], missing, extra)
out = os.path.join(HERE, "..", "state_law_matrix.csv")
with open(out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=COLS, quoting=csv.QUOTE_MINIMAL)
    w.writeheader()
    for r in rows:
        w.writerow({k: " ".join(str(r[k]).split()) for k in COLS})
print("wrote", len(rows))
