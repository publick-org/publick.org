"""Build the publick.org homepage, and a page for each state with many towns.

"Find your town" lists every town under towns/, grouped by state, each state
the same way: its name, how many towns, and its towns' names in columns, each
linking the town's site. A list of names stays short enough to read and to
search with the browser's find however many towns a state has; the page has
no scripts (its Content-Security-Policy allows none). When a state has
STATE_PAGE_AT towns or more, it also gets its own page (publick.org/<state>/,
from home/state.html), with a card for each town and its meetings this week;
the homepage then names only SHOWN_PER_STATE of its towns, the most populous
(the 2020 Census counts in each town's ward or precinct file), and a last
item, "+ 4 more", leads to the page. Once the network has INDEX_AT
towns or more, the homepage lists only the states, each with how many towns
and a link to its page, and every state has a page. Only live towns are
named: a town appears once it has a folder and its site has been put up (its run record, the engine's launch
gate: a town is published once its data passes the launch check).

The counts at the top (towns, boards followed, meetings in the next 7 days)
come from each town's data/run.json, written by its daily run, never from its
meeting files, so the build stays quick at any size. Until every town's run
record has them, only the number of towns is shown. Each town's card on a
state's page says the same of the town: its meetings this week, from its run
record, when it has any.

The coverage map, publick.org/coverage/ (home/coverage/), is copied as written but for its list of states, one for
each shape file under home/coverage/geometry/. Its script reads each state's public coverage file from the documents
host when the page is open; nothing about it is built here.

The open data page, publick.org/data/ (from home/data.html), lists each live
town's export, /data/meetings.json, and its Data page, both built by the engine
with the town's site.

How Publick reads other websites, publick.org/bot/ (home/bot/index.html), is
copied as written, for the people who run the sites the engine reads, as are
the meetings MCP server's page, publick.org/mcp-server/ (home/mcp-server/), and its recipes page (home/mcp-server/recipes/), the
privacy policy, publick.org/privacy/ (home/privacy/), and the terms of use,
publick.org/terms/ (home/terms/).

The page for an address publick.org has no file for, home/404.html, is copied as
written too: the engine's origin serves a site's 404.html with status 404, at
any address, so its links and files are from the site's root.

The About page, publick.org/about/ (home/about.html), and its Spanish, publick.org/es/about/ (home/about.es.html),
are written as they read but for their figures: the number of towns, of boards and committees, and where the towns
are, filled from the same live towns and the same counts as the homepage's glance (figures(), region()).

Everything else on the pages is home/index.html and home/state.html as
written; the generated parts go between their <!-- towns:... --> markers.

Each page's footer has a <!-- support --> marker: the network's support link
([site] support_url in defaults/network.toml, as every town's footer has it)
goes there, or, when it's empty, nothing does.

It also writes the network's sitemap, publick.org/sitemap.xml: an index of
this site's own (sitemap-home.xml) and every live town's (the engine's
build_site.py writes each), so submitting it once in Search Console, to the
publick.org domain property that covers every town's subdomain, covers every
town, and a new town is in it from its first build. robots.txt names it. The
status page, which build_status.py adds, is kept out of search results, so out
of the sitemap.

And publick.org/llms.txt (llmstxt.org), the network in a few lines for a language
model or an agent: the open data page, the sitemap, and each town's site, or, from
INDEX_AT towns on, each state's page, as the homepage lists them.

And publick.org/home-check.json, which says whether network.yml's home check has
anything to do (home_check()): whether a town with a config isn't live yet (it may
launch in its first fetches on AWS Batch, which no Network run follows), and, when
the daily runs' queue still held towns as this build started (--runs-pending:
their run records were still to come), when the status page is due to be built
again (REFRESH_MINUTES after this build). The engine's scheduler starts the check
only when it says so, and the check reads it too (home_behind.py --refresh-due).

    PYTHONPATH=../publick-engine python scripts/build_home.py --out _home    # the pages to publish
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
import tomllib
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Each town's config as the engine reads it, over the network's shared settings (defaults/network.toml,
# defaults/states/<st>.toml): the engine is on PYTHONPATH, as for building a town.
from pipeline.config import read_config
# A town's run record with the publish since (published.json), from its folder or the town data bucket.
from pipeline.network import run_record
try:
    # Whether a town's site has been put up (the engine's launch gate), and the towns whose record the town data bucket
    # couldn't give.
    from pipeline.network import launched, unread_records
except ImportError:  # An engine from before the launch gate: every town with a folder is up.
    launched = unread_records = None


def is_launched(root: Path, name: str, record: dict) -> bool:
    """Whether the town is listed: launched by its run record (a town not yet launched has no site), or its record
    couldn't be read (it's listed as it was), or the engine has no launch gate."""
    if launched is None:
        return True
    return name in unread_records(root) or launched(record)

ROOT = Path(__file__).resolve().parent.parent
# A state with this many live towns gets its own page.
STATE_PAGE_AT = 10
# A network with this many live towns lists only its states on the homepage, and every state gets its page.
INDEX_AT = 150
# The towns the homepage names for a state with its own page; the button leads to the rest.
SHOWN_PER_STATE = 8
# Days of coming meetings counted at the top of the homepage.
COMING_DAYS = 7
SITE = "https://publick.org"
# The sitemap index's comment that says when its build started (sitemap_index()).
BUILT = "built:"
# What says whether the home check has anything to do (home_check()), and how long after a build that started while
# the daily runs' queue held towns the status page is built again: once an hour, while their runs go on.
HOME_CHECK = "home-check.json"
REFRESH_MINUTES = 55


def town_folders(root: Path) -> list[Path]:
    """The towns' folders, each with exactly one config, as live_towns() counts them."""
    return [folder for folder in sorted((root / "towns").iterdir())
            if folder.is_dir() and len(list((folder / "config").glob("*.toml"))) == 1]


