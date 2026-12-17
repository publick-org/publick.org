"""network.yml's push and pull_request `paths:` filters start with the engine's list of what a town's build reads
(python -m pipeline.network build-inputs), in its order, since a `!` path only takes away what the paths before it
gave. The engine's plan reads its own list; the workflow's copy can't, so it's checked here against the engine at
engine-version (run with it on PYTHONPATH, as .github/workflows/workers-tests.yml does).

Also how the plan job calls the engine's plan: a push passes --engine-canaries (an engine-version moved to a newer
release publishes the canaries alone), and a manual run never does, so a manual run with no towns publishes every
town."""

import re
import subprocess
import sys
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


def plan_cases(text: str) -> dict[str, str]:
    """The plan step's script, cut at its `case "$EVENT" in` into each event's branch, by the branch's pattern."""
    lines = text.splitlines()
    start = lines.index("      - id: plan")
    run = next(i for i in range(start, len(lines)) if lines[i] == "        run: |")
    end = next(i for i in range(run + 1, len(lines)) if lines[i].strip() and not lines[i].startswith(" " * 10))
    script = lines[run + 1:end]
    case = script.index('          case "$EVENT" in')
    branches, name = {}, None
    for line in script[case + 1:]:
        if line == "          esac":
            break
        if m := re.fullmatch(r" {12}([a-z_ |]+)\)", line):
            name = m.group(1)
            branches[name] = ""
        elif name:
            branches[name] += line + "\n"
    return branches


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

    def test_a_push_alone_publishes_an_engine_move_to_the_canaries(self):
        branches = plan_cases(WORKFLOW.read_text(encoding="utf-8"))
        self.assertEqual(set(branches), {"schedule | workflow_dispatch", "push | pull_request"})
        self.assertNotIn("--engine-canaries", branches["schedule | workflow_dispatch"])
        # Within the push and pull request branch, once, and only inside a test for a push.
        branch = branches["push | pull_request"]
        self.assertEqual(branch.count("args+=(--engine-canaries)"), 1)
        lines = branch.splitlines()
        at = next(i for i, line in enumerate(lines) if "args+=(--engine-canaries)" in line)
        # The nearest `if` at the branch's own indent before it, with no `fi` closing it in between.
        opened = max(i for i in range(at) if re.match(r" {14}if ", lines[i]))
        self.assertEqual(lines[opened], '              if [ "$EVENT" = push ]; then')
        self.assertNotIn("              fi", lines[opened + 1:at])

    def test_a_manual_run_with_no_towns_plans_every_town(self):
        manual = plan_cases(WORKFLOW.read_text(encoding="utf-8"))["schedule | workflow_dispatch"]
        self.assertNotIn("--changed", manual)
        self.assertIn('[ -n "$TOWNS" ] && args+=(--towns "$TOWNS")', manual)

    def test_the_engine_plan_offers_engine_canaries(self):
        # The plan job passes it only when the engine's help lists it, so an engine that has the canaries plan
        # but under another option's name would quietly publish every town again. An engine from before it (a
        # rollback) publishes every town, as the plan job means it to.
        if not hasattr(network, "engine_moved_up"):
            self.skipTest("this engine's plan has no canaries for an engine move")
        help_text = subprocess.run([sys.executable, "-m", "pipeline.network", "plan", "--help"], capture_output=True,
                                   text=True, check=True).stdout
        self.assertIn("--engine-canaries", help_text)


if __name__ == "__main__":
    unittest.main()
