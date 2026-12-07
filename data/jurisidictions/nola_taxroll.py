#!/usr/bin/env python3
"""
Parse the City of New Orleans real-estate tax-roll books into one row per tax bill.

The Orleans Parish Assessor publishes no bulk parcel values (its bulk route is a paid records
request). The City's Bureau of the Treasury does publish the certified roll it bills from, as
one PDF "tax roll book" per assessment district, at https://nola.gov/tax-rolls/ . Each book is
a mainframe report (TX510LACNO) with a real text layer, one record per tax bill:

    MUN DIST | ASST DIST | BOOK | KEY | NO | PARCEL ID | NAME / ADDRESS / LEGAL |
    LAND | IMPROVEMENTS | GROSS ASSESSMENT | HOMESTEAD EXEMPTION | TOTAL TAX |
    HOMESTEAD TAX AMOUNT | NET TAX | FEES

LAND, IMPROVEMENTS and GROSS ASSESSMENT are ASSESSED values (a fraction of market; see
run_neworleans.py for the Louisiana ratios). The tax bill number is the five left key columns
run together, e.g. 1|01|1|029|20 -> 101102920 (west-bank books carry a W: 39W910001).

Layout (letter landscape; pdfplumber un-rotates the page). The amount columns are
right-aligned, so each is identified by the x-position of its RIGHT edge:

    LAND 299.5 | IMPROVEMENTS 373.8 | GROSS 442.4 | HOMESTEAD EXEMPTION 509.2 |
    TOTAL TAX 583.2 | HOMESTEAD TAX AMOUNT 661.9 | NET TAX 732.5 | FEES 774.4

Two things this parser is careful about:

- A land value of $100,000 or more is wide enough to start left of x=270, inside the band the
  owner/legal text block also uses. Columns are therefore matched on the right edge and the
  comma-grouped number format only, never on where the number starts. (A parser that drops
  numbers starting left of x=270 silently loses every land value >= $100,000, which is the
  most valuable land in the city.)
- Every record is checked against the roll's own arithmetic: GROSS == LAND + IMPROVEMENTS.
  `parse_books` reports the count that fail and the caller aborts if it is not tiny.

Owner names and mailing addresses are on the roll but are NOT read into the output.

Requires pdfplumber (pip install pdfplumber).
"""
from __future__ import annotations

import re
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

DISTRICTS = ["1ST", "2ND", "37W", "38W", "39W", "4TH", "5TH", "6TH", "7TH"]
TAXROLL_BASE = "https://nola.gov/nola/media/Finance/Treasury"
# The 2026 books use descriptive file names (first-last tax bill number in the book). The
# naming is not stable year to year: re-check https://nola.gov/tax-rolls/ for a new year.
TAXROLL_2026 = {
    "1ST": "1st-District-101107910-105309108.PDF",
    "2ND": "2nd-District-201602543-208100321.PDF",
    "37W": "3rd-District-37W101623-37W516503.PDF",
    "38W": "3rd-District-38W106115-38W426316.PDF",
    "39W": "3rd-District-39W078123-39W948902.PDF",
    "4TH": "4th-District-411107020-412405401.PDF",
    "5TH": "5th-District-513012910-513908810.PDF",
    "6TH": "6th-District-614105204-615305309.PDF",
    "7TH": "7th-District-716103217-716532805.PDF",
}

# Right edge (x1) of each right-aligned amount column.
AMOUNT_ANCHORS = {
    "land": 299.5,
    "improvements": 373.8,
    "gross": 442.4,
    "exemption": 509.2,
    "total_tax": 583.2,
    "hs_tax": 661.9,
    "net_tax": 732.5,
    "fees": 774.4,
}
AMOUNT_TOL = 4.0            # max distance of a number's right edge from its column anchor
AMOUNT_MIN_X0 = 200.0       # nothing this far left is an amount (a 9-digit land value starts ~232)
KEYCOL_MAX_X0 = 100.0       # the five tax-bill key columns end here
PARCEL_X0 = (101.0, 158.0)  # PARCEL ID column band
HEADER_TOP = 180.0          # data rows start below the page header
# Roll amounts are comma-grouped ("655,290", "1,145.26"); a bare 4+ digit run is not an amount.
AMOUNT_RE = re.compile(r"^-?(\d{1,3}(,\d{3})+|\d{1,3})(\.\d{2})?$")
TAX_BILL_RE = re.compile(r"^\d{2}[\dW]\d{6}$")


