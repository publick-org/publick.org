"""Build the network status page, publick.org/status/: every town's last daily run and data sources.

Each daily run that fetches a town's data writes its result to the town's
data/run.json (the engine's pipeline/network.py), and commits it with the
data: when the run finished, which steps failed, and each data source's
freshness (the engine's pipeline/freshness.py). This page puts every town's
record side by side, so a broken source shows here the morning it breaks,
not only in the run's email.

The page is public, for the towns' readers: it says which data on a site may
be out of date, in plain words, and leaves the run's internals (commands,
errors, timings) to the run's summary on GitHub Actions. A site has "some data
delayed" when a daily step of its last run failed or a source is behind, and
is "not updated" when it has had no daily run for LATE_HOURS. A source whose
site answered with a browser check or a network block (the engine's
pipeline/browser_checks.py marks its freshness row with "browser_check" or
"network_block") is "blocked by a source": its own status, counted apart in the
summary line, since it isn't Publick's own delay. Its row's note says who
blocked automated readers, Publick included, and since when, and a step whose
refused hosts are all on such a row isn't listed again as an update that didn't
finish. A site with a refused source and any
other problem is "some data delayed", with both noted. Figures that are
published monthly or yearly (FIGURE_STEPS) are behind only when newer figures
should have been published by now; a failed check of one isn't shown here, since
the site still has the latest figures (the engine reports repeated failures as
alerts).

Each town's section also gives its meetings of the last four weeks with a
recording found, and says when its governing body, or any of its meetings, had
none (the engine's pipeline/recording_share.py, from the run record). That is
shown, never counted toward the town's status: a town whose council isn't
recorded isn't delayed.

It also says when the share of a town's agendas and minutes of the last week
that couldn't be read in full jumped above its own earlier share (the engine's
network.read_failure_notes(), from the run record's counts): one rule for every
town, from its own numbers. That is shown too, never counted toward its status:
the data still arrives, and the summaries may miss some of it.

It never shows what running the network costs or how much data it keeps:
those aren't for the towns' readers.

The page's last-daily-run meta tag is when the most recent town's daily run
finished; the publick-scheduler Worker reads it to tell when the network's
runs have stopped altogether.

    PYTHONPATH=../publick-engine python scripts/build_status.py --out _home
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

# Each town's config as the engine reads it, over the network's shared settings (defaults/network.toml,
# defaults/states/<st>.toml): the engine is on PYTHONPATH, as for building a town.
from pipeline.config import read_config
# The network's support link in the footer, as on the homepage's other pages (scripts/build_home.py).
from build_home import support_url, with_support
try:
    # A town's run record with the publish since (published.json), from its folder or the town data bucket.
    from pipeline.network import run_record
except ImportError:  # An engine from before run_record(): its run.json alone, which it rewrote on a publish.
    def run_record(root: Path, name: str) -> dict:
        path = root / "towns" / name / "data" / "run.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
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


# Each town's meetings of the last four weeks with a recording found, from its run record ("recording_share").
from pipeline import recording_share
try:
    # What the page says of a town whose share of documents that couldn't be read jumped, from its run record.
    from pipeline.network import read_failure_notes
except ImportError:  # An engine from before the counts: nothing to say.
    def read_failure_notes(record: dict | None) -> list[str]:
        return []
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
# Each town runs once a day; a record older than this means its run didn't happen or didn't finish.
LATE_HOURS = 30
# The page's own times are in the network's time zone; each town's, in its own.
NETWORK_TZ = ZoneInfo("America/New_York")

LABELS = {"ok": "Up to date", "attention": "Some data delayed", "blocked": "Blocked by a source",
          "late": "Not updated", "none": "Not started"}
# The kinds of refusal the engine keeps apart from a broken reader: its freshness row's field, and the failed
# step's error_kind (the engine's pipeline/browser_checks.py).
REFUSALS = ("browser_check", "network_block")

# What each step of the daily update brings to a town's site, in a reader's words. A step not named
# here is internal; its failure is reported only as part of the update not finishing.
STEP_DATA = {
    "Fetch meetings": "meeting calendar",
    "Fetch minutes": "meeting minutes",
    "Fetch School Committee documents": "School Committee agendas and minutes",
    "Summarize agendas": "agenda and minutes summaries",
    "Fetch tax bill": "tax bill figures",
    "Fetch unemployment": "unemployment rate",
    "Fetch school figures": "school figures",
    "Fetch budget figures": "budget figures",
    "Fetch housing figures": "housing figures",
    "Fetch building permits": "building permits",
    "Fetch 311 requests": "311 requests",
    "Compute 311 scorecard": "311 figures",
}
# Steps that fetch figures published monthly or yearly. The engine judges these by the period their data
# covers, so a failed check isn't news for readers unless the figures fall behind (a source row says so).
FIGURE_STEPS = {"Fetch tax bill", "Fetch unemployment", "Fetch school figures", "Fetch budget figures",
                "Fetch housing figures"}
# Steps that put the day's build on the site. If one fails, the site keeps the version before.
PUBLISH_STEPS = ("Build site", "Check site", "Publish site")


def when(stamp: str | None, tz: ZoneInfo) -> str:
    """'Sep 29, 2026, 5:40 a.m. EDT', or a dash for no time."""
    if not stamp:
        return "–"
    t = datetime.fromisoformat(stamp).astimezone(tz)
    hour = t.strftime("%I").lstrip("0")
    return f"{t:%b} {t.day}, {t.year}, {hour}:{t:%M} {'a.m.' if t.hour < 12 else 'p.m.'} {t:%Z}"


def load_towns(root: Path) -> list[dict]:
    towns = []
    for folder in sorted((root / "towns").iterdir()):
        configs = list((folder / "config").glob("*.toml")) if folder.is_dir() else []
        if len(configs) != 1:
            continue
        record = run_record(root, folder.name)
        # A town not yet launched has no site to report on.
        if not is_launched(root, folder.name, record):
            continue
        config = read_config(configs[0], root)
        towns.append({"folder": folder.name, "name": config["site"]["name"],
                      "url": f"https://{config['site']['domain']}", "domain": config["site"]["domain"],
                      "place": f"{config['town']['name']}, {config['town']['state']}",
                      "tz": ZoneInfo(config["site"].get("timezone", "America/New_York")),
                      "record": record or None})
    return towns


def last_run(record: dict) -> str:
    return record.get("finished_at") or record["started_at"]


def refused(row: dict) -> bool:
    """Whether a source row is behind because its site refused Publick (a browser check or a network block)."""
    return row["stale"] and any(row.get(kind) for kind in REFUSALS)


def refused_hosts(step: dict) -> set[str]:
    """The hosts a failed step was refused by or held back from, from the addresses its result keeps."""
    urls = [u for kind in REFUSALS for key in (kind, f"{kind}_held") for u in (step.get(key) or [])]
    return {urlsplit(u).hostname or "" for u in urls if isinstance(u, str)} - {""}


def covered(step: dict, sources: list[dict]) -> bool:
    """Whether a step failed only because sites refused it whose rows say so: every request that failed it was a
    refusal (its fetch_errors), it didn't stop at its timeout, and every host that refused it is one a marked row
    names. The engine gives a step that met any refusal the refusal's error_kind, even if it also timed out or
    another request failed, so those are looked at here. A step refused by a host no row names (a first refusal,
    not yet held), or with no refused hosts recorded, is still said as a step that didn't finish."""
    if step.get("error_kind") not in REFUSALS:
        return False
    errors = step.get("fetch_errors") or []
    if any(not isinstance(e, dict) or e.get("kind") not in REFUSALS for e in errors):
        return False
    if "stopped after" in (step.get("error") or ""):
        return False
    hosts = refused_hosts(step)
    marked = {h for r in sources if refused(r) for kind in REFUSALS
              for h in ((r.get(kind) or {}).get("hosts") or [])}
    return bool(hosts) and hosts <= marked


