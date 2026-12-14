#!/usr/bin/env python3
"""The document archive run's report: each town whose archive holds nothing, whose run got nothing, or whose
listing pass is incomplete, and why.

archive.yml's town jobs keep each town's summary (the engine's pipeline/document_archive.py prints it as JSON) in
<folder>/<town folder>.out; this reads them and writes the towns to look at to the job's step summary, with one
warning that counts them by reason. It never fails the run: a town whose host refuses the reader is a fact about
that host, not a broken run. The towns are the plan job's (TOWNS, its JSON list of jobs, each a comma-separated list
of town folders), so a town whose job left no summary (its run failed, or its data couldn't be pulled) is listed
too.

A town is listed when its archive keeps no document (the summary's "kept", from engines that give it), with each
reason that applies:
  nothing to fetch  its listings link no agenda or minutes its data doesn't already hold
  refused           the host refused the reader (a browser check, a network block, a vendor with no turn free)
  linked only       the links are to a portal the town's reader doesn't download from
  failing           links that failed, to be tried again on a later run
  given up          links that failed on every try
  vendor limited    links to a vendor the network limits (workers/vendor-limits.json), not asked this run
  other             none of these: its summary's counts say more
or when this run archived nothing because the host refused the reader, whatever the archive keeps. A town still
downloading (more_now) isn't listed for being empty. A town with no summary is listed with the run's first error
for it, where there is one.

A town is also listed, whatever the archive keeps, when its listing pass (the engine's pipeline/archive_listing.py)
hasn't read every one of its readers back to the archive's since (the summary's "listing_complete" is false: a step
failed, timed out or wasn't run), as "listing incomplete", with the steps that didn't succeed and their errors. The
steps come from the "::warning::Listing <town>: <step>: <error>" lines the engine prints for a pass it ran this run
(an error of more than one line goes on in the lines after its own, up to the next "::" line, or is one line with
GitHub's escapes for a line break, %0A);
a pass from an earlier run printed none here (its steps are in the archive's archive/listing.json, which this job
doesn't read), so the town is listed without them. A summary from an engine without the listing pass has no
"listing_complete" and isn't listed for it, nor one whose town has no listing yet (null).

  python3 .github/scripts/archive-report.py <folder>     (TOWNS and GITHUB_STEP_SUMMARY in the environment)
  python3 .github/scripts/archive-report.py --self-test  (checks the reasons on made-up summaries; exits 1 on a fault)
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

# The step summary's size at most, in bytes (GitHub keeps a step summary of up to 1 MiB): rows past it are
# counted, not shown. The warning counts every town.
MAX_BYTES = 900_000
COLUMNS = ("kept", "archived", "wanted", "refused", "linked_only", "skipped", "failed", "retry_later", "given_up",
           "data_from", "listed_from")
# The engine's line for a listing step that didn't succeed (pipeline/document_archive.py main):
# "::warning::Listing <town slug>: <step>: <error>".
LISTING_STEP = re.compile(r"::warning::Listing [^:]+: ([^:]+): (.*)")
# A town's listing steps shown at most, each error's lines shown at most (the rest are counted), and each line at
# most, in characters.
MAX_STEPS, MAX_LINES, MAX_ERROR = 5, 3, 120
# GitHub's escapes in a workflow command's message (a line break written as %0A), undone in this order.
UNESCAPE = (("%0D", "\r"), ("%0A", "\n"), ("%25", "%"))


def output_of(path: Path) -> str | None:
    """A town's output, or None when it can't be read. Read once: it holds the readers' output too, and can be large."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def summary_of(text: str | None) -> dict | None:
    """The run's JSON summary in a town's output, or None: it begins at a line that is "{"."""
    if text is None:
        return None
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.rstrip("\r\n") == "{":
            try:
                found, _ = json.JSONDecoder().raw_decode("".join(lines[i:]))
            except ValueError:
                continue
            if isinstance(found, dict) and "wanted" in found:
                return found
    return None


def number(summary: dict, key: str) -> int:
    value = summary.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def reasons(summary: dict | None) -> list[str]:
    """Why a town is listed, or [] when it isn't."""
    if summary is None:
        return ["no summary"]
    found = archive_reasons(summary)
    # False only: absent before the engine's listing pass, null for a town with no listing yet.
    if summary.get("listing_complete") is False:
        found.append("listing incomplete")
    return found


