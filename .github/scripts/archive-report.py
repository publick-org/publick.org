#!/usr/bin/env python3
"""The document archive run's report: each town whose archive holds nothing, or whose run got nothing, and why.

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

  python3 .github/scripts/archive-report.py <folder>     (TOWNS and GITHUB_STEP_SUMMARY in the environment)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# The step summary's size at most, in bytes (GitHub keeps a step summary of up to 1 MiB): rows past it are
# counted, not shown. The warning counts every town.
MAX_BYTES = 900_000
COLUMNS = ("kept", "archived", "wanted", "refused", "linked_only", "skipped", "failed", "retry_later", "given_up")


def summary_of(path: Path) -> dict | None:
    """The run's JSON summary in a town's output, or None: it begins at a line that is "{"."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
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


def first_error(path: Path) -> str | None:
    """The first ::error:: line a town's output has, without its marker, or None."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("::error"):
            message = line.split("::", 2)[-1].strip()
            return message[:200] + ("…" if len(message) > 200 else "")
    return None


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
        summary = summary_of(folder / f"{town}.out")
        why = reasons(summary)
        if summary is None and (error := first_error(folder / f"{town}.out")):
            # archive.yml's line for a town the night's end came before.
            why = ["not reached"] if error.startswith("Not reached tonight") else [f"no summary: {error}"]
        if why:
            listed.append((town, why, summary))
    lines = ["## Document archive: towns to look at", ""]
    if not listed:
        lines.append(f"All {len(towns)} towns' archives keep documents, or are still downloading them.")
        return listed, "\n".join(lines) + "\n"
    lines += [f"{len(listed)} of {len(towns)} towns. Reasons: nothing to fetch (the listings link no document "
              "the town's data doesn't hold), refused (the host refused the reader), linked only (a portal the "
              "reader doesn't download from), failing (failed links, tried again later), given up (failed on every "
              "try), vendor limited (a vendor the network limits, not asked), other (see the counts), not reached (the "
              "night's hours ran out before it), no summary (the town's run failed or its data couldn't be pulled).",
              "",
              "| Town | Reasons | " + " | ".join(c.replace("_", " ").capitalize() for c in COLUMNS) + " |",
              "|---|---|" + "---:|" * len(COLUMNS)]
    size = sum(len(line.encode()) + 1 for line in lines)
    shown = 0
    for town, why, summary in listed:
        cells = [("" if summary is None or summary.get(c) is None else str(summary.get(c))) for c in COLUMNS]
        row = f"| {cell(town)} | {cell(', '.join(why))} | " + " | ".join(cells) + " |"
        if size + len(row.encode()) + 1 > MAX_BYTES:
            break
        lines.append(row)
        size += len(row.encode()) + 1
        shown += 1
    if shown < len(listed):
        lines += ["", f"And {len(listed) - shown} more, not shown: the summary is full."]
    return listed, "\n".join(lines) + "\n"


def main() -> int:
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
        print(f"::warning title=Document archive::{len(listed)} of {len(towns)} towns' archives keep no document or "
              f"got none this run ({by_reason}). The run's summary lists them.")
    else:
        print(f"Every one of the {len(towns)} towns' archives keeps documents, or is still downloading them.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # The report never fails the run.
        print(f"::warning title=Document archive::The run's report couldn't be written: {e}")
        sys.exit(0)
