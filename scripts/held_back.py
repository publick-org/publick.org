"""Which "engine held back" issues to close: those whose towns have all published since.

When an engine pull request merges without some towns, .github/workflows/engine.yml
opens an issue, "Towns held back by engine vX.Y.Z", labeled "engine held back",
listing each town on a line of its own ("- beverly-ma"). The town keeps the site it
has until a later run publishes it: a newer engine, or a fix to its config.

This reads the open issues (as `gh issue list --json number,body,createdAt` writes
them) and, for each, the run records (towns/<town>/data/run.json, with the publish
since, data/published.json, if it followed that run) of the towns it lists, through
the engine's run_record() when it's on PYTHONPATH (which reads every town kept in the
town data bucket alone from the bucket at once), else from their folders. An issue is done once every town it lists has published since
it was opened, on the engine it names or a later one: its record says deployed, and
its publish (published_at, from a run that published without fetching, or else the
run's finished_at) is after the issue's createdAt, with that publish's engine
(published_engine, or else engine) at least the issue's. Whether the run's other
steps passed doesn't matter here: the site is up on the new engine. A listed town
with no folder in towns/ (removed, or a line someone typed) keeps the issue open,
with a warning, for a person to close, as does an issue that names no engine.

It prints one JSON object a line for each issue to close: its number, and the
comment naming each town's publish, with its time and engine. It warns, for each
issue left open, which towns it's still waiting on. The network workflow's home job
closes them.

    gh issue list --label "engine held back" --state open --json number,body,createdAt \\
      | python scripts/held_back.py
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline import data_format

try:
    # A town's run record with the publish since, from its folder or, for a town kept in the town data bucket alone,
    # from the bucket (the engine, on PYTHONPATH in the network workflow).
    from pipeline.network import run_record
except ImportError:  # An engine from before run_record(): every town's from its folder (with_published() below).
    run_record = None

ROOT = Path(__file__).resolve().parent.parent
# A town's line in the issue's list, as engine.yml writes it: "- <town folder>".
TOWN_LINE = re.compile(r"^- ([a-z0-9][a-z0-9-]*)\s*$", re.MULTILINE)
# The engine the issue is for, as engine.yml writes it: "Engine [v1.111.2](...)".
ENGINE = re.compile(r"Engine \[(v\d+(?:\.\d+)*)\]")


def when(text: str | None) -> datetime | None:
    """A timestamp from GitHub or a run record (ISO 8601, with Z or an offset); None for none or a bad one."""
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def listed_towns(body: str) -> list[str]:
    """The towns an issue lists, in order, once each."""
    return list(dict.fromkeys(TOWN_LINE.findall(body or "")))


def version(text: str) -> tuple[int, ...] | None:
    """An engine's version as numbers ("v1.111.3" -> (1, 111, 3)); None for anything else."""
    match = re.fullmatch(r"v(\d+(?:\.\d+)*)", (text or "").strip())
    return tuple(int(n) for n in match.group(1).split(".")) if match else None


def publish(root: Path, town: str, since: datetime, engine: tuple[int, ...]) -> dict | None:
    """The town's publish after `since`, on `engine` or later, from its run record: {"at", "engine"};
    None while it hasn't published so since, or isn't in towns/."""
    data = root / "towns" / town / "data"
    if run_record is not None and (root / "towns" / town).is_dir():
        try:
            run = run_record(root, town)
        except (OSError, ValueError):
            return None
    else:
        try:
            run = data_format.load("run", data / "run.json", {})
        except (OSError, ValueError, data_format.FormatError):
            return None
        run = with_published(run, data / "published.json")
    if not (isinstance(run, dict) and run.get("deployed") is True):
        return None
    at = when(run.get("published_at") or run.get("finished_at"))
    if at is None or at <= since:
        return None
    published = run.get("published_engine") or run.get("engine") or ""
    if (version(published) or ()) < engine:
        return None
    return {"at": at, "engine": published}


def with_published(run, path: Path):
    """The run record with the publish a later run recorded beside it (the engine's published.json, written by a
    run that publishes without fetching), if that publish followed this run and the run's own last publish: one
    that followed an earlier run is past."""
    try:
        published = json.loads(path.read_text())
    except (OSError, ValueError):
        return run
    if not (isinstance(run, dict) and isinstance(published, dict) and published.get("published_at")
            and published.get("fetched_at") == run.get("finished_at")):
        return run
    # One the run record's own later publish (a summaries collect's, in the daily job) has replaced.
    if run.get("published_at") and str(run["published_at"]) >= str(published["published_at"]):
        return run
    return {**run, "deployed": True, "published_at": published["published_at"],
            "published_engine": published.get("engine")}


def comment(published: dict[str, dict]) -> str:
    """The closing comment: each town's publish (from publish())."""
    lines = []
    for town, done in published.items():
        line = f"- {town}: published {done['at'].astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC"
        if done["engine"]:
            line += f" with engine {done['engine']}"
        lines.append(line)
    return "Every town this issue lists has published since it was opened:\n\n" + "\n".join(lines)


def to_close(root: Path, issues: list[dict]) -> list[dict]:
    """The issues to close, each {"number", "comment"}; reads only the towns each issue lists."""
    closing = []
    for issue in issues:
        number = issue.get("number")
        body = issue.get("body", "")
        towns = listed_towns(body)
        opened = when(issue.get("createdAt"))
        if not towns or opened is None:
            print(f"::warning::Issue #{number} lists no towns this can read; it's left open.", file=sys.stderr)
            continue
        named = ENGINE.search(body or "")
        engine = version(named.group(1)) if named else None
        if engine is None:
            print(f"::warning::Issue #{number} names no engine this can read (Engine [vX.Y.Z]); it's left open.",
                  file=sys.stderr)
            continue
        published, waiting = {}, []
        for town in towns:
            if not (root / "towns" / town).is_dir():
                print(f"::warning::Issue #{number} lists {town}, which isn't in towns/; it's left open for a person "
                      "to close.", file=sys.stderr)
            done = publish(root, town, opened, engine)
            if done is None:
                waiting.append(town)
            else:
                published[town] = done
        if waiting:
            print(f"Issue #{number}: still waiting on {', '.join(waiting)}.", file=sys.stderr)
        else:
            closing.append({"number": number, "comment": comment(published)})
    return closing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="the network repository (default: this one)")
    args = parser.parse_args()
    issues = json.load(sys.stdin)
    for item in to_close(args.root, issues):
        print(json.dumps(item))
    return 0


if __name__ == "__main__":
    sys.exit(main())
