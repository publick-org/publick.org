# Adding a town

From an empty folder to a published site, in the network repository
(publick-org/publick.org). Written from adding Beverly, and used since for
Lawrence, Burlington, and the towns in publick.org #58; each step names where
the answer comes from, so a town the engine already reads takes an afternoon,
not weeks.

## Start with the helper

**Actions → Add a town → Run workflow**, step `start`, with the town's
name, its state, and its city's website, runs the helper below on the
engine every town runs and opens a draft pull request from
`add-town/<town>-<state>` with the town's folder. The pull request's
description is the helper's report. Finish what's left on that branch.
A helper that stops opens nothing; its report is in the run's summary.

Or from this repository, with the engine checked out next to it:

```
PYTHONPATH=../publick-engine python -m pipeline.new_town <Town> <state> <city website URL>
```

It does steps 1 to 6 as far as public sources answer them, and marks the
rest for a person (the engine's `pipeline/new_town.py`):

- **Step 1:** whether the city's site is CivicPlus (Agenda Center, Archive
  Center, and its calendars, by name) or has a CivicClerk portal; two or
  three minutes files, and whether they're scans; SeeClickFix's places named
  for the town. It stops at a browser check, and at a meeting platform the
  engine doesn't read, and says so. It asks the school district's site (the
  homepage's link to it, or `--school-site`) once, and says when it answers
  with a browser check, and when it's Finalsite's.
- **Steps 2 and 3:** the BLS series and the Census place in any state, and
  the state's own codes for `[finance]` and `[schools]` (the engine's
  `pipeline/states/<state>/lookups.py`): the DLS name and DOR code and DESE
  district in Massachusetts, OPM's code and the EdSight district in
  Connecticut, the DRA's and Department of Education's names in New
  Hampshire, MRS's name and the parcel table's GEOCODE in Maine, the
  Division of Municipal Finance's name and RIDE district in Rhode Island,
  and PVR's name and the Agency of Education's codes in Vermont. A regional
  district, or anything a state's source doesn't answer, is marked with
  what was found. The ward file from MassGIS, NH GRANIT (wards) or RIGIS
  (precincts); elsewhere, marked.
- **Step 4:** a skeleton only. A person fills in the officials from official
  pages.
- **Step 5:** the config, from the closest live town (the same meeting
  platform and state), with the colors from the city's stylesheet, and an
  empty `[digest]`: the weekly digest is on from launch (step 7). No
  `[recordings]`: a person finds the source and adds it (steps 1 and 5).
- **Step 6:** in a copy, so `data/` stays empty: a build with no data, four
  weeks of meetings fetched (`--full` for everything from `since`), a second
  build, the site checks, and `pipeline.listings`. Then the share image.

It writes `towns/<town>-<state>/` (the config, `data/static/` with the ward
file, the share image) and `new-town-<town>-<state>.md`, a report of what it
found, where each answer came from, and what's left. Everything left is a
`# To fill in:` comment in the config: work through them with the steps
below, deleting each as it's done. The town's site checks fail while any is
left. Then publish (step 7).

## 1. What the city uses