def issues(record: dict, tz: ZoneInfo) -> list[str]:
    """What a reader of the town's site should know about its last update, in plain words."""
    other, blocked = sorted_issues(record, tz)
    return other + blocked


def sorted_issues(record: dict, tz: ZoneInfo) -> tuple[list[str], list[str]]:
    """What a reader of the town's site should know about its last update, in plain words: the town's own
    delays, and the sources whose sites have blocked automated readers, Publick included.

    This page is public: it names the data affected, never the run's internals (commands, errors,
    timings). Those are in the run's summary on GitHub Actions. A step that failed because a site refused it
    is said by its source's row, which the engine marks, so it isn't said again as a step that failed; a run
    record from before those marks says it as before.
    """
    found, blocked = [], []
    sources = record.get("sources") or []
    fetch_steps = (record.get("update") or {}).get("steps", [])
    failed = [s["name"] for s in fetch_steps if not s["ok"] and s["name"] not in FIGURE_STEPS
              and not covered(s, sources)]
    for name in failed:
        if name in STEP_DATA:
            found.append(f"The {STEP_DATA[name]} couldn't be checked for changes in the latest daily update.")
    internal = any(name not in STEP_DATA for name in failed) or (
        not fetch_steps and any(s["name"] == "Fetch new data" and not s["ok"] for s in record.get("steps", [])))
    if internal:
        found.append("Part of the latest update didn't finish.")
    if any(s["name"] in PUBLISH_STEPS and not s["ok"] for s in record.get("steps", [])):
        found.append("The latest update couldn't be put on the site, so it shows the version from before.")
    for r in sources:
        if not r["stale"]:
            continue
        if refused(r):
            blocked.append(f"{r['label']}: {r['behind']}." if r.get("behind") else f"{r['label']}: blocked.")
        elif "waiting_count" in r:
            n = r["waiting_count"]
            found.append(f"{n} agenda{'s' if n != 1 else ''} or minutes {'are' if n != 1 else 'is'} "
                         f"waiting for a summary.")
        elif r.get("behind") and r["behind"] != "no data yet":
            found.append(f"{r['label']}: {r['behind']}.")
        elif r["updated_at"]:
            found.append(f"{r['label']}: last updated {when(r['updated_at'], tz)}, later than expected.")
        else:
            found.append(f"{r['label']}: no data yet.")
    if record.get("stale") and not record.get("sources"):
        found.append("Some data is older than expected.")
    return found, blocked


