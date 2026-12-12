# Phase 2: State law matrix for property assessment

Part of the internal research project *The State of Land Valuation in the USA*.
Status: **first pass, December 2026.** Internal working document. Not legal advice.

`state_law_matrix.csv` has one row for each of the 50 states and DC. Each row records what assessors are
**legally required** to do, with citations, and it focuses on the rules that shape **land** values.

## How to read a cell

Each claim carries a tag:

| tag | meaning |
|---|---|
| `[V]` | Confirmed this session against statute or regulation text, or an official agency page (court, legislature, revenue department). |
| `[S]` | Confirmed this session from a secondary source (county page, news, Lincoln Institute or Tax Foundation summary, ballot guide). |
| `[U]` | The researcher's background knowledge, **not verified this session**. Treat it as a lead, not a citation. |
| `[gap]` | Not found. The cell is blank on purpose rather than guessed. |

Section numbers in a `[U]` claim are where we *expect* the rule to be. Pull the primary text before quoting one.

## Method and constraints

1. **Network.** This session could not fetch pages directly. The proxy blocked `lincolninst.edu`,
   `apps.lincolninst.edu`, `statutes.capitol.texas.gov`, `static.legmt.gov` and other hosts. All verification went
   through web-search excerpts of the statute pages, agency guidance and court opinions listed in `sources`.
   Lincoln Institute's *Significant Features of the Property Tax* tables were the intended backbone but could not be
   read. **Allowing `lincolninst.edu` / `apps.lincolninst.edu` and re-running would close many gaps quickly.**
2. **Priority order.** The 32 states with CivicMapper parcel data (`priority=yes`) got targeted checks, roughly
   60 searches in all, on the items that matter most for land: separate land valuation, land-valuation methods,
   caps, reassessment cycle, ratio standards, split-rate authority and recent changes from 2024 to 2026.
   The other 18 states and DC (`priority=no`) are mostly `[U]` with `low` confidence and need a dedicated pass.
3. **No invented citations.** Where a section number could not be tied to a source, the rule is described and
   tagged `[U]`, or the cell says `[gap]`. Conflicts between sources are noted in the cell (for example SC's
   "every fifth year" text against its "quadrennial" caption, and VA cycle lengths).
4. **Reproducibility.** The CSV is generated from `scripts/rows_priority.py` and `scripts/rows_other.py` by
   `python3 scripts/build.py`. Edit the row files and rebuild. You can also edit the CSV directly, but then the
   scripts go stale.

## Columns

| column | definition |
|---|---|
| `state`, `state_name`, `priority` | USPS code, name, and whether CivicMapper holds parcel data for the state (`yes`/`no`). |
| `assessment_standard` | What value is assessed (market, fractional, acquisition-based, classified %) and the cite. |
| `uniform_level` | Whether a single assessment level is required across a jurisdiction, or fractional and varying levels are lawful. |
| `classification` | Whether assessment ratios or tax rates differ by property class. |
| `reassessment_cycle` | Required revaluation or inspection frequency. |
| `assessment_caps` | Limits on the growth of *assessed or taxable value* for individual parcels. Levy and rate limits are noted only for contrast. |
| `land_valued_separately` | Whether law requires land and improvements to be valued or reported separately on the roll. |
| `land_valuation_guidance` | Statutory or regulatory rules on *how* land is valued: land schedules, land orders, maps, zoning limits, formulas. |
| `current_use_ag` | Preferential use-value assessment for farm or forest land. |
| `sales_price_disclosure` | Whether sale prices are public (full disclosure vs non-disclosure). |
| `state_oversight` | The state agency, its ratio studies, equalization, sanctions and published studies. |
| `ratio_standards` | Numeric legal or regulatory standards for level, COD or PRD. |
| `split_rate_or_lvt` | Whether local split-rate or land value taxation is authorized. |
| `assessor_selection` | Elected vs appointed assessors, and the unit that assesses (county, municipality, appraisal district, state). |
| `confidence` | `high`/`medium`/`low` for the row, then `|` and notes. |
| `sources` | URLs used, separated by semicolons. |

## Cross-state patterns that matter for land valuation