def archive_reasons(summary: dict) -> list[str]:
    """Why a town is listed for what its archive keeps or this run got, or []."""
    kept = summary.get("kept")
    refused, archived = number(summary, "refused"), number(summary, "archived")
    if kept is None or (isinstance(kept, int) and kept > 0):
        return ["refused"] if refused and not archived else []
    if summary.get("more_now"):
        return []
    found = []
    if refused:
        found.append("refused")
    if number(summary, "linked_only"):
        found.append("linked only")
    if number(summary, "failed") or number(summary, "retry_later"):
        found.append("failing")
    if number(summary, "given_up"):
        found.append("given up")
    if number(summary, "skipped"):
        found.append("vendor limited")
    if not found:
        found.append("other" if number(summary, "wanted") else "nothing to fetch")
    return found


def first_error(text: str | None) -> str | None:
    """The first ::error:: line a town's output has, without its marker, or None."""
    for line in (text or "").splitlines():
        if line.startswith("::error"):
            message = line.split("::", 2)[-1].strip()
            return message[:200] + ("…" if len(message) > 200 else "")
    return None


def error_text(lines: list[str]) -> str:
    """A step's error, from its lines (the first after its step's name, then any it goes on in), as a table cell
    shows it: at most MAX_LINES lines, each at most MAX_ERROR characters, joined by <br> (a line break in the table),
    and a count of the lines left out."""
    text = "\n".join(lines)
    for escaped, char in UNESCAPE:
        text = text.replace(escaped, char)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    shown = [line[:MAX_ERROR] + ("…" if len(line) > MAX_ERROR else "") for line in lines[:MAX_LINES]]
    if len(lines) > MAX_LINES:
        left = len(lines) - MAX_LINES
        shown.append(f"({left} more line{'s' if left > 1 else ''})")
    return "<br>".join(shown)


def listing_steps(text: str | None) -> list[str]:
    """The listing steps that didn't succeed in a town's output, each "<step>: <error>", at most MAX_STEPS (and a
    count of the rest), or [] when the output has none (no pass ran this run). Only the engine's lines count: those
    after the pass's group (its readers' output, which ends at "::endgroup::") and before the summary. An error goes
    on in the lines after its own until the next "::" line or the summary."""
    steps: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for line in (text or "").splitlines():
        line = line.rstrip()
        if line == "::endgroup::":
            steps, current = [], None
        elif line == "{":
            break
        elif match := LISTING_STEP.fullmatch(line):
            current = [match.group(2)]
            steps.append((match.group(1).strip(), current))
        elif line.startswith("::"):
            current = None
        elif current is not None:
            current.append(line)
    shown = [f"{name}: {error_text(lines)}" for name, lines in steps[:MAX_STEPS]]
    if len(steps) > MAX_STEPS:
        shown.append(f"{len(steps) - MAX_STEPS} more")
    return shown


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def towns_of(jobs_json: str) -> list[str]:
    """The towns in the plan's jobs; raises ValueError if they can't be read."""
    jobs = json.loads(jobs_json or "[]")
    if not isinstance(jobs, list):
        raise ValueError("TOWNS isn't a JSON list")
    return [t.strip() for job in jobs if isinstance(job, str) for t in job.split(",") if t.strip()]


