# Data

Collected by the site's daily run, and kept in the network's town data bucket rather than in git: only this file
and `static/` are in the repository. Records are never deleted; changes over time are kept in each record.

| Path | Contents | Source and license |
|---|---|---|
| `meetings/meetings.json` | One record per public meeting: board, date, time, place, status (cancelled, removed), links to its agenda and minutes, and every change since it was first seen | The city's [website](https://cityofstamford.granicus.com/ViewPublisher.php?view_id=14); [Stamford Board of Representatives](https://www.boardofreps.org/calendar.aspx) (public records) |
| `meetings/granicus_status.json`, `meetings/minutes_status.json`, `meetings/status.json` | When each meetings source was last checked, for the site and the stale-data alert | Derived |
| Agendas and minutes | Each agenda and set of minutes as the city posted it, kept in the documents bucket at `files.publick.org/stamford-ct/` rather than in git | The meeting sources above (public records) |
| `summaries/`, `summaries/es/` | AI-written summaries of agendas and minutes, and their Spanish translations, each checked against its document and labeled as AI-generated on the site | Stamford Publick, from the documents above |
| `strings/` | Machine-drafted translations of the town's own text (board and category names, section summaries), until its config gives its own | Stamford Publick |
| `finance/tax_bill.json` | Average single-family tax bill, calculated from the state's mill rates and the statewide Parcel and CAMA file | [Connecticut Office of Policy and Management, on data.ct.gov](https://data.ct.gov/d/emyx-j53e) (public records) |
| `finance/budget.json` | Mill rate, tax levy, grand list, adopted budget, and the audited Municipal Fiscal Indicators, with property tax per resident and the state median | Connecticut Office of Policy and Management, on [data.ct.gov](https://data.ct.gov) (public records) |
| `schools/schools.json` | Graduation rate, chronic absenteeism, state test results (Smarter Balanced), and spending per pupil for the district and the state, by year | [Connecticut State Department of Education, EdSight](https://public-edsight.ct.gov) (public records) |
| `housing/housing.json` | New homes permitted by year; home value, rent, and rent burden with margins of error | [Census Building Permits Survey](https://www.census.gov/construction/bps/), [American Community Survey via Census Reporter](https://censusreporter.org/profiles/16000US0973000/) (public records) |
| `labor/unemployment.json` | Monthly unemployment rate for the city, with the statewide rate | [BLS Local Area Unemployment Statistics](https://www.bls.gov/lau/) (public domain) |
| `place.json` | The Census Bureau's word for the place ("city"), for the site's wording | [Census TIGERweb](https://tigerweb.geo.census.gov) (public domain) |
| `meetings/identities.json`, `run.json`, `published.json`, `checks.json`, `words.txt`, `summary-batch.json` | Each meeting's identity and page address, the last daily run's record (and of the last publish since), the checks' results, the summaries' ordinary words (for the translation checks), and the summaries' bookkeeping | Derived |

What Stamford Publick makes here (the summaries and translations, and figures it calculates) is under
the license in the repository's `LICENSE`; each source keeps its own terms.

<!-- Written by the engine's pipeline/data_readme.py from the town's config and data folder. -->
