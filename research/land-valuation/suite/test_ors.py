"""Check ors.py against the worked VEI example in the IAAO Standard on Ratio
Studies exposure draft (September 2025), section 8.2.1.2: Table 1 data (54
sales; AV, sale price in iaao_ed1_table1.csv) -> Table 4 and VEI 50.12%,
significance 17.51%. Run: python test_ors.py"""
from pathlib import Path
import numpy as np
import ors

d = np.loadtxt(Path(__file__).with_name("iaao_ed1_table1.csv"), delimiter=",")
out = ors.vei(d[:, 1], d[:, 0], method="iaao_ed1")
table4 = [(14, 0.728, 0.643, 0.848), (13, 0.862, 0.787, 1.041),
          (14, 0.755, 0.594, 1.000), (13, 1.163, 1.000, 1.248)]
for st, (n, m, lo, hi) in zip(out["strata"], table4):
    assert st["n"] == n and round(st["median"], 3) == m, st
    assert round(float(st["ci_low"]), 3) == lo and round(float(st["ci_high"]), 3) == hi, st
assert round(out["median"], 3) == 0.868
# ED1 computes from medians rounded to 3 places: 100 * (1.163 - 0.728) / 0.868 = 50.12
assert abs(out["VEI"] - 50.12) < 0.1 and abs(out["VEI_significance"] - 17.51) < 0.1, out
assert out["conclusion"] == "Progressivity"
print("ors.py reproduces IAAO ED1 Table 4:", round(out["VEI"], 2), round(out["VEI_significance"], 2))