**1. Separate land values are often required, and sometimes built into the formula.**
- *The statute or roll requires a separate land figure:* NY (RPTL 502(3): land column plus total, and only the
  total can be reviewed in court), TX (Tax Code 25.02(a); AG Op. GA-0790), OR (ORS 308.215; *Nepom*), WA
  (RCW 84.40.030), OH (ORC 5713.03), CA (R&T 607 "separately assessed"; base-year values allocated between land and
  improvements), NC (G.S. 105-317 separate appraisal of land and structures).
- *Land is its own legal category:* NV values land at full cash value and improvements at replacement cost less
  1.5%/yr (NRS 361.227). **In Nevada land carries all of the market signal, so assessed land value there is
  close to a residual market measure.** LA makes land its own constitutional class at 10%.
- *Land-value procedures are mandated:* NC (county schedules of values adopted by commissioners and appealable to
  the Property Tax Commission), IN (county land orders reviewed by the DLGF, IC 6-1.1-4-13.6), MI (STC land value
  maps and documented land values audited under AMAR, MCL 211.10g), OR (OAR 150-308-0310 separate land and improvement
  adjustment by market area). These states are the best candidates for comparing land values across jurisdictions.
- Not verified for most other states. Many likely record land separately in practice (assessment cards, CAMA)
  without a statutory requirement.

**2. Caps distort land values over time, and the size depends on where the cap applies.**
- *The cap applies to the parcel's whole taxable value, and the base resets on sale:* CA Prop 13 (2%), MI Proposal A
  (lesser of 5% or CPI), FL Save Our Homes (3% or CPI; 10% for non-homestead), NM (3% residential), AZ LPV (5%, no reset).
  In these states the taxable or assessed land value for long-held parcels falls well below market, and
  `current_full_land_value` in a parquet may be capped or acquisition-based. Use the market or "just" value field
  where one exists.
- *The cap applies to the appraised value of homesteads, and the market value is still recorded:* TX (10% homestead;
  20% non-homestead circuit breaker through 2026), OK (3% homestead and ag, 5% other; SQ 847 on the Nov 2026 ballot),
  SC (15% per reassessment until transfer), OR (MAV 3%, no reset on sale), MD (10% homestead credit), GA (CPI floating
  homestead exemption from HB 581, with many local opt-outs), DC (10%), AR (Amendment 79).
- *The cap applies to the tax bill, not the value:* NV (3%/8% abatement), IN (1/2/3% tax caps), AL ("Lid Bill").
  Appraisals still track market.
- Caps limit *total* parcel value. Because improvements depreciate, a capped total pushes the *land share* toward the
  residual. In CA the allocation is fixed at the base year, so stale land/improvement splits are the norm.

**3. Fractional and non-uniform levels.** NY is the extreme case. Each of roughly 980 cities and towns picks its own
uniform percentage, and ORPTS equalization rates convert to market. PA counties use predetermined ratios on old base
years, with no required reassessment cycle. IL outside Cook targets 33.33%, with state and township multipliers.
CT is fixed at 70%. NJ allows 20-100% but every county is at 100%. Classified states (AL, AZ, CO, IA, KS, LA, MS,
MT, SC, TN, WY, plus MO, ND and others) need dividing by class ratios before comparison. The value-basis audit in
`../value-basis-audit/` already handles several of these.

**4. Reassessment requirements range from none to annual.** Annual: WA, FL, KY (with 4-year inspection), MI,
MN, OR, UT, DC and others. Fixed cycles: TX at least every 3 years, CO every 2, MO every 2, RI 3-year update and
9-year full revaluation, MD triennial, CT 5, MA 5-year certification, WI full value once in 5, NV 5 with annual factoring,
OH 6 plus a 3-year update, TN 4-6, NC up to 8. None: PA, DE (until recent court-driven reassessments), and NY.

**5. Non-disclosure limits ratio studies, and so limits external checks on land value.** Non-disclosure states
are commonly listed as AK, ID, KS, LA (disputed), MS, MO (county exceptions), MT, NM (disputed), ND, TX, UT and WY.
**TX and UT are in our priority set.** Their state ratio studies (TX Comptroller PVS; Utah Tax Commission) rely on
voluntarily reported or confidential data that we cannot reproduce, so independent sales-based checks of land
values are hard there. MO and NM disclosure varies or is contested.

