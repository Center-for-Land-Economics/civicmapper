"""Non-priority rows (18 states + DC). Mostly background knowledge [U]; only a few items verified.
Cites are given only where the researcher is reasonably sure; otherwise blank + [gap]."""

O = []

def row(**k):
    O.append(k)

U_NOTE = "Not researched against primary sources this session (lower priority); facts are background knowledge [U] to be verified."

def simple(state, name, **k):
    base = dict(state=state, state_name=name, priority="no",
                assessment_standard="", uniform_level="", classification="", reassessment_cycle="",
                assessment_caps="", land_valued_separately="Not verified [gap].", land_valuation_guidance="Not retrieved [gap].",
                current_use_ag="", sales_price_disclosure="", state_oversight="", ratio_standards="Not retrieved [gap].",
                split_rate_or_lvt="None known [U].", assessor_selection="", confidence="low. " + U_NOTE, sources="")
    base.update(k)
    O.append(base)

simple("AL", "Alabama",
 assessment_standard="Classified percentages of market value: Class I utilities 30%, Class II (most commercial) 20%, Class III (residential, ag, forest, historic) 10% [U].",
 uniform_level="Within class [U].", classification="Yes [S Montana Legislature list].",
 reassessment_cycle="Sources conflict (annual reappraisal program vs 'at least every 3 years' in Tax Foundation table) [gap].",
 assessment_caps="'Lid Bill' limits tax as % of value by class (Amendment 373) [U].",
 current_use_ag="Yes, current use for ag/forest [U].", sales_price_disclosure="Deed tax lets price be inferred [U].",
 state_oversight="Alabama Dept of Revenue Property Tax Division [U].",
 assessor_selection="Elected county tax assessors / revenue commissioners [U].",
 sources="https://archive.legmt.gov/content/Committees/Interim/2025-2026/RIC/Meetings/November_12_13_2025/property-classification-by-state.pdf; https://taxfoundation.org/research/all/state/state-provisions-property-reassessment/")

simple("AK", "Alaska",
 assessment_standard="Full and true value [U].", uniform_level="Yes [U].", classification="No [U].",
 reassessment_cycle="Annual [S Tax Foundation].", assessment_caps="None statewide [U].",
 current_use_ag="Farm use assessment available [U].", sales_price_disclosure="NON-DISCLOSURE [S].",
 state_oversight="State Assessor (Dept of Commerce, Community & Economic Development) determines full value for school funding [U].",
 assessor_selection="Boroughs and cities assess; no tax in unorganized borough [U].",
 sources="https://taxfoundation.org/research/all/state/state-provisions-property-reassessment/; https://www.redfin.com/blog/non-disclosure-states/")

simple("AR", "Arkansas",
 assessment_standard="20% of market value [U].", uniform_level="Yes [U].", classification="No ratio classes [U].",
 reassessment_cycle="Countywide reappraisal on 3- or 5-year cycle depending on county growth [U].",
 assessment_caps="Amendment 79: homestead assessed value growth <=5%/yr, other real property <=10%/yr [U].",
 current_use_ag="Yes, ag/timber use value [U].", sales_price_disclosure="Real estate transfer tax [U].",
 state_oversight="Assessment Coordination Division ratio studies [U].",
 assessor_selection="Elected county assessors [U].")

simple("DE", "Delaware",
 assessment_standard="County assessment; values were decades stale (base years 1974-1987) until court-driven countywide reassessments effective 2024-2025 [U].",
 uniform_level="[gap]", classification="No [U].",
 reassessment_cycle="Post-2022 law requires periodic reassessment (reported 5-year cycle) [U - verify].",
 assessment_caps="None [U].", current_use_ag="Yes, farmland assessment [U].",
 sales_price_disclosure="Realty transfer tax [U].", state_oversight="Minimal state oversight [U].",
 assessor_selection="Three counties (New Castle, Kent, Sussex) assess [U].")