def status(town: dict, now: datetime) -> str:
    record = town["record"]
    if record is None:
        return "none"
    if (now - datetime.fromisoformat(last_run(record))).total_seconds() > LATE_HOURS * 3600:
        return "late"
    other, blocked = sorted_issues(record, town["tz"])
    return "attention" if other else "blocked" if blocked else "ok"


def badge(state: str, text: str | None = None) -> str:
    return f'<span class="badge badge-{state}">{text or LABELS[state]}</span>'


def table(caption_id: str, caption: str, head: list[str], rows: list[list[str]]) -> str:
    """A table in a scrolling region of its own, so a wide one never widens the page on a phone."""
    ths = "".join(f'<th scope="col">{h}</th>' for h in head)
    body = "".join("<tr>" + f'<th scope="row">{r[0]}</th>' + "".join(f"<td>{c}</td>" for c in r[1:]) + "</tr>"
                   for r in rows)
    return (f'<div class="table-scroll" role="region" aria-labelledby="{caption_id}" tabindex="0">\n'
            f'<table>\n<caption id="{caption_id}">{caption}</caption>\n'
            f'<thead><tr>{ths}</tr></thead>\n<tbody>{body}</tbody>\n</table>\n</div>')


def notes(t: dict, state: str) -> list[str]:
    record = t["record"]
    if record is None:
        return ["Daily updates haven't started for this site yet."]
    found = issues(record, t["tz"])
    if state == "late":
        found = [f"No update since {when(last_run(record), t['tz'])}. The site still works, with the data it "
                 "had then.", *found]
    return found


