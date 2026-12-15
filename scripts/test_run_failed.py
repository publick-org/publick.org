""".github/scripts/run-failed.sh, with a stand-in for gh: an issue for each workflow and cause, and a comment on it when a
later run fails the same way. Needs bash and jq, as the workflows' runners have."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "run-failed.sh"
# gh: `api` answers with the jobs in $FAKE/jobs.json (a list, paged by 100); `issue list` with $FAKE/issues.json;
# `issue create` adds to it, and `issue comment` stamps it now; `issue view` gives an issue's last stamp; an
# `--assignee` named in $FAKE/unassignable fails the create. Every call is logged to $FAKE/calls.jsonl.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
fake = Path(os.environ["FAKE"])
args = sys.argv[1:]
with open(fake / "calls.jsonl", "a") as log:
    log.write(json.dumps(args) + "\n")
issues = json.loads((fake / "issues.json").read_text())
if args[0] == "api":
    page = int(parse_qs(urlsplit(args[1]).query)["page"][0])
    jobs = json.loads((fake / "jobs.json").read_text())
    print(json.dumps({"jobs": jobs[(page - 1) * 100:page * 100]}))
elif args[:2] == ["issue", "list"]:
    print(json.dumps(issues))
elif args[:2] == ["issue", "view"]:
    print(next(i["at"] for i in issues if str(i["number"]) == args[2]))
elif args[:2] == ["issue", "create"]:
    unassignable = fake / "unassignable"
    if "--assignee" in args and unassignable.exists() and args[args.index("--assignee") + 1] == unassignable.read_text():
        sys.exit("could not assign user")
    issues.append({"number": len(issues) + 1, "title": args[args.index("--title") + 1], "at": os.environ["NOW"]})
    (fake / "issues.json").write_text(json.dumps(issues))
elif args[:2] == ["issue", "comment"]:
    for i in issues:
        if str(i["number"]) == args[2]:
            i["at"] = os.environ["NOW"]
    (fake / "issues.json").write_text(json.dumps(issues))
'''


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class RunFailedTest(unittest.TestCase):
    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.fake)
        bin_dir = self.fake / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        (self.fake / "issues.json").write_text("[]")
        self.now = datetime.now(timezone.utc) - timedelta(days=30)
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(self.fake),
                    "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7",
                    "GITHUB_RUN_ATTEMPT": "1", "ALERT_ASSIGNEE": "someone"}

    def run_failed(self, workflow: str, jobs: list[dict], hours_later: int = 7) -> list[list[str]]:
        """The script for a run of workflow whose jobs are these, hours_later than the last (the issues' stamps)."""
        (self.fake / "jobs.json").write_text(json.dumps(jobs))
        (self.fake / "calls.jsonl").write_text("")
        self.now += timedelta(hours=hours_later)
        ids = {"Network": ("plan colors budget states aws home report prune", "towns"),
               "Recordings": ("plan update youtube config aws", "town"), "Engine": ("move", "towns")}[workflow]
        done = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True,
                              env={**self.env, "WORKFLOW": workflow, "JOBS": ids[0], "TOWN_JOB": ids[1],
                                   "NOW": self.now.isoformat(), "FAKETIME": self.now.isoformat()})
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in (self.fake / "calls.jsonl").read_text().splitlines()]

    def created(self, calls):
        return [c for c in calls if c[:2] == ["issue", "create"]]

    def test_one_issue_for_each_workflow_and_cause(self):
        # The towns job's jobs are named for their towns (network.yml's matrix.name).
        jobs = [{"name": "plan", "conclusion": "success"}, {"name": "gloucester-ma +3", "conclusion": "failure"},
                {"name": "salem-ma", "conclusion": "timed_out"}, {"name": "home", "conclusion": "skipped"}]
        created = self.created(self.run_failed("Network", jobs))
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0][created[0].index("--title") + 1], "Network failed: towns")
        self.assertEqual(created[0][created[0].index("--assignee") + 1], "someone")
        body = created[0][created[0].index("--body") + 1]
        self.assertIn("https://github.com/o/r/actions/runs/7", body)
        self.assertIn("gloucester-ma +3; salem-ma", body)
        # The same cause again, whatever towns: a comment on that issue.
        calls = self.run_failed("Network", [{"name": "lynn-ma", "conclusion": "failure"}])
        self.assertEqual([c[:3] for c in calls if c[:2] == ["issue", "comment"]], [["issue", "comment", "1"]])
        # Another cause, or another workflow: an issue of its own.
        self.assertEqual(len(self.created(self.run_failed("Network", [{"name": "plan", "conclusion": "failure"}]))), 1)
        created = self.created(self.run_failed("Recordings", [{"name": "methuen-ma", "conclusion": "failure"},
                                                               {"name": "youtube (bristol-ct,lynn-ma)",
                                                                "conclusion": "cancelled"}]))
        self.assertEqual(created[0][created[0].index("--title") + 1], "Recordings failed: town, youtube")

    def test_a_comment_at_most_every_few_hours(self):
        self.run_failed("Network", [{"name": "home", "conclusion": "failure"}])
        calls = self.run_failed("Network", [{"name": "home", "conclusion": "failure"}], hours_later=0)
        self.assertEqual([c for c in calls if c[:2] in (["issue", "comment"], ["issue", "create"])], [])
        calls = self.run_failed("Network", [{"name": "home", "conclusion": "failure"}], hours_later=7)
        self.assertEqual([c[:2] for c in calls if c[:2] == ["issue", "comment"]], [["issue", "comment"]])

    def test_an_assignee_who_can_t_be_assigned_still_gets_an_issue(self):
        (self.fake / "unassignable").write_text("someone")
        created = self.created(self.run_failed("Engine", [{"name": "move", "conclusion": "failure"}]))
        self.assertEqual(len(created), 2)
        self.assertNotIn("--assignee", created[1])
        self.assertEqual(json.loads((self.fake / "issues.json").read_text())[0]["title"], "Engine failed: move")

    def test_every_page_of_jobs_is_read(self):
        jobs = [{"name": f"t{i}-ma", "conclusion": "success"} for i in range(150)]
        jobs.append({"name": "home", "conclusion": "failure"})
        calls = self.run_failed("Network", jobs)
        self.assertEqual(len([c for c in calls if c[0] == "api"]), 2)
        created = self.created(calls)
        self.assertEqual(created[0][created[0].index("--title") + 1], "Network failed: home")

    def test_many_towns_stay_out_of_the_title(self):
        created = self.created(self.run_failed("Network", [{"name": f"t{i}-ma", "conclusion": "failure"}
                                                           for i in range(40)]))
        self.assertEqual(created[0][created[0].index("--title") + 1], "Network failed: towns")
        self.assertIn("and more", created[0][created[0].index("--body") + 1])

    def test_no_job_named_is_the_run(self):
        created = self.created(self.run_failed("Recordings", []))
        self.assertEqual(created[0][created[0].index("--title") + 1], "Recordings failed: the run")

if __name__ == "__main__":
    unittest.main()