simple("DC", "District of Columbia",
 assessment_standard="100% of estimated market value, annual [U].", uniform_level="Yes [U].",
 classification="Yes, rate classes incl. higher rates for vacant (Class 3) and blighted (Class 4) property [U].",
 reassessment_cycle="Annual [U].", assessment_caps="Owner-occupied homestead assessment growth capped at 10%/yr [U].",
 land_valued_separately="Notices list land and improvement values separately [U].",
 current_use_ag="n/a.", sales_price_disclosure="Full: recordation/transfer taxes [U].",
 state_oversight="Office of Tax and Revenue (Real Property Tax Administration) is the assessor [U].",
 split_rate_or_lvt="Not authorized; vacant/blighted rate classes act as a land-use penalty [U].",
 assessor_selection="Single district assessor (OTR) [U].")

simple("HI", "Hawaii",
 assessment_standard="Market value; property tax is a county power (Haw. Const. art. VIII s.3) [U].",
 uniform_level="Yes within county [U].", classification="Yes, counties tax by use class [U].",
 reassessment_cycle="Annual (set locally) [S Tax Foundation: local].", assessment_caps="Some counties cap homeowner assessment growth [U].",
 land_valued_separately="Counties value land and buildings separately [U].",
 current_use_ag="Yes, ag dedication programs [U].", sales_price_disclosure="Conveyance tax; disclosure [U].",
 state_oversight="Minimal; counties self-administer [U].",
 split_rate_or_lvt="Historical statewide graded land/building tax (1960s-70s) and counties may set separate land and building rates [U - verify].",
 assessor_selection="County real property assessment divisions (4 counties) [U].")

simple("ID", "Idaho",
 assessment_standard="Market value [U].", uniform_level="Yes [U].", classification="No ratio classes; homeowner's exemption [U].",
 reassessment_cycle="Annual valuation; all property appraised at least every 5 years [U].",
 assessment_caps="None on value [U].", current_use_ag="Yes, ag land at productivity value [U].",
 sales_price_disclosure="NON-DISCLOSURE [S].", state_oversight="Idaho State Tax Commission ratio studies [U].",
 assessor_selection="Elected county assessors [U].",
 sources="https://www.redfin.com/blog/non-disclosure-states/")

simple("IA", "Iowa",
 assessment_standard="100% market value, then class-based 'rollback' percentages set annually [U].",
 uniform_level="Within class [U].", classification="Yes, via rollbacks (Iowa listed among classification states) [S].",
 reassessment_cycle="Biennial reassessment (odd years) [U].", assessment_caps="Rollback limits class value growth statewide [U].",
 current_use_ag="Yes, ag land at productivity value [U].", sales_price_disclosure="Declaration of value filed with deeds [U].",
 state_oversight="Iowa Dept of Revenue biennial equalization orders [U].",
 assessor_selection="County and city assessors appointed by conference boards [U].",
 sources="https://archive.legmt.gov/content/Committees/Interim/2025-2026/RIC/Meetings/November_12_13_2025/property-classification-by-state.pdf")

simple("KS", "Kansas",
 assessment_standard="Classified: residential 11.5%, commercial 25%, ag land 30% of use value [U].",
 uniform_level="Within class [U].", classification="Yes [S].", reassessment_cycle="Annual [U].",
 assessment_caps="None on value [U].", current_use_ag="Yes, use value [U].",
 sales_price_disclosure="NON-DISCLOSURE (sales validation questionnaire confidential) [S/U].",
 state_oversight="Property Valuation Division, Kansas Dept of Revenue (ratio studies, compliance) [U].",
 assessor_selection="County appraisers (appointed, certified) [U].",
 sources="https://archive.legmt.gov/content/Committees/Interim/2025-2026/RIC/Meetings/November_12_13_2025/property-classification-by-state.pdf; https://www.redfin.com/blog/non-disclosure-states/")