def summary_table(towns: list[dict], states: dict) -> str:
    rows = []
    for t in towns:
        found = notes(t, states[t["folder"]]) if states[t["folder"]] != "ok" else []
        note = ('<ul class="plain">' + "".join(f"<li>{escape(n)}</li>" for n in found) + "</ul>") if found else "–"
        counts = (t["record"] or {}).get("recording_share")
        rows.append([f'<a href="#{t["folder"]}">{escape(t["name"])}</a>', badge(states[t["folder"]]),
                     when(t["record"] and last_run(t["record"]), t["tz"]),
                     recording_share.fraction(counts["all"]) if counts else "–", note])
    return table("towns-caption", "Every site", ["Site", "Status", "Last updated", f"Recording found, {recording_share.WINDOW_DAYS // 7} weeks",
                                                 "Notes"], rows)


def town_section(t: dict, state: str) -> str:
    record, folder = t["record"], t["folder"]
    parts = [f'<section class="town-status town-status-{state}" id="{folder}" aria-labelledby="{folder}-heading">',
             f'<h2 id="{folder}-heading">{escape(t["name"])} {badge(state)}</h2>',
             f'<p class="town-place">{escape(t["place"])} · <a href="{escape(t["url"])}">{escape(t["domain"])}</a></p>']
    if record is not None:
        parts.append(f"<p>Last updated {when(last_run(record), t['tz'])}.</p>")
        # The town's meetings recorded: shown, never counted toward its status, which is about whether data
        # is arriving. A town whose council isn't recorded isn't delayed.
        counts = record.get("recording_share")
        line = recording_share.status_line(counts)
        if line:
            parts.append(f"<p>{escape(line)}</p>")
        parts += [f'<p class="small">{escape(n)}</p>' for n in recording_share.status_notes(counts)]
        # Documents that couldn't be read in full: shown, never counted toward its status, as recordings aren't.
        parts += [f'<p class="small">{escape(n)}</p>' for n in read_failure_notes(record)]
    found = notes(t, state)
    if state == "none":
        parts.append(f"<p>{escape(found[0])}</p>")
    elif found:
        items = "".join(f"<li>{escape(n)}</li>" for n in found)
        parts.append(f'<ul class="problems" aria-label="Notes on {escape(t["name"])}">{items}</ul>')

    if record and record.get("sources"):
        rows = []
        for r in record["sources"]:
            if "waiting_count" in r:
                result = badge("attention" if r["stale"] else "ok",
                               f"{r['waiting_count']} waiting" if r["waiting_count"] else "None waiting")
            elif refused(r):
                result = badge("blocked", "Blocked")
            else:
                result = badge("attention", "Delayed") if r["stale"] else badge("ok")
            if r.get("max_days"):
                expected = f"Every {r['max_days']} day{'s' if r['max_days'] != 1 else ''}"
            else:
                expected = escape(r.get("next") or "–")
            rows.append([escape(r["label"]), result, escape(r.get("latest") or "–"), when(r["updated_at"], t["tz"]),
                         expected])
        parts.append(table(f"{folder}-sources", f"Data on {escape(t['name'])}",
                           ["Data", "Status", "Latest", "Last checked", "Next expected"], rows))
    parts.append("</section>")
    return "\n".join(parts)


