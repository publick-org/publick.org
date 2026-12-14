# Data

Collected by the site's daily run, and kept in the network's town data bucket rather than in git: only this file
and `static/` are in the repository. Records are never deleted; changes over time are kept in each record.

| Path | Contents | Source and license |
|---|---|---|
| `meetings/meetings.json` | One record per public meeting: board, date, time, place, status (cancelled, removed), links to its agenda and minutes, and every change since it was first seen | The town's [calendar](https://www.manchester.ma.us/calendar.aspx) and [Agenda Center](https://www.manchester.ma.us/AgendaCenter); [Manchester Essex Regional School District](https://www.mersd.org/school-committee/meeting-agendas) (public records) |
| `meetings/minutes_status.json`, `meetings/page_status.json`, `meetings/recordings_status.json`, `meetings/status.json` | When each meetings source was last checked, for the site and the stale-data alert | Derived |
| Agendas and minutes | Each agenda and set of minutes as the town posted it, kept in the documents bucket at `files.publick.org/manchester-by-the-sea-ma/` rather than in git | The meeting sources above (public records) |
| `meetings/recordings.json` | Meetings' recordings, each matched to its meeting, and how far each got toward a summary | YouTube (public records); transcribed by Manchester-by-the-Sea Publick |
| `summaries/`, `summaries/es/` | AI-written summaries of agendas and minutes, and their Spanish translations, each checked against its document and labeled as AI-generated on the site | Manchester-by-the-Sea Publick, from the documents above |
| `strings/` | Machine-drafted translations of the town's own text (board and category names, section summaries), until its config gives its own | Manchester-by-the-Sea Publick |
| `finance/tax_bill.json` | Average single-family tax bill, by fiscal year | [Mass. Division of Local Services, Municipal Databank](https://dls-gw.dor.state.ma.us/reports/rdPage.aspx?rdReport=AverageSingleTaxBill.SingleFamTaxBill_wRange) (public records) |
| `finance/budget.json` | General fund spending by function, revenue by source, levy and levy limit, free cash, stabilization fund, bond ratings, and spending per resident with the state median | [Mass. Division of Local Services, Municipal Databank](https://dls-gw.dor.state.ma.us/reports/rdPage.aspx?rdReport=ScheduleA.GenFund_MAIN) (public records) |
| `schools/schools.json` | Graduation rate, chronic absenteeism, and MCAS results for the district and the state, by year | [DESE, Education-to-Career data hub](https://educationtocareer.data.mass.gov) (public records) |
| `housing/housing.json` | New homes permitted by year; home value, rent, and rent burden with margins of error; the Subsidized Housing Inventory's share | [Census Building Permits Survey](https://www.census.gov/construction/bps/), [American Community Survey via Census Reporter](https://censusreporter.org/profiles/06000US2500937995/), [EOHLC Subsidized Housing Inventory](https://www.mass.gov/info-details/subsidized-housing-inventory-shi) (public records) |
| `labor/unemployment.json` | Monthly unemployment rate for the town, with the statewide rate | [BLS Local Area Unemployment Statistics](https://www.bls.gov/lau/) (public domain) |
| `static/manchester-by-the-sea-precincts-2022.geojson` | Voting precinct boundaries, with 2020 census population | [MassGIS (2022)](https://gis.data.mass.gov/maps/aec5130790814ace94438d3bcf23cf9a); population from the [U.S. Census Bureau](https://www.census.gov) (public domain) |
| `place.json` | The Census Bureau's word for the place ("town"), for the site's wording | [Census TIGERweb](https://tigerweb.geo.census.gov) (public domain) |
| `meetings/identities.json`, `run.json`, `published.json`, `checks.json`, `words.txt` | Each meeting's identity and page address, the last daily run's record (and of the last publish since), the checks' results, the summaries' ordinary words (for the translation checks), and the summaries' bookkeeping | Derived |

What Manchester-by-the-Sea Publick makes here (the summaries and translations, and figures it calculates) is under
the license in the repository's `LICENSE`; each source keeps its own terms.

<!-- Written by the engine's pipeline/data_readme.py from the town's config and data folder. -->