def home_check(folders: int, live: int, built: datetime, runs_pending: bool) -> dict:
    """The home check's file (HOME_CHECK): when the build started; whether a town with a config isn't live yet
    (launch_pending: it may launch in its first fetches, which no Network run follows); and, when the daily runs'
    queue held towns as it started, the time from which the status page is due to be built again (refresh_after,
    REFRESH_MINUTES on), else None."""
    def stamp(at: datetime) -> str:
        return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"built": stamp(built), "launch_pending": folders > live,
            "refresh_after": stamp(built + timedelta(minutes=REFRESH_MINUTES)) if runs_pending else None}


def live_towns(root: Path) -> list[dict]:
    towns = []
    for folder in town_folders(root):
        config = read_config(next((folder / "config").glob("*.toml")), root)
        site, town = config["site"], config["town"]
        run = run_record(root, folder.name)
        if not is_launched(root, folder.name, run):
            continue
        towns.append({"name": site["name"], "domain": site["domain"], "url": f"https://{site['domain']}",
                      "town": town["name"], "state": town["state"], "state_abbr": town["state_abbr"].lower(),
                      "activity": run.get("activity"), "population": population(config, folder),
                      # The zone its meeting days are in ([site] timezone, which the network's layer gives every
                      # town), for which day is today there.
                      "timezone": zone(site.get("timezone"), folder.name),
                      # The day the site was last published, for the sitemaps (a town not yet published has none).
                      "updated": (run.get("published_at") or run.get("finished_at") or "")[:10] or None})
    return sorted(towns, key=lambda t: (t["state"], t["town"]))


def population(config: dict, folder: Path) -> int:
    """The town's 2020 population, the sum of its ward or precinct file's population_2020; 0 without one."""
    name = (config.get("officials") or {}).get("wards_file") or (config.get("seeclickfix") or {}).get("precincts_file")
    path = folder / "data" / "static" / name if name else None
    if not path or not path.exists():
        return 0
    features = json.loads(path.read_text(encoding="utf-8"))["features"]
    return sum(n for f in features if isinstance(n := f["properties"].get("population_2020"), (int, float)))


def by_state(towns: list[dict]) -> list[tuple[str, str, list[dict]]]:
    """(state, its abbreviation, its towns), states in alphabetical order."""
    states: dict[str, list[dict]] = {}
    for t in towns:
        states.setdefault(t["state"], []).append(t)
    return [(state, ts[0]["state_abbr"], ts) for state, ts in sorted(states.items())]


def plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def zone(name: object, folder: str) -> ZoneInfo:
    """A town's [site] timezone; UTC, with a warning, for one that's missing or that no zone has (one town's
    typo shouldn't stop the homepage of every town)."""
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        print(f"::warning::towns/{folder}: [site] timezone {name!r} isn't a time zone; its days are counted in UTC.",
              file=sys.stderr)
        return ZoneInfo("UTC")


def town_today(town: dict, now: datetime) -> date:
    """The day it is at the town (its [site] timezone) at the moment now: in the evening in the Americas, UTC is
    already on the next day."""
    return now.astimezone(town["timezone"]).date()


def coming(town: dict, now: datetime) -> int | None:
    """A town's meetings in the next COMING_DAYS days from its own today (town_today()), from its run record;
    None without one."""
    if not town["activity"]:
        return None
    today = town_today(town, now)
    last = (today + timedelta(days=COMING_DAYS - 1)).isoformat()
    return sum(n for day, n in town["activity"]["meetings_by_date"].items() if today.isoformat() <= day <= last)


def figures(towns: list[dict], now: datetime) -> dict[str, int]:
    """The network's figures: its towns, and, once every town's run record has them, the boards it follows and its
    meetings in the next COMING_DAYS days. The homepage's glance and the About page both show these."""
    found = {"towns": len(towns)}
    if towns and all(t["activity"] for t in towns):
        found["boards"] = sum(t["activity"]["boards"] for t in towns)
        found["meetings"] = sum(coming(t, now) for t in towns)
    return found


def glance_html(towns: list[dict], now: datetime) -> str:
    """The network at a glance: figures(), each with its words."""
    found = figures(towns, now)
    items = [("towns", found["towns"], "town", "towns")]
    if "boards" in found:
        items += [("boards", found["boards"], "board or committee followed", "boards and committees followed"),
                  ("meetings", found["meetings"], f"public meeting in the next {COMING_DAYS} days",
                   f"public meetings in the next {COMING_DAYS} days")]
    lis = "".join(f'\n          <li><strong>{n:,}</strong> {one if n == 1 else many}</li>' for _, n, one, many in items)
    return f'\n        <ul class="glance" aria-label="The network today">{lis}\n        </ul>'


# Each state, by its abbreviation, in its Census region (the Census Bureau's four), for the About page's region.
CENSUS_REGIONS = {
    "Northeast": "ct me ma nh ri vt nj ny pa",
    "Midwest": "il in mi oh wi ia ks mn mo ne nd sd",
    "South": "de dc fl ga md nc sc va wv al ky ms tn ar la ok tx",
    "West": "az co id mt nv nm ut wy ak ca hi or wa",
}
REGION_OF = {abbr: region for region, states in CENSUS_REGIONS.items() for abbr in states.split()}
# New England, the Northeast's division of these states: a network within it is named for it.
NEW_ENGLAND = frozenset("ct me ma nh ri vt".split())
# The places the About page can name in each language, as they follow "across" ("de" in Spanish, which makes "del"
# with "el": about_page()); a state is named by its own name, which is the same in Spanish but for these.
REGION_NAMES = {
    "en": {"New England": "New England", "Northeast": "the Northeast", "Midwest": "the Midwest",
           "South": "the South", "West": "the West", "": "the United States"},
    "es": {"New England": "Nueva Inglaterra", "Northeast": "el Noreste", "Midwest": "el Medio Oeste",
           "South": "el Sur", "West": "el Oeste", "": "los Estados Unidos"},
}
STATE_NAMES_ES = {"hi": "Hawái", "la": "Luisiana", "nc": "Carolina del Norte", "nd": "Dakota del Norte",
                  "nj": "Nueva Jersey", "nm": "Nuevo México", "ny": "Nueva York", "pa": "Pensilvania",
                  "sc": "Carolina del Sur", "sd": "Dakota del Sur", "wv": "Virginia Occidental",
                  "dc": "el Distrito de Columbia"}


