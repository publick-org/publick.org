"""network.yml's push and pull_request `paths:` filters start with the engine's list of what a town's build reads
(python -m pipeline.network build-inputs), in its order, since a `!` path only takes away what the paths before it
gave. The engine's plan reads its own list; the workflow's copy can't, so it's checked here against the engine at
engine-version (run with it on PYTHONPATH, as .github/workflows/workers-tests.yml does)."""

import re
import unittest
from pathlib import Path

from pipeline import network

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "network.yml"
# What the homepage's job reads, after the build inputs; and, for a pull request, this workflow, its scripts and the
# scheduler's config.
HOME = ["home/**", "scripts/**", "!scripts/test_*.py"]
PULL_REQUEST = [".github/workflows/network.yml", ".github/scripts/town-data.sh", "wrangler.scheduler.toml"]


def trigger_paths(text: str, event: str) -> list[str]:
    """The `paths:` list of one event under the workflow's `on:`, its entries unquoted."""
    lines = text.splitlines()
    on = lines.index("on:")
    start = next(i for i in range(on + 1, len(lines)) if lines[i] == f"  {event}:")
    found, inside = [], False
    for line in lines[start + 1:]:
        if line.strip().startswith("#") or not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= 2:
            break
        if line.strip() == "paths:":
            inside = True
            continue
        if inside:
            m = re.fullmatch(r"\s+- (.+)", line)
            if not m or indent < 6:
                inside = False
                continue
            found.append(re.sub(r"\s+#.*", "", m.group(1)).strip().strip('"').strip("'"))
    return found


class NetworkPathsTest(unittest.TestCase):
    def test_push_runs_for_the_build_inputs_and_the_homepage_alone(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(trigger_paths(text, "push"), network.build_inputs() + HOME)

    def test_a_pull_request_also_runs_for_this_workflow(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(trigger_paths(text, "pull_request"),
                         network.build_inputs() + HOME + PULL_REQUEST)

    def test_no_hand_made_list_of_files_that_build_no_town(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^\s+paths-ignore:")
        self.assertNotIn("no_town=", text)


if __name__ == "__main__":
    unittest.main()
