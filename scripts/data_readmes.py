"""Each town's data/README.md, checked against what the engine's pipeline/data_readme.py writes for it.

The README lists the kinds of file a town's data folder has, each with its source and license (data_readme.py),
and git keeps it, while a town kept in the town data bucket alone ([town_data] mode = "store") has its other files
in the bucket. So a README is written once the town's first run has saved its files, and drifts as new kinds of
file appear, a source changes in the config, or the engine words it differently.

For each town folder (towns/*/config/*.toml) this works out what data_readme would write, from the town's config
and the names of the files its data folder has: for a "store" town, the files its writers' manifests list in the
bucket (three small reads; no file is downloaded but data/place.json, and only when the config has no [town] kind,
which the README's wording then comes from); for any other town, the files git has in its folder. The table is made
from which files are there, never from what's in them, so a folder of empty files with those names (and git's
data/static/) is enough.

Then, for each town:
- no README: an error, and with --write it's written;
- a README the tool wrote (its comment naming pipeline/data_readme.py) that differs: an error, with the
  difference, and with --write it's written again;
- a README written by hand (no such comment) that differs: a notice, with the difference, and never rewritten
  here: one written by hand may say more (data_readme.py leaves it too). Rewrite it with the engine's
  `python -m pipeline.data_readme --force`, or keep it;
- a "store" town whose daily run hasn't saved its first run yet (no daily manifest listing data/run.json): a
  notice, since its folder has none of the files the table is made from.
A town whose files can't be listed (the bucket can't be read) is an error. Exits 1 on any error.

Run from the network repository, with the engine on PYTHONPATH (and for "store" towns, TOWN_DATA_BUCKET and
credentials that can read it, as .github/scripts/town-data.sh describes):

    PYTHONPATH=.publick-engine python scripts/data_readmes.py [--write] [--towns a-ma,b-ct] [--diffs FILE]

.github/workflows/data-readme.yml runs it every day, and opens a pull request with what --write wrote.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path

from pipeline import data_readme, network, town_data

# A README the tool wrote ends with a comment naming it (data_readme.text()).
WRITTEN_BY_TOOL = re.compile(r"<!--[^>]*pipeline/data_readme\.py")
PLACE = "place.json"


def store_names(store: town_data.Store) -> tuple[set[str], dict] | None:
    """The files the town's writers' manifests list (each writer's own), with each one's entry, or None if the
    daily run hasn't saved a finished run yet."""
    manifests = {w: store.manifest(w)[0] for w in town_data.WRITERS}
    daily = manifests["daily"]
    if daily is None or town_data.unfinished(daily) or town_data.LAST not in (daily.get("files") or {}):
        return None
    # As town_data.pull() takes them: each file the store keeps, from its owner's manifest where that lists it,
    # else from another's (a file an engine moved to another writer, before that writer has saved).
    entries = {}
    for writer, manifest in manifests.items():
        for name, entry in ((manifest or {}).get("files") or {}).items():
            if town_data.kept_here(name) and (name not in entries or town_data.owner(name) == writer):
                entries[name] = entry
    return set(entries), entries


def git_names(root: Path, folder: str) -> set[str]:
    """The files git has in the town's data folder, as paths under it (a sparse checkout's too)."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", f"towns/{folder}/data/"],
                         capture_output=True, check=True).stdout.decode()
    prefix = f"towns/{folder}/data/"
    return {p[len(prefix):] for p in out.split("\0") if p.startswith(prefix)}


def git_file(root: Path, folder: str, name: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), "show", f"HEAD:towns/{folder}/data/{name}"],
                          capture_output=True, check=True).stdout


def folder_of(names: set[str], into: Path, static: Path) -> None:
    """A stand-in data folder: an empty file for each name, and git's static/ as it is."""
    for name in names:
        if not town_data.safe(name) or name.startswith(town_data.IN_GIT):
            continue
        path = into / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    if static.is_dir():
        shutil.copytree(static, into / "static", dirs_exist_ok=True)


def expected(root: Path, folder: str, config: dict, client) -> str | None:
    """What data_readme would write for the town, or None if a "store" town has no finished run yet. Its table is
    made from which files the folder has, and the contents of place.json alone (data_readme.rows()): if the engine
    comes to read another file's contents, read it here as place.json is."""
    data = root / network.TOWNS / folder / "data"
    store_only = (config.get("town_data") or {}).get("mode") == "store"
    with tempfile.TemporaryDirectory() as tmp:
        stand_in = Path(tmp)
        if store_only:
            store = town_data.Store(config, client=client)
            found = store_names(store)
            if found is None:
                return None
            names, entries = found
        else:
            names, entries = git_names(root, folder), {}
        folder_of(names, stand_in, data / "static")
        # The README's word for the place, when the config doesn't give it (data_readme.kind()).
        if PLACE in names and not (config.get("town") or {}).get("kind"):
            body = town_data.read_entry(store, PLACE, entries[PLACE]) if store_only else git_file(root, folder, PLACE)
            if body is None:
                raise town_data.TownDataError(f"data/{PLACE} is listed in the bucket's manifest but not stored")
            (stand_in / PLACE).write_bytes(body)
        return data_readme.text(config, stand_in)


def check(root: Path, folder: str, config: dict | str, client) -> dict:
    """The town's result: its state (ok, missing, drift, by_hand, not_run, failed), and the text and difference.
    config: the town's, or why it couldn't be read."""
    readme = root / network.TOWNS / folder / "data" / data_readme.FILE
    if isinstance(config, str):
        return {"town": folder, "state": "failed", "why": f"its config couldn't be read: {config}"}
    try:
        text = expected(root, folder, config, client)
    except (Exception, SystemExit) as e:  # one town's failure is its own, never the others'
        return {"town": folder, "state": "failed", "why": f"{type(e).__name__}: {e}"}
    if text is None:
        return {"town": folder, "state": "not_run"}
    if not readme.exists():
        return {"town": folder, "state": "missing", "text": text}
    old = readme.read_text(encoding="utf-8")
    if old == text:
        return {"town": folder, "state": "ok"}
    diff = "".join(difflib.unified_diff(old.splitlines(keepends=True), text.splitlines(keepends=True),
                                        f"a/towns/{folder}/data/README.md", f"b/towns/{folder}/data/README.md"))
    return {"town": folder, "state": "drift" if WRITTEN_BY_TOOL.search(old) else "by_hand", "text": text,
            "diff": diff}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--towns", help="only these town folders, comma-separated")
    parser.add_argument("--write", action="store_true",
                        help="write each README that's missing, or that the tool wrote and has drifted")
    parser.add_argument("--diffs", type=Path, help="write each difference found to this file")
    args = parser.parse_args()
    root = args.root.resolve()
    folders = network.town_dirs(root)
    if args.towns:
        wanted = [t.strip() for t in args.towns.split(",") if t.strip()]
        unknown = sorted(set(wanted) - set(folders))
        if unknown:
            raise SystemExit(f"No town folder with one config: {', '.join(unknown)}")
        folders = [f for f in folders if f in wanted]

    configs = {f: _config(root, f) for f in folders}
    client = None
    if any(isinstance(c, dict) and (c.get("town_data") or {}).get("mode") == "store" for c in configs.values()):
        if not os.environ.get("TOWN_DATA_BUCKET"):
            raise SystemExit("TOWN_DATA_BUCKET isn't set: the towns kept in the town data bucket alone can't be "
                             "listed.")
        client = town_data.make_client()

    # town_data's warnings are on stdout, where this command's report is: here, stderr. Around the pool, not in
    # each town's thread, since redirect_stdout swaps sys.stdout for the whole process.
    with redirect_stdout(sys.stderr), ThreadPoolExecutor(town_data.AT_ONCE) as pool:
        results = list(pool.map(lambda f: check(root, f, configs[f], client), folders))

    counts: dict[str, int] = {}
    # The differences to act on first, then those of READMEs written by hand.
    diffs: dict[bool, list[str]] = {True: [], False: []}
    for r in results:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
        town, state = r["town"], r["state"]
        if state == "failed":
            print(f"::error::{town}: its README couldn't be checked: {r['why']}")
        elif state == "not_run":
            print(f"::notice::{town}: the town data bucket has no finished daily run of it (no daily manifest "
                  "listing data/run.json), so its README can't be worked out yet.")
        elif state == "missing":
            print(f"::error::{town}: no data/README.md.")
        elif state == "drift":
            print(f"::error::{town}: data/README.md differs from what pipeline/data_readme.py writes for it.")
        elif state == "by_hand":
            print(f"::notice::{town}: data/README.md was written by hand and differs from what "
                  "pipeline/data_readme.py writes for it; it's left as it is.")
        if r.get("diff"):
            diffs[state == "drift"].append(r["diff"])
        if args.write and state in ("missing", "drift"):
            path = root / network.TOWNS / town / "data" / data_readme.FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(r["text"], encoding="utf-8")
            print(f"Wrote towns/{town}/data/README.md")
    if args.diffs:
        args.diffs.write_text("".join(diffs[True] + diffs[False]), encoding="utf-8")
    print(", ".join(f"{n} {state}" for state, n in sorted(counts.items())) or "No towns.")
    return 1 if any(r["state"] in ("failed", "missing", "drift") for r in results) else 0


def _config(root: Path, folder: str) -> dict | str:
    """The town's config, or why it couldn't be read."""
    try:
        return network.town_config(root, folder)
    except (SystemExit, OSError, ValueError, KeyError) as e:
        return str(e) or type(e).__name__


if __name__ == "__main__":
    sys.exit(main())
