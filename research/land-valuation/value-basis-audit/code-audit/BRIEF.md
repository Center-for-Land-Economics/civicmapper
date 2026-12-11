# Value-basis audit — code pass (shared brief)

Context: CivicMapper (repo at /home/user/civicmapper) turns US assessor/appraisal-district rolls into
canonical GeoParquets. Canonical value columns: `current_full_land_value` (alias REALLANDVA),
`improvement_value` (REALIMPROV), `full_market_value` (TLLDIMPROV). Despite the names, we do NOT
know that every source actually feeds *full market value* into them. A research project
("State of Land Valuation in the USA") will compare land values across jurisdictions, so we must
know, per assessment source, exactly what number lands in those columns.

Source list: data/jurisidictions/county_registry.py (COUNTIES; each Source has a `frame=` or
`rows=` pointing at the ETL module). ETLs: data/jurisidictions/run_*.py, *_county.py, tx_*.py,
pacs_city.py, tad_city.py, legacy_frames.py, *.ipynb. Shared helpers: data/parcel_calculations.py.
Docs: docs/add-city-playbook.md, docs/county-primitive.md. Raw data is NOT local; judge from code,
comments, docstrings, field names and URLs. You may use general knowledge of each state's
assessment law to interpret field names (e.g. NY "full market value" vs "assessed", NJ MOD-IV
"net value", OH 35% assessed, IL 10% assessed level, MI SEV/taxable, CA Prop 13, OR RMV vs MAV,
TX market vs appraised (homestead cap) vs ag productivity value) — but mark such inferences as
inference, separate from what the code shows.

READ-ONLY: do not edit the repo, do not commit, do not download raw data.

For EACH assessment source in your group, write one JSON object (JSON Lines) to
/tmp/claude-0/s/939375409029/scratchpad/audit/code/<group>.jsonl with keys:
- source_key: registry Source.key (or ETL name if not in registry)
- assessing_body, state, county_fips (if known)
- parquets: list of parquets-dev files it feeds (e.g. "dallas-tx-parcels.parquet", "dfw" bake)
- etl_files: list of repo-relative paths (with key line numbers)
- raw_dataset: name/URL of raw source; valuation_year / tax_year as coded
- land_raw_field, improvement_raw_field, total_raw_field: the raw column(s) mapped to the canonical
  columns, with any formula
- value_basis: one of
    "market"            – full/just/actual market value as the assessor states it, uncapped
    "market_capped"     – a capped/limited appraised value (e.g. TX homestead appraised, CA Prop 13
                          base-year, OR maximum assessed, MI taxable, NM capped)
    "fractional"        – statutory assessed value = ratio × market, NOT grossed up
    "grossed_up"        – fractional/assessed value the ETL divides by a ratio to restore market
    "taxable"           – net of exemptions
    "mixed"             – differs by class/parcel (explain)
    "unknown"
- gross_up_factor: number/formula if applied, else null
- value_basis_evidence: short quotes/line refs; mark "INFERENCE:" where based on state-law knowledge
- confidence: high / medium / low
- land_specific_transforms: anything altering land values: imputation, condo land allocation,
  smoothing (e.g. smooth_full_land_value), merges of accounts/units, land from total×share,
  ag/productivity land, zero/NaN handling, exempt parcels dropped or kept
- exemptions_handling: exempt parcels dropped / kept / flagged; are values gross or net of exemptions
- market_area_fields: neighborhood / market area / assessor-nbhd codes present in raw and whether
  kept in parquet (field names)
- building_fields: year built, building sqft, quality, condition etc. present in raw / kept
- sale_fields: any sale price/date fields present in raw / kept
- other_land_fields: front feet, depth, land unit/schedule codes, land sqft source
- notes: anything a land-value researcher must know (e.g. stale snapshot year, value not the
  assessor's but a CivicMapper derivation)

Be precise and cite line numbers. Do not guess silently: "unknown" is acceptable. When done, reply
with a SHORT summary (≤300 words): count of sources, the value_basis tally, and the 3–6 most
important surprises/risks. The JSONL file is the real deliverable.