def taxroll_url(dist: str) -> str:
    return f"{TAXROLL_BASE}/2026%20Tax%20Roll/{TAXROLL_2026[dist]}"


def _lines(page):
    """Group a page's words into visual lines (keyed by `top`), each sorted left to right."""
    lines: dict[float, list] = {}
    for w in page.extract_words(use_text_flow=False, keep_blank_chars=False):
        if w["top"] < HEADER_TOP:
            continue
        lines.setdefault(round(w["top"], 1), []).append(w)
    return [sorted(lines[k], key=lambda w: w["x0"]) for k in sorted(lines)]


def _amounts(line) -> dict:
    out = {}
    for w in line:
        if w["x0"] < AMOUNT_MIN_X0 or not AMOUNT_RE.match(w["text"]):
            continue
        col = min(AMOUNT_ANCHORS, key=lambda c: abs(AMOUNT_ANCHORS[c] - w["x1"]))
        if abs(AMOUNT_ANCHORS[col] - w["x1"]) <= AMOUNT_TOL:
            out[col] = float(w["text"].replace(",", ""))
    return out


def parse_book(path: str | Path, district: str) -> list[dict]:
    """One dict per tax bill in a district book."""
    import pdfplumber

    records, rec = [], None
    with pdfplumber.open(str(path)) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            for line in _lines(page):
                keys = [w for w in line if w["x0"] < KEYCOL_MAX_X0]
                keystr = "".join(w["text"] for w in keys)
                # A record starts on a line that prints all five key columns. Page-break
                # continuation lines reprint only the first three.
                starts = bool(keys) and min(w["x0"] for w in keys) < 35 and len(keystr) >= 8
                if starts:
                    if rec:
                        records.append(rec)
                    rec = {"tax_bill_number": keystr, "parcel_id": "", "district": district,
                           "page": pno}
                    rec.update(_amounts(line))
                if rec is None:
                    continue
                for w in line:
                    if PARCEL_X0[0] <= w["x0"] < PARCEL_X0[1]:
                        rec["parcel_id"] += w["text"]
                # amounts wrap to the next line in rare cases
                if not starts and "gross" not in rec:
                    rec.update(_amounts(line))
            page.flush_cache()  # keeps memory bounded on the 12,700-page 39W book
    if rec:
        records.append(rec)
    # drop the "Totals by ..." / "Grand Total" footer rows
    return [r for r in records if TAX_BILL_RE.match(r["tax_bill_number"])]


def _parse_job(job):
    path, dist = job
    return dist, parse_book(path, dist)


def parse_books(pdf_dir: Path, workers: int = 3, log=print) -> pd.DataFrame:
    """Parse the nine 2026 district books in `pdf_dir` (named 2026-<DIST>.pdf).

    Keep `workers` small: pdfplumber on the largest book needs a few GB per process.
    """
    jobs = sorted(((pdf_dir / f"2026-{d}.pdf", d) for d in DISTRICTS),
                  key=lambda j: -j[0].stat().st_size)
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_parse_job, j) for j in jobs]
        for fut in as_completed(futs):
            dist, recs = fut.result()
            log(f"  tax roll {dist}: {len(recs):,} tax bills")
            rows.extend(recs)
    df = pd.DataFrame(rows)
    for c in ("land", "improvements", "gross", "exemption", "total_tax", "hs_tax", "net_tax"):
        if c not in df:
            df[c] = float("nan")
    df = df.rename(columns={"land": "assessed_land", "improvements": "assessed_improvements",
                            "gross": "assessed_total", "exemption": "homestead_exemption"})
    df["roll_consistent"] = (
        df["assessed_total"].notna()
        & ((df["assessed_land"].fillna(0) + df["assessed_improvements"].fillna(0)
            - df["assessed_total"]).abs() < 0.5)
    )
    return df[["tax_bill_number", "parcel_id", "district", "page", "assessed_land",
               "assessed_improvements", "assessed_total", "homestead_exemption", "total_tax",
               "hs_tax", "net_tax", "roll_consistent"]]


if __name__ == "__main__":
    import sys

    d = Path(sys.argv[1])
    out = Path(sys.argv[2])
    df = parse_books(d, workers=int(sys.argv[3]) if len(sys.argv) > 3 else 3)
    df.to_parquet(out, index=False)
    print(f"{len(df):,} tax bills -> {out}")
    print("GROSS == LAND + IMPROVEMENTS on", f"{df['roll_consistent'].mean():.3%}")