def region(towns: list[dict], lang: str = "en") -> str:
    """Where the live towns are, for the About page: their state when there's one, New England when they're all
    in it, their Census region when they share one, or else the United States."""
    names = REGION_NAMES[lang]
    states = {t["state_abbr"]: t["state"] for t in towns}
    if len(states) == 1:
        abbr, name = next(iter(states.items()))
        return STATE_NAMES_ES.get(abbr, name) if lang == "es" else name
    if states and set(states) <= NEW_ENGLAND:
        return names["New England"]
    regions = {REGION_OF.get(abbr) for abbr in states}
    return names[regions.pop()] if len(regions) == 1 and None not in regions else names[""]


def about_page(template: str, towns: list[dict], now: datetime, lang: str, support: str) -> str:
    """The About page (home/about.html, or home/about.es.html): its {towns}, {boards} and {region} filled from
    the live towns, the same figures() as the homepage's glance. The words around the boards, between their
    markers, are left out while the glance leaves the boards out; the support link's, without one."""
    found = figures(towns, now)
    where = escape(region(towns, lang))
    if where.startswith("el "):
        template = template.replace("de {region}", "del {region}")
        where = where[3:]
    page = template.replace("{towns}", f"{found['towns']:,}").replace("{region}", where)
    if "boards" in found:
        page = re.sub(r"<!-- /?boards -->", "", page).replace("{boards}", f"{found['boards']:,}")
    else:
        page = re.sub(r"<!-- boards -->.*?<!-- /boards -->", "", page, flags=re.S)
    if support:
        page = re.sub(r"<!-- /?support-line -->", "", page).replace("{support_url}", escape(support))
    else:
        page = re.sub(r"<!-- support-line -->.*?<!-- /support-line -->", "", page, flags=re.S)
    if left := re.findall(r"\{(?:towns|boards|region|support_url)\}", page):
        raise SystemExit(f"The About page ({lang}) has a placeholder left in it: {left[0]}")
    return page


def card_news(town: dict, now: datetime) -> str:
    """What a town's card says of it: its meetings this week (as its own home page counts them, the
    next COMING_DAYS days), when it has any."""
    if n := coming(town, now):
        return f'<span class="news">{plural(n, "meeting this week", "meetings this week")}</span>'
    return ""


def town_cards(towns: list[dict], indent: str, now: datetime) -> str:
    items = "".join(
        f'\n{indent}  <li><a href="{escape(t["url"])}"><span class="name">{escape(t["town"])}</span>'
        f'<span class="domain">{escape(t["domain"])}</span>{card_news(t, now)}</a></li>' for t in towns)
    return f'\n{indent}<ul class="town-cards">{items}\n{indent}</ul>'


def town_list(towns: list[dict], indent: str, more: str = "") -> str:
    """A state's towns on the homepage: each one's name, linking its site; then `more`, a last item."""
    items = "".join(f'\n{indent}  <li><a href="{escape(t["url"])}">{escape(t["town"])}</a></li>' for t in towns)
    return f'\n{indent}<ul class="town-list">{items}{more}\n{indent}</ul>'


def has_page(towns_in_state: int, network_towns: int) -> bool:
    return towns_in_state >= STATE_PAGE_AT or network_towns >= INDEX_AT


def shown_towns(towns: list[dict]) -> list[dict]:
    """The SHOWN_PER_STATE most populous towns, in alphabetical order."""
    largest = sorted(towns, key=lambda t: (-t["population"], t["town"]))[:SHOWN_PER_STATE]
    return sorted(largest, key=lambda t: t["town"])


def state_index(towns: list[dict]) -> str:
    """A large network's homepage: each state, how many towns, and a link to its page."""
    items = "".join(f'\n          <li><a href="{abbr}/"><span class="name">{escape(state)}</span> '
                    f'<span class="count">{plural(len(ts), "town", "towns")}</span></a></li>'
                    for state, abbr, ts in by_state(towns))
    return f'\n        <ul class="state-index">{items}\n        </ul>'


