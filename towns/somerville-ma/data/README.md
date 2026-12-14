# Data

Collected by the site's daily run, and kept in the network's town data bucket rather than in git: only this file
and `static/` are in the repository. Records are never deleted; changes over time are kept in each record.

| Path | Contents | Source and license |
|---|---|---|
| `meetings/meetings.json` | One record per public meeting: board, date, time, place, status (cancelled, removed), links to its agenda and minutes, and every change since it was first seen | The city's [meeting portal](https://somervillema.legistar.com/Calendar.aspx); [City of Somerville](https://www.somervillema.gov/meetingdocs?title_1=School+Committee) and [Somerville Public Schools](https://www.somerville.k12.ma.us/about-sps/school-committee/meetings/) (public records) |
| `meetings/meetingdocs_status.json`, `meetings/minutes_status.json`, `meetings/recordings_status.json`, `meetings/status.json` | When each meetings source was last checked, for the site and the stale-data alert | Derived |
| Agendas and minutes | Each agenda and set of minutes as the city posted it, kept in the documents bucket at `files.publick.org/somerville-ma/` rather than in git | The meeting sources above (public records) |
| `meetings/recordings.json` | Meetings' recordings, each matched to its meeting, and how far each got toward a summary | YouTube (public records); transcribed by Somerville Publick |
| `summaries/`, `summaries/es/` | AI-written summaries of agendas and minutes, and their Spanish translations, each checked against its document and labeled as AI-generated on the site | Somerville Publick, from the documents above |
| `strings/` | Machine-drafted translations of the town's own text (board and category names, section summaries), until its config gives its own | Somerville Publick |
| `311/requests.json`, `311/scorecard.json` | One record per public 311 request (category, location, area, status, and when it was submitted, acknowledged, closed or reopened; no descriptions, photos or reporter details), and the figures the 311 pages show, kept in the documents bucket at `files.publick.org/somerville-ma/data/311/` rather than in git | [City of Somerville](https://data.somervillema.gov), [ODbL](https://opendatacommons.org/licenses/odbl/1-0/) |
| `311/status.json`, `311/sync.json` | When 311 was last read, and how far its reading has got | Derived |
| `finance/tax_bill.json` | Average single-family tax bill, by fiscal year | [Mass. Division of Local Services, Municipal Databank](https://dls-gw.dor.state.ma.us/reports/rdPage.aspx?rdReport=AverageSingleTaxBill.SingleFamTaxBill_wRange) (public records) |
| `finance/budget.json` | General fund spending by function, revenue by source, levy and levy limit, free cash, stabilization fund, bond ratings, and spending per resident with the state median | [Mass. Division of Local Services, Municipal Databank](https://dls-gw.dor.state.ma.us/reports/rdPage.aspx?rdReport=ScheduleA.GenFund_MAIN) (public records) |
| `schools/schools.json` | Graduation rate, chronic absenteeism, and MCAS results for the district and the state, by year | [DESE, Education-to-Career data hub](https://educationtocareer.data.mass.gov) (public records) |
| `housing/housing.json` | New homes permitted by year; home value, rent, and rent burden with margins of error; the Subsidized Housing Inventory's share | [Census Building Permits Survey](https://www.census.gov/construction/bps/), [American Community Survey via Census Reporter](https://censusreporter.org/profiles/16000US2562535/), [EOHLC Subsidized Housing Inventory](https://www.mass.gov/info-details/subsidized-housing-inventory-shi) (public records) |
| `labor/unemployment.json` | Monthly unemployment rate for the city, with the statewide rate | [BLS Local Area Unemployment Statistics](https://www.bls.gov/lau/) (public domain) |
| `static/somerville-precincts-2022.geojson` | Ward boundaries, with 2020 census population | [MassGIS (2022)](https://gis.data.mass.gov/maps/aec5130790814ace94438d3bcf23cf9a); population from the [U.S. Census Bureau](https://www.census.gov) (public domain) |
| `addresses.json` | House number ranges by street, each with its ward (and its voting precinct, where the ward file names them), for the Officials page's address lookup | [Census TIGER/Line address ranges](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html) (public domain) |
| `place.json` | The Census Bureau's word for the place ("city"), for the site's wording | [Census TIGERweb](https://tigerweb.geo.census.gov) (public domain) |
| `meetings/identities.json`, `run.json`, `published.json`, `checks.json`, `words.txt`, `summary-stopped-early.json` | Each meeting's identity and page address, the last daily run's record (and of the last publish since), the checks' results, the summaries' ordinary words (for the translation checks), and the summaries' bookkeeping | Derived |

What Somerville Publick makes here (the summaries and translations, and figures it calculates) is under
the license in the repository's `LICENSE`; each source keeps its own terms.

<!-- Written by the engine's pipeline/data_readme.py from the town's config and data folder. -->