- [ ] **Meetings.** Open the city's website. A CivicPlus site (a "Powered by
      CivicPlus" footer) has an Agenda Center (`/AgendaCenter`, Malden and
      Beverly), a calendar with an Archive Center (`/Archive.aspx`,
      Gloucester), or both. Otherwise look for a CivicClerk portal
      (`<city>.portal.civicclerk.com`: Manchester, Burlington), a DotNetNuke
      calendar (Manchester), or a meetings calendar with one documents page
      for every board (Wallingford). Anything else (Govstack, Drupal, the
      Rhode Island Secretary of State's portal) needs a new reader in the
      engine first: stop here and make that its own piece of work. A reader is written once and works for every town on the
      same software.
- [ ] **Can the site be read automatically?** Fetch a listing page with
      `curl` and a User-Agent naming Publick. A site that answers with a
      browser check ("Just a moment…") blocks automated reading: ask the
      town to allow Publick's crawler. Never work around the check.
- [ ] **School Committee meetings.** Often posted somewhere else: the school
      district's website (Beverly, Malden, Wallingford) or public Google Drive
      folders (Gloucester), or in the city's Agenda Center with everything
      else. The engine reads Agenda Centers, Drive folders laid out one per
      committee, a Finalsite district's board posts, a district's calendar
      feed, a page of a board's dates, and a page that links each meeting's
      agenda and minutes (`[page_meetings]`: Methuen, Waltham, Nashua), and a
      board's Diligent Community, BoardBook or SharpSchool pages; the engine's
      `docs/configuration.md` lists every reader, each a `[<source>_meetings]`
      table. Not yet: BoardDocs, nested Drive folders; leave the board out
      and say so in the pull request. A Finalsite district's site answers
      with a browser check since December 2026, so nothing on it reads: use
      the city clerk's posting of the School Committee where there is one
      (Malden's and Lowell's listings carry it); otherwise leave the board
      out and say so.
- [ ] **Minutes.** Download two or three. A scanned PDF (no text to select)
      is transcribed by the model; note how many pages a year that would
      be. Minutes as Word files aren't read.
- [ ] **Recordings.** Where the main board's meetings are recorded: the
      city's or its public-access station's own video platform (TelVue for
      Lowell, Cablecast, Castus cloud for Manchester, Town Meeting TV's
      Internet Archive collection for Burlington), a CivicClerk portal's
      own video, or the city's YouTube channel (Bangor, Wallingford, South
      Kingstown). Take only a source the city's or the district's own site
      links, or a station its own agendas or minutes name as recording the
      meetings (Essex's Board of Selectmen: "This meeting is being broadcast
      and recorded", with 1623 Studios among those present), with that
      station's own channel or playlists. Say in the config which it is.
      Note how its titles name the board and the date, and which other
      boards (school board, planning, zoning) are recorded there too.
- [ ] **311.** Look the city up on SeeClickFix. The helper lists the places
      named for it; by hand, `seeclickfix.com/api/v2/places?address=<City>, <ST>`
      lists the places around that address (`search=` is refused), and the
      city's own is the one with its name and `place_type` "City". Many issues
      the city acknowledged means it uses SeeClickFix; a handful nobody
      answered means it doesn't. Cities on other systems (QAlert, Beverly's
      MyBeverly) have no public data: leave 311 out.
- [ ] **Building permits.** Only Gloucester's Data Hub file is read today.

## 2. The state's and the country's codes

The helper looks these up in every New England state. By hand: for
Massachusetts, below; for another state, start from a town's config in that
state (README, "Adding a town") and the state package's docstring in the
engine (`pipeline/states/<state>/__init__.py`), which lists its keys; the
Census and BLS steps are the same everywhere, with the state's own FIPS code.

- [ ] **DLS name and DOR code** (`[finance]`): in any file in the network
      repository's `states/ma/dls/`, the town's row ("DOR Code": "030",
      "Municipality": "Beverly").
- [ ] **DESE district** (`[schools]`):
      `educationtocareer.data.mass.gov/resource/n2xa-p822.json` with
      `$query=SELECT dist_code, dist_name WHERE dist_name like '%<Town>%'
      GROUP BY dist_code, dist_name`. Usually the DOR code followed by 0000.
- [ ] **Census place** (`[housing]`): the BLS area code below contains it
      (`CT25` + the 5-digit place FIPS). `census_geo` is `16000US25` + the
      place FIPS; `bps_place` is the place FIPS.
- [ ] **BLS series** (`[labor]`): `download.bls.gov/pub/time.series/la/la.area`
      (send a User-Agent with a contact address). The city's line is
      `CT25xxxxx000000`; the series is `LAU` + that + `03`.
- [ ] **Subsidized Housing Inventory**: `shi_name` as the state's PDF writes
      the town.

## 3. Wards

In Massachusetts, from MassGIS (below). Elsewhere, the city's own GIS
(Burlington), or the state's (NH GRANIT for Manchester, RIGIS for South
Kingstown's precincts). A town without wards, its seats all elected
townwide, uses its voting precincts for 311 (`areas = "precincts"`) and
shows no ward map; a town with neither (Bangor) has no 311 section yet.

- [ ] **Ward and precinct file**, for 311 and the Officials page: MassGIS
      Wards and Precincts (2022),
      `arcgisserver.digital.mass.gov/arcgisserver/rest/services/AGOL/WardsPrecincts2022/MapServer/0/query`
      with `where=TOWN='<TOWN>'`, `outFields=WARD,PRECINCT,WP_DISTRICT,POP_2020`,
      `outSR=4326`, `f=geojson`. Rename the properties to `ward`, `precinct`,
      `district`, `population_2020`, round coordinates to 6 places, and save
      it as `data/static/<town>-precincts-2022.geojson` with `name` and
      `source` set as in Malden's.