def states_html(towns: list[dict]) -> str:
    """Every state the same way: its name and how many towns, its towns' names, and, for a state with
    its own page, a link to it."""
    if len(towns) >= INDEX_AT:
        return state_index(towns)
    parts = []
    for state, abbr, ts in by_state(towns):
        count = plural(len(ts), "town", "towns")
        shown, more = ts, ""
        if has_page(len(ts), len(towns)):
            shown = shown_towns(ts)
            # The last item of the list, as one more name; the state's name is read out with it, not shown.
            more = (f'\n            <li class="more"><a href="{abbr}/">+ {len(ts) - len(shown)} more'
                    f'<span class="visually-hidden"> {escape(state)} towns</span></a></li>')
        parts.append(f'\n        <section class="state" aria-labelledby="state-{abbr}">\n'
                     f'          <h3 id="state-{abbr}">{escape(state)} <span class="count">{count}</span></h3>'
                     f'{town_list(shown, "          ", more)}\n'
                     f'        </section>')
    return "".join(parts)


def data_html(towns: list[dict]) -> str:
    """The open data page's table: each town's Data page (named for the town) and its export, the
    engine's /data/meetings.json."""
    rows = "".join(
        f'\n          <tr><th scope="row"><a href="{escape(t["url"])}/data/">{escape(t["town"])}, {escape(t["state_abbr"].upper())}</a></th>'
        f'<td><a href="{escape(t["url"])}/data/meetings.json">meetings.json</a></td></tr>' for t in towns)
    return ('\n      <div class="table-scroll" role="region" aria-labelledby="data-caption" tabindex="0">'
            '\n        <table>\n          <caption id="data-caption">Each town\'s file</caption>'
            '\n          <thead><tr><th scope="col">Town and its Data page</th><th scope="col">Download</th></tr></thead>'
            f'\n          <tbody>{rows}\n          </tbody>\n        </table>\n      </div>')


def support_url(root: Path) -> str:
    """The network's support link, [site] support_url in defaults/network.toml, or "" if it has none."""
    path = root / "defaults" / "network.toml"
    if not path.exists():
        return ""
    url = tomllib.loads(path.read_text(encoding="utf-8")).get("site", {}).get("support_url", "")
    return url.strip() if isinstance(url, str) else ""


def with_support(page: str, url: str) -> str:
    """The page with its footer's <!-- support --> marker made the support link, in the page's language, or its
    line taken out."""
    if url:
        label = "Apoye a Publick" if '<html lang="es"' in page else "Support Publick"
        return page.replace("<!-- support -->", f'<li><a href="{escape(url)}">{label}</a></li>')
    return re.sub(r"[ \t]*<!-- support -->\n?", "", page)


def fill(page: str, name: str, block: str, source: str) -> str:
    pattern = re.compile(rf"(<!-- towns:{name} -->).*?(<!-- /towns:{name} -->)", re.S)
    if not pattern.search(page):
        raise SystemExit(f"{source} has no <!-- towns:{name} --> ... <!-- /towns:{name} --> markers")
    return pattern.sub(lambda m: m.group(1) + block + "\n        " + m.group(2), page)