def report(folder: Path, towns: list[str]) -> tuple[list[tuple[str, list[str], dict | None]], str]:
    """(the towns listed, each with its reasons and summary; the step summary's Markdown)."""
    listed = []
    for town in towns:
        text = output_of(folder / f"{town}.out")
        summary = summary_of(text)
        why = reasons(summary)
        if summary is None and (error := first_error(text)):
            # archive.yml's line for a town the night's end came before.
            why = ["not reached"] if error.startswith("Not reached tonight") else [f"no summary: {error}"]
        if "listing incomplete" in why and (steps := listing_steps(text)):
            why[why.index("listing incomplete")] = "listing incomplete: " + "; ".join(steps)
        if why:
            listed.append((town, why, summary))
    # The towns listed only for an incomplete listing go last, so when the summary is full (their rows are the
    # longest) it's theirs that aren't shown.
    listed.sort(key=lambda item: all(w.startswith("listing incomplete") for w in item[1]))
    lines = ["## Document archive: towns to look at", ""]
    if not listed:
        lines.append(f"All {len(towns)} towns' archives keep documents, or are still downloading them, and their "
                     "listings are read back.")
        return listed, "\n".join(lines) + "\n"
    lines += [f"{len(listed)} of {len(towns)} towns. Reasons: nothing to fetch (the listings link no document "
              "the town's data doesn't hold), refused (the host refused the reader), linked only (a portal the "
              "reader doesn't download from), failing (failed links, tried again later), given up (failed on every "
              "try), vendor limited (a vendor the network limits, not asked), other (see the counts), not reached (the "
              "night's hours ran out before it), no summary (the town's run failed or its data couldn't be pulled), "
              "listing incomplete (a reader's listing step failed, timed out or wasn't run, so its listings aren't "
              "read back to the archive's since: the steps, where this run's pass gave them).",
              "",
              "| Town | Reasons | " + " | ".join(c.replace("_", " ").capitalize() for c in COLUMNS) + " |",
              "|---|---|" + "---:|" * len(COLUMNS)]
    size = sum(len(line.encode()) + 1 for line in lines)
    shown = 0
    for town, why, summary in listed:
        cells = [("" if summary is None or summary.get(c) is None else cell(str(summary.get(c)))) for c in COLUMNS]
        row = f"| {cell(town)} | {cell(', '.join(why))} | " + " | ".join(cells) + " |"
        if size + len(row.encode()) + 1 > MAX_BYTES:
            break
        lines.append(row)
        size += len(row.encode()) + 1
        shown += 1
    if shown < len(listed):
        lines += ["", f"And {len(listed) - shown} more, not shown: the summary is full (those listed only for an "
                  "incomplete listing are shown last)."]
    return listed, "\n".join(lines) + "\n"


