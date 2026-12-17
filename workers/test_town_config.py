"""town_config.py: a town's config merged over the network's defaults/, as the engine reads it, and where its runs are
done: python -m unittest discover -s workers, with the engine on PYTHONPATH."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import archive_aws  # noqa: E402
import daily_aws  # noqa: E402
import town_config  # noqa: E402
from pipeline import config as engine_config  # noqa: E402

NETWORK = '[town_data]\nmode = "store"\n\n[runs]\ndaily = "aws"\nrecordings = "aws"\narchive = "aws"\n'
# An engine from before the network's layer could set [town_data] and [runs] refuses them: those tests wait for one.
LAYERS_SET_RUNS = hasattr(engine_config, "RUNS_NEED")


def network(root: Path, towns: dict[str, str], layer: str = NETWORK) -> Path:
    (root / "defaults").mkdir(parents=True, exist_ok=True)
    (root / "defaults" / "network.toml").write_text(layer)
    for folder, text in towns.items():
        (root / "towns" / folder / "config").mkdir(parents=True)
        (root / "towns" / folder / "config" / f"{folder.split('-')[0]}.toml").write_text(text)
    return root


class RunsOn(unittest.TestCase):
    def test_where_and_why_not(self):
        store = {"town_data": {"mode": "store"}}
        self.assertEqual(town_config.runs_on({}, "daily"), ("github", None))
        self.assertEqual(town_config.runs_on({**store, "runs": {"daily": "aws"}}, "daily"), ("aws", None))
        self.assertEqual(town_config.runs_on({**store, "runs": {"daily": "aws"}}, "archive"), ("github", None))
        self.assertEqual(town_config.runs_on({"runs": {"daily": "aws"}}, "daily"),
                         (None, '[runs] daily = "aws" needs [town_data] mode = "store"'))
        self.assertEqual(town_config.runs_on({**store, "runs": {"archive": "batch"}}, "archive"),
                         (None, "[runs] archive is \"github\" or \"aws\", not 'batch'"))
        self.assertIsNone(town_config.runs_on({"runs": "aws"}, "daily")[0])


@unittest.skipUnless(LAYERS_SET_RUNS, "the engine on PYTHONPATH predates [runs] and [town_data] in the network's layer")
class FromTheNetworksDefaults(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = network(Path(self.dir.name), {
            "salem-ma": '[town]\nname = "Salem"\n\n[recordings]\nsince = "2026-01-01"\n\n[document_archive]\n',
            "bare-ma": '[town]\nname = "Bare"\n',
            "worcester-ma": '[town]\nname = "Worcester"\n\n[runs]\nmemory = 7168\n\n[document_archive]\n',
            "home-ma": '[town]\nname = "Home"\n\n[runs]\ndaily = "github"\n',
        })

    def tearDown(self):
        self.dir.cleanup()

    def test_a_town_with_no_runs_of_its_own_takes_the_networks(self):
        salem = town_config.config_of(self.root, "salem-ma")
        self.assertEqual(salem["runs"], {"daily": "aws", "recordings": "aws", "archive": "aws"})
        self.assertEqual(salem["town_data"], {"mode": "store"})
        # Recordings and the archive only for a town with the tables: the default starts no other run.
        self.assertEqual(town_config.config_of(self.root, "bare-ma")["runs"], {"daily": "aws"})

    def test_the_readers_place_each_town(self):
        towns = ["salem-ma", "bare-ma", "worcester-ma", "home-ma"]
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual([t for t in towns if daily_aws.on_aws(self.root, t)],
                             ["salem-ma", "bare-ma", "worcester-ma"])
            self.assertEqual(archive_aws.split(self.root, towns),
                             {"github": ["bare-ma", "home-ma"], "aws": ["salem-ma", "worcester-ma"]})
            self.assertEqual([daily_aws.memory_of(self.root, t) for t in towns], [None, None, 7168, None])
        self.assertEqual(err.getvalue(), "")

    def test_a_config_that_cant_be_read_runs_on_github_with_a_warning(self):
        (self.root / "towns" / "bare-ma" / "config" / "bare.toml").write_text('[runs]\ndaily = "AWS"\n')
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertFalse(daily_aws.on_aws(self.root, "bare-ma"))
            self.assertIsNone(daily_aws.memory_of(self.root, "bare-ma"))
        self.assertIn("bare-ma: its config can't be read", err.getvalue())

    def test_a_config_as_it_is_at_a_commit(self):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        git = lambda *a: subprocess.run(["git", "-C", str(self.root), *a], check=True, capture_output=True, text=True,  # noqa: E731
                                        env=env).stdout.strip()
        git("init", "-q")
        git("add", "-A")
        git("commit", "-qm", "first")
        first = git("rev-parse", "HEAD")
        # Moved back to GitHub on a later commit, and the checkout's files changed again since.
        (self.root / "defaults" / "network.toml").write_text(NETWORK.replace('archive = "aws"', 'archive = "github"'))
        git("commit", "-qam", "second")
        (self.root / "defaults" / "network.toml").write_text(NETWORK)
        self.assertEqual(town_config.config_at(self.root, first, "salem-ma")["runs"]["archive"], "aws")
        self.assertEqual(town_config.config_at(self.root, "HEAD", "salem-ma")["runs"]["archive"], "github")
        # A town the commit hasn't is git's failure to read it, as archive-town.sh takes it.
        with self.assertRaises(subprocess.CalledProcessError):
            town_config.config_at(self.root, "HEAD", "none-ma")


if __name__ == "__main__":
    unittest.main()
