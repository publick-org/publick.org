"""A town's config as the engine reads it, for the workflows and workers that decide where a town runs: its own file
merged over the network's defaults/ (the engine's pipeline/config.py read_config), never its file alone, since
defaults/network.toml sets [town_data] and [runs] for every town.

    config_of(root, town)           the town's config, from the network checked out at root
    config_at(root, commit, town)   the town's config as it is at a commit of the network at root, read with git, so
                                    the checkout needn't have that commit's files
    runs_on(config, kind)           where its runs of a kind (daily, recordings, archive) are done, "github" or "aws",
                                    or why they can't be: "aws" needs its data in the town data bucket alone
                                    ([town_data] mode = "store")

The engine must be importable: the workflows put it on PYTHONPATH (.publick-engine, at engine-version), and the
workers' image has it at /engine. Its config module needs nothing but Python's standard library.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

RUNNERS = ("github", "aws")


def config_path(root: Path, town: str) -> Path:
    """The town's one config file, towns/<town>/config/<name>.toml; FileNotFoundError if it has none."""
    paths = sorted((root / "towns" / town / "config").glob("*.toml"))
    if not paths:
        raise FileNotFoundError(f"{town}: no config under {root / 'towns' / town / 'config'}")
    return paths[0]


def config_of(root: Path, town: str) -> dict:
    """The town's config merged over the network's layers. SystemExit (the engine's, naming the file and the key)
    for a config that can't be read; FileNotFoundError for a town with none."""
    from pipeline.config import read_config
    return read_config(config_path(root, town), root)


def config_at(root: Path, commit: str, town: str) -> dict:
    """The town's config merged over the layers as they are at the commit: its config and defaults/, written from git
    to a folder laid out as the network is. subprocess.CalledProcessError when git can't read them."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout

    names = sorted(n for n in git("ls-tree", "--name-only", f"{commit}:towns/{town}/config/").split()
                   if n.endswith(".toml"))
    if not names:
        raise FileNotFoundError(f"{town}: no config at {commit}")
    layers = [n for n in git("ls-tree", "-r", "--name-only", commit, "--", "defaults/").split() if n.endswith(".toml")]
    with tempfile.TemporaryDirectory() as tmp:
        network = Path(tmp)
        for name in [f"towns/{town}/config/{names[0]}", *layers]:
            (network / name).parent.mkdir(parents=True, exist_ok=True)
            (network / name).write_text(git("show", f"{commit}:{name}"), encoding="utf-8")
        return config_of(network, town)


def runs_on(config: dict, kind: str) -> tuple[str | None, str | None]:
    """("github" or "aws", None) for where the town's runs of a kind are done, "github" where its config says
    nothing; (None, why) for a value that's neither, or "aws" for a town whose data isn't kept in the town data
    bucket alone, which a worker on AWS can't run."""
    runs = config.get("runs") or {}
    if not isinstance(runs, dict):
        return None, f'runs is a table, [runs] with {kind} = "github" or "aws", not {runs!r}'
    on = runs.get(kind, "github")
    if on not in RUNNERS:
        return None, f'[runs] {kind} is "github" or "aws", not {on!r}'
    if on == "aws" and (config.get("town_data") or {}).get("mode") != "store":
        return None, f'[runs] {kind} = "aws" needs [town_data] mode = "store"'
    return on, None