def render(page: str, root: Path, now: datetime | None = None, live: list[dict] | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    live = live_towns(root) if live is None else live
    block = glance_html(live, now) + states_html(live)
    return fill(page, "live", block, "home/index.html")


def state_pages(template: str, root: Path, now: datetime | None = None) -> dict[str, str]:
    """The page for each state with STATE_PAGE_AT towns or more, or for every state once the network has
    INDEX_AT towns, by its folder (its abbreviation)."""
    now = now or datetime.now(timezone.utc)
    pages = {}
    live = live_towns(root)
    for state, abbr, ts in by_state(live):
        if not has_page(len(ts), len(live)):
            continue
        page = template.replace("{state}", escape(state)).replace("{abbr}", abbr)
        page = page.replace("{count}", plural(len(ts), "town", "towns"))
        pages[abbr] = fill(page, "state", town_cards(ts, "        ", now), "home/state.html")
    return pages


def sitemap_entry(tag: str, loc: str, updated: str | None) -> str:
    return f"  <{tag}><loc>{loc}</loc>" + (f"<lastmod>{updated}</lastmod>" if updated else "") + f"</{tag}>"


def sitemap_index(towns: list[dict], today: date, built: datetime | None = None) -> str:
    """The network's sitemap: this site's own, then each live town's, each dated by the day its site was
    last published, so a crawler rereads only the sitemaps that changed since it last looked. With `built`, when
    the build started, before it read any town's record, in a comment (BUILT): network.yml's home check
    (home_behind.py) rebuilds only for a town launched after it."""
    entries = [sitemap_entry("sitemap", f"{SITE}/sitemap-home.xml", newest(towns, today).isoformat())]
    entries += [sitemap_entry("sitemap", f"{t['url']}/sitemap.xml", t["updated"]) for t in towns]
    stamp = f"<!-- {BUILT} {built.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} -->\n" if built else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + stamp + '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(entries) + "\n</sitemapindex>\n")


def newest(towns: list[dict], today: date) -> date:
    """The day a town's site was last published, or today if none has been: when the homepage, which lists
    the towns and their coming meetings, last changed, as near as is known."""
    days = [date.fromisoformat(t["updated"]) for t in towns if t["updated"]]
    return min(max(days), today) if days else today


def sitemap(states: list[str], today: date, towns: list[dict] = ()) -> str:
    """This site's pages: the homepage, dated by the newest town's publication (today's date on every build
    would be a date crawlers learn to ignore), and each state's page, which changes only when a town is
    added: it has no date, as the day it last changed isn't known."""
    entries = [f"  <url><loc>{SITE}/</loc><lastmod>{newest(towns, today).isoformat()}</lastmod></url>"]
    entries += [f"  <url><loc>{SITE}/{abbr}/</loc></url>" for abbr in sorted(states)]
    entries.append(f"  <url><loc>{SITE}/data/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/coverage/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/bot/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/mcp-server/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/mcp-server/recipes/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/privacy/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/terms/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/about/</loc></url>")
    entries.append(f"  <url><loc>{SITE}/es/about/</loc></url>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(entries) + "\n</urlset>\n")


def llms_txt(towns: list[dict], summary: str) -> str:
    """publick.org/llms.txt (llmstxt.org): the network in a few lines, for a language model or an agent reading
    it. Below INDEX_AT towns, each town's site; from INDEX_AT on, as the homepage does, each state's page, which
    lists its towns. Nothing in it is dated."""
    text = ["# Publick", "", f"> {summary}", "",
            ("Each town's site publishes its public meetings, with the agendas and minutes as they were posted. "
             "Where a site has summaries, they're written by a language model, labeled as such, and link what they "
             "summarize, which is the record."), "",
            "## Network", "",
            f"- [Open data]({SITE}/data/): every town's Data page and its meetings.json",
            (f"- [Coverage map]({SITE}/coverage/): what Publick's archive holds for every city and town in each state, "
             "with each state's sources as CSV"),
            f"- [Sitemap]({SITE}/sitemap.xml): every town's sitemap",
            (f"- [Meetings MCP server]({SITE}/mcp-server/): every town's meetings for an AI assistant, read-only, "
             f"at {SITE}/mcp (one state's at {SITE}/mcp/<state>, one town's at its site's /mcp)"), ""]
    if len(towns) >= INDEX_AT:
        text += ["## States", "", *(f"- [{state}]({SITE}/{abbr}/): {plural(len(ts), 'town', 'towns')}"
                                    for state, abbr, ts in by_state(towns)), ""]
    elif towns:
        text += ["## Towns", "", *(f"- [{t['town']}, {t['state_abbr'].upper()}]({t['url']}/): {t['name']}, with its "
                                   "meetings as JSON at /data/meetings.json" for t in towns), ""]
    text += ["## Optional", "", f"- [About Publick]({SITE}/about/)", f"- [How Publick reads town websites]({SITE}/bot/)", f"- [Privacy]({SITE}/privacy/)",
             f"- [Terms of use]({SITE}/terms/)", ""]
    return "\n".join(text)


def description(page: str) -> str:
    """The homepage's meta description, as text: llms.txt's summary line."""
    found = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', page)
    if not found or not found.group(1).strip():
        raise SystemExit('home/index.html has no <meta name="description" content="...">: llms.txt\'s summary is it.')
    return " ".join(html.unescape(found.group(1)).split())

def coverage_page(template: str, root: Path) -> str:
    """The coverage map page (home/coverage/index.html) with its states: one for each shape file under
    home/coverage/geometry/ (written by scripts/build_coverage_geometry.py), so a state is on the map once its
    shapes are, and nothing here lists them by hand."""
    states = sorted(p.stem for p in (root / "home" / "coverage" / "geometry").glob("*.json"))
    if 'data-states=""' not in template:
        raise SystemExit('home/coverage/index.html has no data-states="" to fill')
    files = re.search(r'data-files="([^"]+)"', template)
    placeholder = '<ul id="csv-links" class="csv" data-csv-links></ul>'
    if not files or placeholder not in template:
        raise SystemExit('home/coverage/index.html has no data-files="..." or no empty csv-links list to fill')
    base = files.group(1).rstrip("/") + "/"
    # The CSV links are in the page itself, so they work without the script (its noscript text points to them);
    # the script only swaps each link's text for the state's name.
    links = "".join(f'\n      <li data-csv="{escape(c)}"><a href="{escape(base)}{escape(c)}.csv">{escape(c.upper())}</a></li>'
                    for c in states)
    page = template.replace('data-states=""', f'data-states="{" ".join(states)}"', 1)
    return page.replace(placeholder, f'<ul id="csv-links" class="csv">{links}\n      </ul>', 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="folder to write the pages to")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--runs-pending", action="store_true",
                        help="the daily runs' queue held towns before this build started: their records are still to "
                             "come, so the status page is due to be built again (home-check.json)")
    args = parser.parse_args()
    # Before any town's record is read: a town launched after this may not be in the build (home_behind.py).
    started = datetime.now(timezone.utc)
    source = args.root / "home"
    out = args.out if args.out.is_absolute() else args.root / args.out
    if out.resolve() == source.resolve():
        raise SystemExit("--out must be a new folder, not home/: the pages are built from home/'s templates")
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(source, out, ignore=shutil.ignore_patterns("state.html", "data.html", "about.html", "about.es.html"))
    # The homepage and the About page from the same towns, so their figures agree.
    live = live_towns(args.root)
    (out / "index.html").write_text(render((source / "index.html").read_text(encoding="utf-8"), args.root, live=live),
                                    encoding="utf-8")
    states = state_pages((source / "state.html").read_text(encoding="utf-8"), args.root)
    for abbr, page in states.items():
        (out / abbr).mkdir(parents=True, exist_ok=True)
        (out / abbr / "index.html").write_text(page, encoding="utf-8")
    (out / "data").mkdir(parents=True, exist_ok=True)
    (out / "data" / "index.html").write_text(
        fill((source / "data.html").read_text(encoding="utf-8"), "data", data_html(live_towns(args.root)), "home/data.html"),
        encoding="utf-8")
    (out / "coverage" / "index.html").write_text(
        coverage_page((source / "coverage" / "index.html").read_text(encoding="utf-8"), args.root), encoding="utf-8")
    today = datetime.now(timezone.utc).date()
    url = support_url(args.root)
    for lang, template, folder in (("en", "about.html", out / "about"), ("es", "about.es.html", out / "es" / "about")):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "index.html").write_text(
            about_page((source / template).read_text(encoding="utf-8"), live, started, lang, url), encoding="utf-8")
    (out / "sitemap-home.xml").write_text(sitemap(list(states), today, live), encoding="utf-8")
    (out / "sitemap.xml").write_text(sitemap_index(live, today, started), encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n", encoding="utf-8")
    (out / "llms.txt").write_text(llms_txt(live, description((source / "index.html").read_text(encoding="utf-8"))),
                                  encoding="utf-8")
    (out / HOME_CHECK).write_text(
        json.dumps(home_check(len(town_folders(args.root)), len(live), started, args.runs_pending)) + "\n",
        encoding="utf-8")
    for page in out.rglob("*.html"):
        text = page.read_text(encoding="utf-8")
        if "<!-- support -->" in text:
            page.write_text(with_support(text, url), encoding="utf-8")
    print(f"Wrote {out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