simple("ME", "Maine",
 assessment_standard="Just value [U].", uniform_level="Municipal ratios vary; state valuation equalizes [U].",
 classification="No [U].", reassessment_cycle="No fixed cycle; minimum assessing standards [V].",
 assessment_caps="None [U].", current_use_ag="Yes: Tree Growth, Farmland, Open Space programs [U].",
 sales_price_disclosure="Real estate transfer tax declaration [U].",
 state_oversight="Maine Revenue Services, Property Tax Division: annual state valuation [S].",
 ratio_standards="36 M.R.S. 327: minimum assessment ratio 70%; maximum assessment quality rating 20 [V].",
 assessor_selection="Municipal assessors/selectmen; Unorganized Territory by state [U].",
 confidence="low-medium. Ratio standard verified; rest " + U_NOTE,
 sources="https://legislature.maine.gov/statutes/36/title36sec327.html")

simple("MS", "Mississippi",
 assessment_standard="Classified: Class I (owner-occupied residential) 10%, Class II (other real) 15% of true value [U].",
 uniform_level="Within class [U].", classification="Yes [S].", reassessment_cycle="[gap]",
 assessment_caps="None [U].", current_use_ag="Yes, ag use value [U].", sales_price_disclosure="NON-DISCLOSURE [S].",
 state_oversight="Dept of Revenue Property Tax Division [U].", assessor_selection="Elected county tax assessors [U].",
 sources="https://archive.legmt.gov/content/Committees/Interim/2025-2026/RIC/Meetings/November_12_13_2025/property-classification-by-state.pdf; https://www.redfin.com/blog/non-disclosure-states/")

simple("MT", "Montana",
 assessment_standard="Market value with class-based tax rates; residential rates restructured in 2025 [U].",
 uniform_level="Within class [U].", classification="Yes [S].", reassessment_cycle="Two-year reappraisal cycle [U].",
 assessment_caps="None currently [U].", current_use_ag="Yes, ag productivity value [U].",
 sales_price_disclosure="NON-DISCLOSURE: realty transfer certificate confidential [S/U].",
 state_oversight="Montana Dept of Revenue is the assessor (state-run) [U].",
 assessor_selection="State Department of Revenue [U].",
 sources="https://archive.legmt.gov/content/Committees/Interim/2025-2026/RIC/Meetings/September_8_2025/property-class-overview.pdf; https://www.redfin.com/blog/non-disclosure-states/")

simple("NE", "Nebraska",
 assessment_standard="Actual value (100%); agricultural/horticultural land at 75% of actual value [U].",
 uniform_level="Yes, enforced by TERC [V].", classification="Ag land ratio only [U].", reassessment_cycle="Annual [U].",
 assessment_caps="None on value [U].", current_use_ag="Yes, special valuation for qualifying ag land [V mention].",
 sales_price_disclosure="Real estate transfer statement (Form 521) [U].",
 state_oversight="Property Assessment Division (Dept of Revenue) ratio studies; Tax Equalization and Review Commission orders adjustments [V].",
 ratio_standards="Neb. Rev. Stat. 77-5023: ag land 69-75% of actual value, adjustments to midpoint; TERC uses 92-100% for residential and commercial [V].",
 assessor_selection="County assessors (elected; some appointed) [U].",
 confidence="low-medium. Ratio ranges verified; rest " + U_NOTE,
 sources="https://nebraskalegislature.gov/laws/statutes.php?statute=77-5023; https://terc.nebraska.gov/sites/default/files/doc/2008_levels_of_value.pdf")

simple("NH", "New Hampshire",
 assessment_standard="Full and true value (RSA 75:1) [V reference].", uniform_level="Yes, with state equalization [U].",
 classification="No [U].", reassessment_cycle="Revaluation at least every 5 years (RSA 75:8-a 'Five-Year Valuation') [V].",
 assessment_caps="None [U].", current_use_ag="Yes, current use (RSA 79-A) [U].",
 sales_price_disclosure="Real estate transfer tax declaration [U].",
 state_oversight="Dept of Revenue Administration; Assessing Standards Board [V].",
 ratio_standards="DRA review standards (2006 packet): ratio 90-110% at 90% confidence; COD not greater than 20 (RSA 21-J:11-a) [V dated].",
 assessor_selection="Municipal (selectmen/assessors, often contract) [U].",
 confidence="low-medium. Cycle and ratio standards verified (dated); rest " + U_NOTE,
 sources="https://law.justia.com/codes/new-hampshire/2009/TITLEV/CHAPTER75/75-8-a.html; https://www.revenue.nh.gov/mun-prop/property/ar-2006/documents/ar-packet.pdf")