## 4. Elected officials

- [ ] **Mayor, council, school committee** from the city's and the school
      district's own pages, confirmed against the last municipal election's
      official results and the newest minutes listing members present. Never
      from news sites or memory.
- [ ] **Seats**: a ward seat gets `ward`; a citywide seat doesn't. A seat
      elected by a group of wards (Beverly's School Committee districts) gets
      `wards = [1, 2, 3]`. A district that doesn't follow ward lines
      (Worcester's School Committee districts, made of precincts from
      several wards) gets `wards = []`: it's listed with its body, under no
      ward and not as citywide, and the body's `note` says so.
- [ ] **Terms**: from the charter, or the city's page restating it. Leave
      `term_ends` out when no official source gives it.
- [ ] **Contact**: city- and school-issued email addresses only, and the
      mayor's office phone. Not the personal phones and home addresses some
      cities publish. Check each address as the page shows it: links can
      point to an old domain or a personal account, and printed lists can
      have typos. When two official pages disagree (a member's name, an
      address), use the body's own newest page or minutes.
- [ ] **Officers**: use the body's own titles (President or Chair).
- [ ] **Next election** (`[officials] next_election`): the date of the
      town's next regular municipal election, from the city's election
      calendar or its charter. A vacancy filled by a special election is
      said in the body's `note` until then.

## 5. The config

- [ ] Copy the config of a town with the same meeting system and state
      (Malden for an Agenda Center in Massachusetts), and change: `[site]`
      (name, domain `<town>-<state>.publick.org`, `contact_email`,
      `user_agent`), `[town]`, `[analytics] prefix`, `[storage] prefix`, the
      tables above, and `[freshness]` (drop 311 if the town has none).
      What every town shares, or every town in the state, isn't in a
      town's config: it's in `defaults/network.toml` and
      `defaults/states/<st>.toml` (README, "Adding a town"), picked by
      `[town] state_abbr`. Leave it out, or set the town's own value where
      it differs.
- [ ] **Where it runs**: nothing to type. `defaults/network.toml` sets
      `[town_data] mode = "store"` and `[runs] daily`, `recordings` and
      `archive = "aws"` for every town, so the town runs on AWS Batch from
      the start, with its data in the town data bucket alone: its daily runs
      (workers/daily-town.sh), its recordings once it has `[recordings]`
      (workers/recordings-town.sh), and its document archive once it has
      `[document_archive]` (workers/archive-town.sh): add that table, empty,
      as every town has it, for the network's `since`. Its data is never in git: its
      pull request's run builds it from an empty folder, with a warning that
      the bucket has none of its data, and its first fetches (step 7) start
      its data in the bucket. Set `[runs]` in the town's config only for an
      exception: `memory`, for a town whose jobs need more (Worcester's). A
      town's daily run is on AWS alone: a `daily` that isn't `"aws"` fails the
      Network run's plan, naming the town. `PUBLICK_TOWN_DIR=towns/<town>-<state> python
      -m pipeline.config show` prints what the town takes.
- [ ] **Colors** (`[site.colors]`): the most-used colors in the city
      website's stylesheet; each must reach 4.5:1 on white.
- [ ] **City calendar** (`[meetings.civicplus]`, for a CivicPlus city): the
      calendar read month by month, with `calendars` naming the city's
      calendar of public meetings ("City Meetings"), even when the Agenda
      Center has the agendas: an Agenda Center lists a meeting only once its
      agenda is posted. A meeting in both is shown once.
- [ ] **Board names** (`[meetings.aliases]`): only names the engine doesn't
      fix itself (it already turns "Health, Board of" round, and matches a
      calendar's "Open Space and Recreation Committee" or "Malden Cultural
      Council" to the Agenda Center's "Open Space & Recreation Committee" or
      "Cultural Council", and leaves a date or a "co-posted with ..." out of
      a calendar's "Planning Board Meeting, December 17, 2026"). The site
      checks fail a board named for a date that's left. `python -m
      pipeline.listings` lists the meetings shown as one and why; a calendar
      meeting next to an Agenda Center one of the same day, not put
      together, needs an alias.
- [ ] **School board**: where the district lists its meetings, so they're
      shown before their agendas: its calendar feed (`[ical_meetings]`), a
      page of the year's dates (`[schedule_meetings]`, or `schedule_url` in
      `[finalsite_meetings]` or `[drive_meetings]`).
- [ ] **Recordings** (`[recordings]`): every town has one, so a meeting is
      summarized from its recording the day after, until its minutes come.
      Set `since` to the launch date. Add one `[[recordings.sources]]` for
      each source found in step 1, with `boards = "listed"`: every board the
      town lists is read, each recording matched to the meeting listed that
      day whose board its title names, with no pattern to write. Check the
      first run's `recordings_status.json`: a title it couldn't match is
      under `unmatched`. Only a title that names its board by a local
      abbreviation ("SC Meeting October 27 2026" for Pawtucket's School
      Committee) needs `boards` to map the board to a pattern its titles
      match instead. Prefer the city's or station's own platform: YouTube,
      transcribed by Gemini, is read only for a meeting no other source has.
      Where the town's meeting listings already link each meeting's YouTube
      video (PrimeGov, CivicClerk, a Finalsite or link page), a `youtube`
      source with neither `channel` nor `playlist`, and `boards = "listed"`,
      takes those videos. The engine's `pipeline/recordings.py` and each
      platform's module say what a source needs. A town with no official
      recordings of any board has no `[recordings]`: say so in a comment.
- [ ] **City or town** needs nothing: the first run records the Census
      Bureau's word for the place (`data/place.json`), and the site says "the
      city" or "the town" to match. Set `[town] kind` only to override it.
- [ ] **Council committees** (`[meetings.agenda_center.committees]`): list
      each committee by a phrase in its agenda titles. When titles name two
      ("Public Services/Committee of the Whole"), leave the shared one out so
      the committee's own name decides. A board name ending in "Meeting"
      makes titles read "… Meeting Meeting".
- [ ] **Sections**: only what the town has. No 311 section without 311 data.
- [ ] **Glossary**: the network's and the state's terms (`[terms]` in
      `defaults/`) are in every town's glossary already. Add a
      `[[glossary]]` entry, with its `definition`, only for a term of the
      town's own (its own offices and ordinances), or one it uses in another
      sense than the state's. A term every town in the state would need goes
      in the state's file instead, with its Spanish.
- [ ] **Spanish**: every town launches in English and Spanish (`[site]
      languages` in `defaults/network.toml`). Nothing else to do: the first
      runs draft the town's own text (tagline, boards, seats) and translate
      its summaries, each checked without AI and reviewed by a second AI
      model; anything that fails is shown in English. No person checks the
      Spanish, and the site says so. Role titles in Spanish use the generic
      form ("Vicepresidente"), since the holder changes.

## 6. Check before merging

- [ ] Build locally with the engine on `PYTHONPATH` and `PUBLICK_TOWN_DIR`
      set to the town's folder, with an empty `data/` (it must build), then
      after `python -m pipeline.fetch_meetings`: every board listed under its
      usual name, committees under their own boards, no errors.
- [ ] `python -m pytest ../publick-engine/site_checks` on the build.
- [ ] **Agendas**: with the meetings fetched (`python -m
      pipeline.fetch_meetings`, then `python -m pipeline.fetch_minutes`, which
      reads an Archive Center's agendas and minutes), `python -m
      pipeline.launch_check` passes: at least `[meetings] min_agenda_share`
      (0.7, unless the config says otherwise) of the meetings held in the
      last 60 days have an agenda, and the governing body has some. It names
      the boards with none. Find where
      they post their agendas and read them (often the same place as their
      minutes) before merging; where a town's boards don't post agendas
      online, set `min_agenda_share` lower with a comment saying which. The
      first fetches check it again and fail below it.
- [ ] **Recordings**: with the meetings fetched, `python -m
      pipeline.fetch_recordings --find-only` (with `YOUTUBE_API_KEY` set for
      a YouTube source) lists the recordings since `since` and matches each
      to its meeting, transcribing none. Every recent recording of a board
      in `boards` should be matched; an unmatched one usually means a
      board's name or its pattern is wrong.
- [ ] Read the first summaries of the main board's meetings before
      announcing the site. Each summary is also checked against its
      document's own text (the engine's `pipeline/factcheck.py`): `python -m
      pipeline.factcheck` with `PUBLICK_TOWN_DIR` set lists anything not found.

## 7. Publish

- [ ] Pull request adding `towns/<town>-<state>/` (config, empty `data/`
      with the ward file in `data/static/`, share image). Its run builds and
      checks the town.
- [ ] Merge, then **Actions → Add a town → Run workflow**, step `first
      fetches`, with the town's name and state: it runs **Network** for the
      town, fetching, one run after another until a run collects fewer than
      60 minutes (a run's most) and the town's meetings readers have nothing
      left waiting for a later run (the engine's `python -m pipeline.waiting`:
      a reader that saves so many documents a run, newest first, can fill one
      with agendas), or `runs` runs have. Leave `runs` empty for as many
      as the town's backlog needs: once two runs in a row have counted what
      they left, the drop between them is what a run reads, and what's left
      at that pace, rounded up, is the runs left (99 in all at most). A run that couldn't
      fetch one of the town's meeting sources (`failed_calendars` in its
      `data/meetings/status.json`) stops it with an error naming them; run
      it again once the town's site answers. **Actions → Network →
      Run workflow** for the town, fetching, does one such run by hand.
      For a town on AWS (step 5, "Where it runs"), the step starts the first
      fetches and ends: they run on AWS Batch, one run after another, up to
      `runs` (or the backlog's number), a few towns at a time in a share of the daily runs' slots, and their end
      (done, or stopped and why) goes to the alerts topic. **Add a town →
      Run workflow**, step `check`, says where they stand and checks the
      agendas, from the town data bucket. Run the first fetches soon after
      the merge: until they have run, the daily runs leave the town out
      (a daily run of it would stop with "no first fetch yet").
      No DNS change. The town's site is published by the first run whose
      data passes the launch check (meetings, with their agendas: the
      engine's launch gate); until then its address answers "No site here."
      and the network's lists leave it out. From then on the homepage lists
      it under its state by itself, and the daily alert says why a town
      isn't launched yet.
      Its older documents get a small share of the summary budget each run;
      to summarize its first months in a day, set **catch_up** (a percent of
      the month's budget, e.g. 3) on the first fetches or a manual run. Only meetings from `[summaries] since` on are
      summarized: set it to the first of the month about three months before
      launch, so the summaries begin with recent meetings (older meetings
      keep their records and documents). The month's budget and the town's own limit per
      run still apply.
- [ ] The town's `data/README.md`, which lists the files its data folder
      has: nothing to do but merge it. The day after the town's first run
      has saved, the **Data READMEs** workflow (`data-readme.yml`) writes it
      with the engine's `pipeline/data_readme.py` and opens a pull request
      from `data-readmes`, and its daily check fails until it's merged. It
      does the same whenever a README the tool wrote drifts from what the
      tool would write now.
- [ ] Email: the site's `contact_email`, `<town>-<state>@publick.org`, is
      received by publick.org's mail (Google Workspace, which its MX records
      name). Send it a test message and check it arrives.
- [ ] Add the town's municipal election dates to the schedule of
      officials checks if they differ.
- [ ] **Search Console**, the morning after the town is launched: check
      `https://<town>-<state>.publick.org/sitemap.xml` is listed under
      **Sitemaps** on the `publick.org` domain property. The scheduler
      submits it by itself at the first daily run after its launch (the
      engine's `worker/search.js`, called from
      `worker/edge/scheduler-jobs.mjs`), as the town is in the network's
      `sitemap.xml` from its launch. If it isn't listed, add it there
      by hand, then read the scheduler's log from that morning's first run
      (CloudWatch Logs, `/aws/lambda/scheduler`) for why.
- [ ] **Weekly digest by email**, from launch: the town's config has an
      empty `[digest]` table (the helper writes it; add it if it's missing;
      the signup's settings are in `defaults/network.toml`). That's the only
      edit: the digest's sender (the engine's
      `worker/edge/digest-sender.mjs`) sends every site in the sites bucket
      whose build has a digest feed, so once the town is published its
      Sunday issues are sent to its confirmed readers, with nothing to
      deploy. A week with no meetings and no new minutes has no issue, so
      nothing is sent before the town's first fetches.
