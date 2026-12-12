# Rochester pilot: documentary sources

Read 2026-12-12. Copies are kept outside the repo; these are the originals.

| document | what it says that matters here |
|---|---|
| Mayor M. Evans, letter to Councilmember W. Lightfoot, 12 Feb 2024 ([PDF](https://rochesterbeacon.com/wp-content/uploads/2024/02/Feb-12-2024-Response-to-Council.pdf)) | In-house reassessment "led by our City Assessor", over more than a year. Values "weighted heavily by comparable sales across the city, and utilize complex regression analysis and appropriate property-by-property adjustments." The city "has committed to New York State to conduct a quadrennial assessment." Over 5,000 informal review sign-ups. |
| Councilmembers Lightfoot, Martin, Smith and Lupien, letter to the Mayor, 9 Feb 2024 ([PDF](https://rochesterbeacon.com/wp-content/uploads/2024/02/Lightfoot_Assessment_FINAL.pdf)) | Asks for a two-year delay. Some assessments "projected to more than double". Concerns about the appeal process and residents on fixed incomes. |
| City of Rochester, "Communications overview – 2024 citywide reassessment" ([PDF](https://rochesterbeacon.com/wp-content/uploads/2024/02/Reassessment-Communications-Timeline.pdf)) | June 2023 inventory letters (corrections due 14 July). Dec 2–14, 2023 impact notices. 5,418 informal review appointments, Dec 2 – Feb 29. Formal Board of Assessment Review deadline 19 March 2024. Says nothing on valuation method. |
| Rochester Beacon, "Evans defends city's reassessment process", 12 Feb 2024 ([article](https://rochesterbeacon.com/2024/02/12/evans-defends-citys-reassessment-process/)) | Reports the two letters above. Adds nothing on method. |
| NYS, Equalization Rates: Beginning Rate Year 1954 ([data.ny.gov e6pv-77bh](https://data.ny.gov/d/e6pv-77bh)) | Rochester (SWIS 261400): 2019 93, 2020 100, 2021 100, 2022 92, 2023 83, 2024 100, 2025 100. |
| NYS, Assessment Equity Statistics by Municipality: Beginning 2004 ([data.ny.gov 4sut-q3dt](https://data.ny.gov/d/4sut-q3dt)) | For every survey year from 2004 to 2025, Rochester's method is "Review of Reassessment" and no residential COD or PRD is published. Residential market value ratio: 2022 84.22, 2023 74.75, 2024 100, 2025 100. |
| NYS, Property Assessment Data from Local Assessment Rolls ([data.ny.gov 7vem-aaz7](https://data.ny.gov/d/7vem-aaz7)) | Rochester's final rolls for 2021–2025 (65,279 down to 64,939 parcels), land and total AV per print key. Used in `scripts/vintages.py`. |

**Not reachable from this session.** These hosts are still blocked: `www.cityofrochester.gov`
(the bare host redirects to it), `www.tax.ny.gov` (likewise), `monroecounty.gov`,
`archive.org`, and `web.archive.org` (its connections reset). The documents still unread:

- the city's reassessment Q&A brochures;
- the roll download page;
- the valuation-date page;
- ORPTS SalesWeb and its field list, with the arm's-length codes;
- the assessment equity report PDFs;
- the special equalization ratios.

Web-search snippets of those pages, not yet checked against the pages themselves, say the
following:

- the city's valuation date is 1 February;
- the city was split into 132 valuation neighbourhoods;
- the next reassessment is for the 2028–29 tax year;
- the city uses "computer-assisted appraisal techniques" followed by staff field review of
  about 65,000 parcels, July–November 2023.
