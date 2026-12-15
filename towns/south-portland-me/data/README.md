# Data

Collected by the site's daily run, and kept in the network's town data bucket rather than in git: only this file
and `static/` are in the repository. Records are never deleted; changes over time are kept in each record.

| Path | Contents | Source and license |
|---|---|---|
| `meetings/meetings.json` | One record per public meeting: board, date, time, place, status (cancelled, removed), links to its agenda and minutes, and every change since it was first seen | [South Portland School Department](https://www.spsdme.org/page/committees) and [City of South Portland](https://southportland-gov.community.diligentoneplatform.com/Portal/) (public records) |
| `meetings/diligent_status.json`, `meetings/drive_status.json`, `meetings/minutes_status.json`, `meetings/page_status.json`, `meetings/recordings_status.json`, `meetings/status.json` | When each meetings source was last checked, for the site and the stale-data alert | Derived |
| Agendas and minutes | Each agenda and set of minutes as the city posted it, kept in the documents bucket at `files.publick.org/south-portland-me/` rather than in git | The meeting sources above (public records) |
| `meetings/recordings.json` | Meetings' recordings, each matched to its meeting, and how far each got toward a summary | TelVue (public records); transcribed by South Portland Publick |
| `summaries/`, `summaries/es/` | AI-written summaries of agendas and minutes, and their Spanish translations, each checked against its document and labeled as AI-generated on the site | South Portland Publick, from the documents above |
| `strings/` | Machine-drafted translations of the town's own text (board and category names, section summaries), until its config gives its own | South Portland Publick |
| `finance/budget.json` | Tax rate by tax year with the median of Maine's municipalities, the property tax commitment, taxable valuation and certified ratio, and property tax per resident with the state median | [Maine Revenue Services, Municipal Valuation Return Statistical Summary](https://www.maine.gov/revenue/taxes/property-tax/municipal-services/valuation-return-statistical-summary); [Census population estimates](https://www.census.gov/data/tables/time-series/demo/popest/2020s-total-cities-and-towns.html) (public records) |
| `schools/schools.json` | Graduation rate, chronic absenteeism, state test results, and spending per pupil for the district and the state, by year | [Maine Department of Education, ESSA Dashboard](https://www.maine.gov/doe/dashboard) (public records) |
| `housing/housing.json` | New homes permitted by year; home value, rent, and rent burden with margins of error | [Census Building Permits Survey](https://www.census.gov/construction/bps/), [American Community Survey via Census Reporter](https://censusreporter.org/profiles/16000US2371990/) (public records) |
| `labor/unemployment.json` | Monthly unemployment rate for the city, with the statewide rate | [BLS Local Area Unemployment Statistics](https://www.bls.gov/lau/) (public domain) |
| `static/south-portland-districts-2020.geojson` | Ward boundaries, with 2020 census population | [The City of South Portland (2020)](https://services5.arcgis.com/OpN4013XQ19WlWn4/arcgis/rest/services/Council_Districts/FeatureServer/1); population from the [U.S. Census Bureau](https://www.census.gov) (public domain) |
| `addresses.json` | House number ranges by street, each with its ward (and its voting precinct, where the ward file names them), for the Officials page's address lookup | [Census TIGER/Line address ranges](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html) (public domain) |
| `place.json` | The Census Bureau's word for the place ("city"), for the site's wording | [Census TIGERweb](https://tigerweb.geo.census.gov) (public domain) |
| `meetings/identities.json`, `run.json`, `published.json`, `checks.json`, `words.txt` | Each meeting's identity and page address, the last daily run's record (and of the last publish since), the checks' results, the summaries' ordinary words (for the translation checks), and the summaries' bookkeeping | Derived |

What South Portland Publick makes here (the summaries and translations, and figures it calculates) is under
the license in the repository's `LICENSE`; each source keeps its own terms.

<!-- Written by the engine's pipeline/data_readme.py from the town's config and data folder. -->