simple("ND", "North Dakota",
 assessment_standard="True and full value; assessed at 50%, taxable at 9% (residential) or 10% (other) of assessed [U].",
 uniform_level="Yes [U].", classification="Yes (residential vs other) [U].", reassessment_cycle="Annual [U].",
 assessment_caps="None [U].", current_use_ag="Yes, ag productivity value [U].",
 sales_price_disclosure="NON-DISCLOSURE [S].", state_oversight="State Board of Equalization; Tax Commissioner [U].",
 assessor_selection="Local and county directors of tax equalization [U].",
 sources="https://www.redfin.com/blog/non-disclosure-states/")

simple("SD", "South Dakota",
 assessment_standard="Full and true value; ag land by productivity [U].", uniform_level="Yes [U].",
 classification="Rate differentials by class [U].", reassessment_cycle="Annual [U].", assessment_caps="None [U].",
 current_use_ag="Yes [U].", sales_price_disclosure="Sometimes listed as non-disclosure on older lists [S].",
 state_oversight="Dept of Revenue Property Tax Division [U].", assessor_selection="County directors of equalization [U].")

simple("VT", "Vermont",
 assessment_standard="Fair market value (listed value) [U].", uniform_level="Common level of appraisal (CLA) used to equalize education grand list [V].",
 classification="Homestead vs non-homestead education tax rates [U].",
 reassessment_cycle="Reappraisal orders tied to COD >20 (32 V.S.A. 4041a); Act 68 of 2023 repealed the CLA trigger and moves to state-run reappraisals [V/S].",
 assessment_caps="None [U].", current_use_ag="Yes, Current Use program [U].",
 sales_price_disclosure="Property transfer tax return [U].",
 state_oversight="Division of Property Valuation and Review: annual equalization study, CLA and COD [V].",
 ratio_standards="COD >20 triggers reappraisal; former CLA trigger <85% or >115% repealed by Act 68 (2023) [V/S].",
 assessor_selection="Elected listers or appointed assessors per town [U].",
 confidence="low-medium. Ratio triggers verified; rest " + U_NOTE,
 sources="https://legislature.vermont.gov/statutes/section/32/129/04041a; https://tax.vermont.gov/municipalities/reports/equalization-study; https://legislature.vermont.gov/assets/Legislative-Reports/RP-1348-2.pdf")

simple("WV", "West Virginia",
 assessment_standard="60% of market value [U].", uniform_level="Yes [U].",
 classification="Yes: four constitutional classes taxed at different rates [U].",
 reassessment_cycle="Three-year reappraisal cycle [U].", assessment_caps="None [U].",
 current_use_ag="Yes, farm use valuation [U].", sales_price_disclosure="Sales listing form; disclosure [U].",
 state_oversight="State Tax Department Property Tax Division [U].", assessor_selection="Elected county assessors [U].")

simple("WY", "Wyoming",
 assessment_standard="Fair market value; assessment percentages 9.5% (residential/commercial), 11.5% (industrial) [U]; 2025 legislation added residential exemptions [U].",
 uniform_level="Within class [U].", classification="Yes [S].", reassessment_cycle="Annual [U].",
 assessment_caps="2025 changes reported; not verified [gap].", current_use_ag="Yes, ag productivity value [U].",
 sales_price_disclosure="NON-DISCLOSURE: statement of consideration confidential [S/U].",
 state_oversight="Dept of Revenue ratio studies [U].", assessor_selection="Elected county assessors [U].",
 sources="https://archive.legmt.gov/content/Committees/Interim/2025-2026/RIC/Meetings/November_12_13_2025/property-classification-by-state.pdf; https://www.redfin.com/blog/non-disclosure-states/")