def render(towns: list[dict], now: datetime) -> str:
    states = {t["folder"]: status(t, now) for t in towns}
    counts = {s: sum(1 for v in states.values() if v == s) for s in LABELS}
    tally = ", ".join(f"{counts[s]} {LABELS[s].lower()}" for s in LABELS if counts[s])
    headline = (f"{len(towns)} site{'s' if len(towns) != 1 else ''}: {tally}." if towns else "No sites yet.")
    sections = "\n\n".join(town_section(t, states[t["folder"]]) for t in towns)
    # Run records are written only by runs that fetch: the daily runs, and manual ones.
    finished = [datetime.fromisoformat(last_run(t["record"])) for t in towns if t["record"]]
    last_daily = max(finished).astimezone(timezone.utc).isoformat(timespec="seconds") if finished else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Network status: Publick</title>
  <meta name="description" content="Whether each Publick site's data is up to date.">
  <meta name="robots" content="noindex">
  <meta name="last-daily-run" content="{last_daily}">
  <link rel="canonical" href="https://publick.org/status/">
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'none'; style-src 'self'; img-src 'self' data:; font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'none'">
  <meta name="color-scheme" content="light">
  <meta name="theme-color" content="#faf7f0">
  <link rel="preload" href="../fonts/public-sans-400.woff2" as="font" type="font/woff2" crossorigin>
  <link rel="preload" href="../fonts/source-serif-4-700.woff2" as="font" type="font/woff2" crossorigin>
  <link rel="icon" href="../favicon.svg" type="image/svg+xml">
  <link rel="icon" href="../favicon-96.png" type="image/png" sizes="96x96">
  <link rel="icon" href="../favicon-32.png" type="image/png" sizes="32x32">
  <link rel="apple-touch-icon" href="../apple-touch-icon.png">
  <link rel="stylesheet" href="../css/site.css">
</head>
<body>
  <a class="skip-link" href="#main">Skip to main content</a>

  <header class="site-header">
    <div class="wrap">
      <div class="masthead">
        <p class="brand"><a href="../"><img src="../favicon.svg" alt="" width="44" height="44"> Publick</a></p>
        <p class="masthead-line">Your town's public record, every day.</p>
      </div>
    </div>
  </header>

  <main id="main" tabindex="-1">
    <div class="wrap">
      <h1 class="page-title">Network status</h1>
      <p class="lede">Whether each Publick site's data is up to date. {headline}</p>
      <p>Each site collects its town's meetings and requests once a day, early in the morning, and checks for new figures that are published monthly or yearly (tax bills, budgets, school results, unemployment) weekly or monthly. When a daily source stops updating, a day's update doesn't finish, or new figures are later than usual, it shows here, and the site keeps showing the last data it had. A site whose source has blocked automated readers, Publick included, is listed as blocked by a source, with who blocked them and since when.</p>
      <p class="small">This page was last updated {when(now.isoformat(), NETWORK_TZ)}. Seen something out of date that isn't listed? Write to <a href="mailto:hello@publick.org">hello@publick.org</a>.</p>

      {summary_table(towns, states)}

{sections}

    </div>
  </main>

  <footer class="site-footer">
    <div class="wrap">
      <p class="footer-brand">Publick</p>
      <ul class="footer-links">
        <li><a href="../">publick.org</a></li>
        <li><a href="../about/">About</a></li>
        <li><a href="mailto:hello@publick.org">hello@publick.org</a></li>
        <li><a href="../privacy/">Privacy</a></li>
        <li><a href="../terms/">Terms</a></li>
        <li><a href="https://github.com/publick-org">Source code on GitHub</a></li>
        <!-- support -->
      </ul>
    </div>
  </footer>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="the homepage's built folder; the page goes in status/")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--now", type=datetime.fromisoformat, help="the time to report as now (for testing)")
    args = parser.parse_args()
    out = (args.out if args.out.is_absolute() else args.root / args.out) / "status"
    now = args.now or datetime.now(timezone.utc)
    out.mkdir(parents=True, exist_ok=True)
    page = with_support(render(load_towns(args.root), now), support_url(args.root))
    (out / "index.html").write_text(page, encoding="utf-8")
    print(f"Wrote {out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