**6. Ratio standards with real teeth.** Numeric standards verified this session: IN (50 IAC 27: median 0.90-1.10,
COD 15/20, PRD 0.98-1.03), UT (R884-24P-27: residential within 5% of the legal level, COD 15/20 urban), NV (median
32-36% of taxable), NC (0.85/1.15 triggers early reappraisal), NJ (Chapter 123 ±15%; N.J.A.C. 18:12A-1.14 85% / COD 15),
MA (median 0.90-1.10, COD about 10), MN (90-105% by board practice), WI (10% per major class), NE (ag 69-75%;
residential 92-100%), ME (70% minimum ratio, quality rating 20), VT (COD >20 triggers reappraisal; CLA trigger
repealed 2023), NH (90-110%, COD 20; dated), MO (IAAO 90-110% applied by the STC). None of these test **land
values** directly. All are tests on total value.

**7. Split-rate / LVT authority is rare.**
- PA: third-class cities, boroughs, Scranton, and school districts coterminous with third-class cities. Roughly 16-20
  municipalities use it.
- VA: Code 58.1-3221.1 covers the Cities of Fairfax, Poquoson, Richmond and Roanoke. HB 1561 (2025), which would have
  extended it statewide, died in committee.
- CT: LVT pilot in up to 3 municipalities under CGS 12-63h.
- HI: county land and building rates (`[U]`).
- Proposals that have not been enacted: Detroit (MI enabling bills stalled) and MD (SB 457/HB 78, 2026).

## Biggest open gaps

1. **Lincoln Institute tables not read** because of the network block. They would verify the `[U]` items for
   classification, limits, residential ratios, ratio-study practice and preferential assessment in all 51 jurisdictions.
2. **Non-priority states (18 + DC)** are almost entirely `[U]`, `low` confidence.
3. **`land_valued_separately` and `land_valuation_guidance`** are unverified for IL, PA, MN, NJ, CT, RI, MA, VA, MD,
   CO, NM, GA, TN, SC, UT, KY, MO, AZ and FL (partial). This is the column that matters most for the project.
4. **Numeric ratio standards** are missing for NY (20 NYCRR 8201), TX (PVS margin), CA (the 95% R&T 75.60 test),
   FL (the 90% roll-approval figure), IL, OH, MI, GA, OR, WA, CO, AZ, LA (LAC 61:V), TN and KY.
5. **Moving targets from 2025-2026 to re-check:** the TX 23.231 circuit breaker after 2026 and the annual-reappraisal
   bill (HB 2786); the OK SQ 847 result (Nov 2026 ballot); CO assessment rates for 2026 onward; the GA HB 581
   opt-out status after HB 92; MO assessment-cap proposals; MD split-rate bills; the Detroit LVT; the CT pilot
   expansion; VT Act 68 implementation; DE's new reassessment cycle; WY 2025 changes.
6. **Disclosure law cites** (statute numbers for transfer declarations and confidentiality) are mostly `[U]`.
7. **Internal conflicts flagged:** SC 12-43-217 (5-year text vs "quadrennial" caption); VA county cycle length
   (current code vs Extension publication); AL reassessment frequency; MA certification (5-year in statute vs
   "triennial" on one city page).

## Sources

Per-row URLs are in the `sources` column. Main families:
- legislature statute sites (ncleg.gov, nysenate.gov, codes.ohio.gov, apps.leg.wa.gov, law.lis.virginia.gov,
  rilegislature.gov, le.utah.gov, nebraskalegislature.gov, legislature.maine.gov, legislature.vermont.gov, flsenate.gov),
  plus Justia, FindLaw and public.law mirrors
- revenue agencies (NY ORPTS, TX Comptroller, IN DLGF, MI STC, MN DOR, WI DOR, MA DLS, NJ Division of Taxation,
  GA DOR, TN Comptroller, NV Dept of Taxation, CA BOE, CO DOLA, MO STC, UT Tax Commission, AZ DOR)
- Lincoln Institute (search snippets only), Tax Foundation's reassessment table, Montana Legislature's 2025
  classification-by-state memo, Ballotpedia, and county and news pages for recent changes