def self_test() -> int:
    """Check reasons() and report() on made-up summaries; 0 when they're right, 1 (with what's wrong) when not."""
    base = {"wanted": 3, "archived": 1, "kept": 4, "refused": 0}
    cases = [
        ("archive keeps documents", base, []),
        ("before the listing pass (no listing_complete)", {**base, "kept": 0, "archived": 0, "wanted": 0},
         ["nothing to fetch"]),
        ("no listing yet (null)", {**base, "listing_complete": None, "listed_from": None}, []),
        ("listing complete", {**base, "listing_complete": True}, []),
        ("listing incomplete, archive keeps documents", {**base, "listing_complete": False}, ["listing incomplete"]),
        ("listing incomplete, archive empty and refused", {**base, "kept": 0, "archived": 0, "refused": 2,
                                                           "listing_complete": False},
         ["refused", "listing incomplete"]),
        ("listing incomplete, still downloading", {**base, "kept": 0, "more_now": True, "listing_complete": False},
         ["listing incomplete"]),
        ("no summary", None, ["no summary"]),
    ]
    faults = [f"reasons(): {name}: {reasons(summary)} != {want}" for name, summary, want in cases
              if reasons(summary) != want]
    summary = json.dumps({**base, "listing_complete": False, "listed_from": "2015-01-01", "data_from": "2022-03-01"},
                         indent=2)
    outputs = {
        # A pass this run: its steps that didn't succeed, as the engine prints them, then the summary.
        "ran-ma": "::group::Listing ran: ...\n::warning::Listing page 3: timeout: retrying\n::endgroup::\n"
                  "::warning::Listing ran: meetings: stopped after 1800 seconds\n"
                  "::warning::Listing ran: minutes: not run: meetings failed\n" + summary + "\n",
        # A pass from an earlier run: no step lines.
        "earlier-ma": summary + "\n",
        "fine-ma": json.dumps({**base, "listing_complete": True}, indent=2) + "\n",
        "many-ma": "".join(f"::warning::Listing many: step{i}: {'x' * 200}\n" for i in range(MAX_STEPS + 2)) + summary,
    }
    with tempfile.TemporaryDirectory() as folder:
        for town, text in outputs.items():
            (Path(folder) / f"{town}.out").write_text(text, encoding="utf-8")
        listed, markdown = report(Path(folder), list(outputs))
    got = {town: why for town, why, _ in listed}
    want = {"ran-ma": ["listing incomplete: meetings: stopped after 1800 seconds; minutes: not run: meetings failed"],
            "earlier-ma": ["listing incomplete"]}
    for town in ("ran-ma", "earlier-ma"):
        if got.get(town) != want[town]:
            faults.append(f"report(): {town}: {got.get(town)} != {want[town]}")
    if "fine-ma" in got:
        faults.append(f"report(): fine-ma is listed: {got['fine-ma']}")
    many = (got.get("many-ma") or [""])[0]
    if many.count("…") != MAX_STEPS or not many.endswith("; 2 more"):
        faults.append(f"report(): many-ma's steps aren't capped: {many[:300]}")
    # An error of more than one line: in the lines after its own, or escaped as GitHub's commands escape it.
    multi = {
        "lines-ma": "::endgroup::\n::warning::Listing lines: meetings: exited with status 1\nTraceback (most recent "
                    "call last):\n  File \"x.py\", line 1\nValueError: bad page\n\n"
                    "::warning::Listing lines: minutes: not run: meetings failed\n" + summary + "\n",
        "escaped-ma": "::warning::Listing escaped: meetings: first%0Asecond%250A\n" + summary + "\n",
    }
    with tempfile.TemporaryDirectory() as folder:
        for town, text in multi.items():
            (Path(folder) / f"{town}.out").write_text(text, encoding="utf-8")
        got = {town: why for town, why, _ in report(Path(folder), list(multi))[0]}
    want = {"lines-ma": ["listing incomplete: meetings: exited with status 1<br>Traceback (most recent call last):"
                         "<br>File \"x.py\", line 1<br>(1 more line); minutes: not run: meetings failed"],
            "escaped-ma": ["listing incomplete: meetings: first<br>second%0A"]}
    for town in multi:
        if got.get(town) != want[town]:
            faults.append(f"report(): {town}: {got.get(town)} != {want[town]}")
    refused = {**base, "kept": 0, "archived": 0, "refused": 1}
    with tempfile.TemporaryDirectory() as folder:
        for town, summary_ in (("listing-ma", {**base, "listing_complete": False}), ("refused-ma", refused)):
            (Path(folder) / f"{town}.out").write_text(json.dumps(summary_, indent=2), encoding="utf-8")
        order = [town for town, _, _ in report(Path(folder), ["listing-ma", "refused-ma"])[0]]
    if order != ["refused-ma", "listing-ma"]:
        faults.append(f"report(): towns listed only for an incomplete listing aren't last: {order}")
    if "| 2015-01-01 |" not in markdown or "Listed from" not in markdown:
        faults.append("report(): the table has no listed_from column")
    for fault in faults:
        print(fault)
    print("archive-report.py: self-test " + ("failed" if faults else "passed"))
    return 1 if faults else 0


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "archive-summaries")
    try:
        towns = towns_of(os.environ.get("TOWNS", ""))
    except (ValueError, AttributeError) as e:
        print(f"::warning title=Document archive::The plan's towns couldn't be read, so there's no report: {e}")
        return 0
    listed, markdown = report(folder, towns)
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(markdown)
    else:
        print(markdown)
    if listed:
        counts: dict[str, int] = {}
        for _, why, _ in listed:
            for reason in why:
                reason = reason.split(":")[0]
                counts[reason] = counts.get(reason, 0) + 1
        by_reason = ", ".join(f"{n} {reason}" for reason, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        print(f"::warning title=Document archive::{len(listed)} of {len(towns)} towns' archives keep no document, "
              f"got none this run, or haven't had every listing read back ({by_reason}). The run's summary lists them.")
    else:
        print(f"Every one of the {len(towns)} towns' archives keeps documents, or is still downloading them, and "
              "its listings are read back.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # The report never fails the run.
        print(f"::warning title=Document archive::The run's report couldn't be written: {e}")
        sys.exit(0)
