"""daily_aws.py's wanted publishes and daily-town.sh's floor: a push made while a town's run was queued or under way
reaches the town. With stand-ins for SQS and DynamoDB: python -m unittest discover -s workers"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import daily_aws as d  # noqa: E402

TOWN = "pawtucket-ri"
ENV = {"DAILY_QUEUE_URL": "daily", "QUEUE_URL": "daily", "RECEIPT_HANDLE": "h", "ENGINE_VERSION": "v1.0.0",
       "ENGINE_IMAGE_REPOSITORY": "x/publick-engine"}
# Commits by their committer times, as commit_time reads them from the checkout.
TIMES = {"old": 100, "new": 200, "newer": 300}


class Conditional(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class Table:
    """The daily table: a queued mark's put is refused while it stands, a wanted publish's while it's at a later
    commit, and a conditional delete while its condition doesn't hold."""

    def __init__(self):
        self.items = {}
        self.puts = []

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None):
        current = self.items.get(Item["key"])
        values = ExpressionAttributeValues or {}
        if current and ConditionExpression:
            if ":now" in values and current.get("until", 0) >= values[":now"]:
                raise Conditional()
            if ":at" in values and current["at"] >= values[":at"]:
                raise Conditional()
        self.puts.append(Item["key"])
        self.items[Item["key"]] = dict(Item)

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None):
        current = self.items.get(Key["key"])
        if ConditionExpression:
            values = ExpressionAttributeValues
            if not current or (":run" in values and current.get("run") != values[":run"]) or \
                    (":at" in values and current.get("at") != values[":at"]):
                raise Conditional()
        self.items.pop(Key["key"], None)

    def get_item(self, Key, ConsistentRead=True):
        return {"Item": dict(self.items[Key["key"]])} if Key["key"] in self.items else {}


class Sqs:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send_message_batch(self, QueueUrl, Entries):
        if self.fail:
            return {"Failed": [{"Id": e["Id"], "Code": "Throttled"} for e in Entries]}
        self.sent += [(QueueUrl, e) for e in Entries]
        return {}

    def delete_message(self, **k):
        pass

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        return {"Attributes": {n: "0" for n in AttributeNames}}

    def bodies(self):
        return [json.loads(e["MessageBody"]) for _, e in self.sent]


class Ecr:
    def describe_images(self, repositoryName, imageIds):
        return {"imageDetails": [{"imageTags": [d.IMAGE_TAG, imageIds[0]["imageTag"]]}]}


def args(**k):
    return argparse.Namespace(**{"towns": TOWN, "commit": "new", "run": "R-1", "fetch": False, "deploy": True,
                                 "sources": "", "sample": True, "force": False, "batch": False, "allowance_share": "",
                                 "backlog_share": "", "full_towns": "", "first": "", "root": Path("/nowhere")} | k)


def item(kind="publish", commit="old", run="R-0", **k):
    return {"kind": kind, "town": TOWN, "commit": commit, "run": run, "fetch": kind == "daily", "deploy": True,
            "sources": "", "sample": True, "force": False, "batch": False} | k


def mark(table, current, now=1000.0):
    assert d.mark_queued(table, current, now)


class Times(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(d, "commit_time", lambda root, commit: TIMES.get(commit))
        patcher.start()
        self.addCleanup(patcher.stop)


class Dispatch(Times):
    def dispatch(self, table, **k):
        sqs = Sqs()
        status = d.dispatch(args(**k), sqs, table, Ecr(), env=ENV, now=1000.0)
        return status, sqs

    def test_a_publish_is_sent_and_wanted_of_the_town_s_daily_run(self):
        table = Table()
        status, sqs = self.dispatch(table)
        self.assertEqual((status, [b["commit"] for b in sqs.bodies()]), (0, ["new"]))
        wanted = table.items[f"wanted:{TOWN}:daily"]
        self.assertEqual((json.loads(wanted["item"])["commit"], wanted["at"]), ("new", 200))
        self.assertNotIn(f"wanted:{TOWN}:publish", table.items)

    def test_a_town_whose_publish_is_still_queued_isnt_sent_but_its_run_is_told(self):
        table = Table()
        mark(table, item())
        status, sqs = self.dispatch(table)
        # Green, as before: the run still queued or running sends it when it ends, if it built an older commit.
        self.assertEqual((status, sqs.sent), (0, []))
        wanted = json.loads(table.items[f"wanted:{TOWN}:publish"]["item"])
        self.assertEqual((wanted["kind"], wanted["commit"], wanted["run"]), ("publish", "new", "R-1"))
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-0")

    def test_a_town_whose_run_ended_between_the_two_marks_is_sent(self):
        table = Table()
        mark(table, item())
        put = table.put_item

        def ended_meanwhile(Item, **k):
            put(Item, **k)
            if Item["key"] == f"wanted:{TOWN}:publish":
                table.items.pop(f"queued:{TOWN}:publish")
        table.put_item = ended_meanwhile
        status, sqs = self.dispatch(table)
        self.assertEqual((status, [b["run"] for b in sqs.bodies()]), (0, ["R-1"]))
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-1")

    def test_a_later_commit_s_wanted_publish_is_kept(self):
        table = Table()
        mark(table, item())
        self.dispatch(table, commit="newer", run="R-2")
        self.dispatch(table, commit="new", run="R-1")
        self.assertEqual(json.loads(table.items[f"wanted:{TOWN}:publish"]["item"])["commit"], "newer")
        self.assertEqual(json.loads(table.items[f"wanted:{TOWN}:daily"]["item"])["commit"], "newer")

    def test_a_commit_whose_time_cant_be_read_fails_a_town_still_queued_and_wants_nothing(self):
        table = Table()
        mark(table, item())
        status, sqs = self.dispatch(table, commit="unknown")
        self.assertEqual((status, sqs.sent), (1, []))
        self.assertFalse([k for k in table.items if k.startswith("wanted:")])
        # A town that isn't still queued is sent as before.
        status, sqs = self.dispatch(Table(), commit="unknown")
        self.assertEqual((status, len(sqs.sent)), (0, 1))

    def test_a_daily_dispatch_wants_nothing(self):
        table = Table()
        mark(table, item("daily", run="R-0"))
        status, sqs = self.dispatch(table, fetch=True, batch=True)
        self.assertEqual((status, sqs.sent), (0, []))
        self.assertFalse([k for k in table.items if k.startswith("wanted:")])

    def refusing(self, table, key):
        class Throttled(Exception):
            response = {"Error": {"Code": "ProvisionedThroughputExceededException"}}
        put = table.put_item

        def refused(Item, **k):
            if Item["key"] == key:
                raise Throttled()
            put(Item, **k)
        table.put_item = refused

    def test_a_still_queued_town_whose_wanted_publish_cant_be_written_fails(self):
        # Its only way to the town: the push is failed, so the next one sends it again.
        table = Table()
        mark(table, item())
        self.refusing(table, f"wanted:{TOWN}:publish")
        status, sqs = self.dispatch(table)
        self.assertEqual((status, sqs.sent), (1, []))

    def test_a_daily_run_s_wanted_publish_that_cant_be_written_only_warns(self):
        # Insurance for a daily run under way: the publish goes out as it did without it.
        table = Table()
        self.refusing(table, f"wanted:{TOWN}:daily")
        status, sqs = self.dispatch(table)
        self.assertEqual((status, [b["commit"] for b in sqs.bodies()]), (0, ["new"]))
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-1")


class Finish(Times):
    def finish(self, table, current, sqs=None, not_run=False):
        sqs = sqs or Sqs()
        with mock.patch.dict(os.environ, ENV):
            d.finish(sqs, table, current, env=ENV, now=2000.0, not_run=not_run)
        return sqs

    def test_a_publish_floored_to_the_wanted_commit_then_given_up_sends_it(self):
        # Its lock held or its data not pulled: nothing was published at that commit.
        table = Table()
        mark(table, item())
        self.want(table, "publish")
        floored = d.floor(item(), "new")
        sqs = self.finish(table, floored, not_run=True)
        self.assertEqual([(b["commit"], b["run"], b["not_before"]) for b in sqs.bodies()],
                         [("new", "R-1-rp", 2000 + d.BATCH_WAIT)])
        self.assertNotIn(f"wanted:{TOWN}:publish", table.items)
        # Without --not-run, a run at the wanted commit sends nothing, as before.
        table = Table()
        mark(table, item())
        self.want(table, "publish")
        self.assertEqual(self.finish(table, floored).sent, [])

    def test_a_daily_run_given_up_sends_nothing(self):
        # It published nothing, so nothing older lands after the publish dispatch sent.
        table = Table()
        mark(table, item("daily"))
        self.want(table, "daily")
        self.assertEqual(self.finish(table, item("daily"), not_run=True).sent, [])
        # Kept for the deploying daily run it guards, which reads it when it ends.
        self.assertIn(f"wanted:{TOWN}:daily", table.items)

    def test_a_redelivered_item_of_the_dispatch_s_run_leaves_the_resent_one_s_mark(self):
        table = Table()
        mark(table, item())
        self.want(table, "publish")
        self.finish(table, item())
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-1-rp")
        # The dispatch's own item of run R-1, finished again: the resent item's mark stays.
        d.unmark(table, item(commit="new", run="R-1"))
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-1-rp")
        self.assertNotIn("~", "R-1-rp")

    def want(self, table, of, commit="new", run="R-1"):
        d.want(table, item(commit=commit, run=run), of, TIMES[commit], 1000.0)

    def test_a_publish_that_built_an_older_commit_sends_the_wanted_one_when_it_ends(self):
        table = Table()
        mark(table, item())
        self.want(table, "publish")
        sqs = self.finish(table, item())
        [sent] = sqs.bodies()
        self.assertEqual((sent["commit"], sent["run"], sent["resent"]), ("new", "R-1-rp", "publish"))
        self.assertEqual(sqs.sent[0][1]["MessageGroupId"], f"{TOWN}:publish")
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-1-rp")
        self.assertNotIn(f"wanted:{TOWN}:publish", table.items)

    def test_a_run_at_the_wanted_commit_or_later_sends_nothing(self):
        for ran in ("new", "newer"):
            table = Table()
            mark(table, item(commit=ran))
            self.want(table, "publish")
            self.assertEqual(self.finish(table, item(commit=ran)).sent, [], ran)
            self.assertNotIn(f"wanted:{TOWN}:publish", table.items, ran)
            self.assertNotIn(f"queued:{TOWN}:publish", table.items, ran)

    def test_a_daily_run_that_built_an_older_commit_sends_the_publish_in_its_group(self):
        table = Table()
        mark(table, item("daily"))
        self.want(table, "daily")
        sqs = self.finish(table, item("daily"))
        [sent] = sqs.bodies()
        self.assertEqual((sent["kind"], sent["resent"]), ("publish", "daily"))
        self.assertEqual(sqs.sent[0][1]["MessageGroupId"], f"{TOWN}:publish")
        self.assertNotIn(f"queued:{TOWN}:daily", table.items)

    def test_a_collect_reads_its_group_s_wanted_publish_too(self):
        table = Table()
        self.want(table, "daily")
        sqs = self.finish(table, item("collect", batch_id="b", attempt=1))
        self.assertEqual([b["resent"] for b in sqs.bodies()], ["daily"])

    def test_not_sent_while_a_publish_of_the_town_is_queued_or_running(self):
        table = Table()
        mark(table, item("daily"))
        mark(table, item(run="R-1", commit="new"))
        self.want(table, "daily")
        self.assertEqual(self.finish(table, item("daily")).sent, [])
        # Kept: a mark left over by a run that never finished sends nothing, and a run of the group reads it later.
        self.assertIn(f"wanted:{TOWN}:daily", table.items)
        self.assertEqual(table.items[f"queued:{TOWN}:publish"]["run"], "R-1")

    def test_a_daily_group_run_that_didnt_publish_sends_nothing(self):
        table = Table()
        mark(table, item("daily", deploy=False))
        self.want(table, "daily")
        self.assertEqual(self.finish(table, item("daily", deploy=False)).sent, [])
        self.assertIn(f"wanted:{TOWN}:daily", table.items)

    def test_a_publish_that_didnt_get_to_publish_still_sends_the_wanted_one(self):
        # Its push's own publish was never sent: the wanted one is the only one.
        table = Table()
        mark(table, item(deploy=False))
        self.want(table, "publish")
        self.assertEqual(len(self.finish(table, item(deploy=False)).sent), 1)

    def test_a_send_that_fails_lets_the_mark_go_and_keeps_the_record(self):
        table = Table()
        mark(table, item())
        self.want(table, "publish")
        self.assertEqual(self.finish(table, item(), Sqs(fail=True)).sent, [])
        self.assertNotIn(f"queued:{TOWN}:publish", table.items)
        self.assertIn(f"wanted:{TOWN}:publish", table.items)

    def test_a_record_written_meanwhile_at_a_later_commit_stays(self):
        table = Table()
        mark(table, item(commit="newer"))
        self.want(table, "publish")
        get = table.get_item

        def written_meanwhile(Key, **k):
            found = get(Key, **k)
            if Key["key"].startswith("wanted:"):
                self.want(table, "publish", commit="newer", run="R-2")
            return found
        table.get_item = written_meanwhile
        self.finish(table, item(commit="newer"))
        self.assertEqual(table.items[f"wanted:{TOWN}:publish"]["at"], TIMES["newer"])

    def test_an_archive_item_reads_none(self):
        table = Table()
        self.want(table, "publish")
        table.get_item = None  # its role may read only its own keys
        d.finish(Sqs(), table, {"kind": "archive", "town": TOWN, "run": "A", "commit": "old"}, env=ENV, now=2000.0)

    def test_a_resent_item_is_its_own_on_the_queue_and_in_the_done_records(self):
        wanted = item(commit="new", run="R-1")
        ids = {d.dedup(wanted), d.dedup(wanted | {"resent": "publish"}), d.dedup(wanted | {"resent": "daily"})}
        self.assertEqual(len(ids), 3)


class Floor(unittest.TestCase):
    def test_floor_changes_the_commit_alone(self):
        current = item("collect", batch_id="b", attempt=2)
        floored = d.floor(current, "new")
        self.assertEqual(floored, current | {"commit": "new"})
        # The same item: its done record and queued mark are the ones it was sent with.
        self.assertEqual((d.done_key(floored), d.group(floored["kind"], TOWN)),
                         (d.done_key(current), d.group(current["kind"], TOWN)))

    def test_the_floor_command_prints_the_item_at_the_commit(self):
        out = subprocess.run([sys.executable, str(Path(__file__).with_name("daily_aws.py")), "floor", "abc"],
                             env={**os.environ, "ITEM": json.dumps(item())}, capture_output=True, text=True,
                             check=True).stdout
        self.assertEqual(json.loads(out), item() | {"commit": "abc"})


def git(root, *a, when="2026-12-01T00:00:00Z"):
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": os.environ["PATH"], "HOME": str(root),
           "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-C", str(root), *a], env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


class FloorBlock(unittest.TestCase):
    """daily-town.sh's floor, run on its own against a repository standing in for origin, with daily_aws.py's floor
    written down and the script it runs again standing in for itself."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.origin = Path(self.tmp.name) / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        (self.origin / "workers").mkdir()
        # The script run again: where it runs, and with what.
        (self.origin / "workers" / "daily-town.sh").write_text(
            'echo "again ${FLOORED:-} $(git -C "$(dirname "$0")/.." rev-parse HEAD) $ITEM"\n')
        self.commits = {}

    def commit(self, name, engine, when):
        (self.origin / "engine-version").write_text(engine + "\n")
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "--allow-empty", "-m", name, when=when)
        self.commits[name] = git(self.origin, "rev-parse", "HEAD")

    def run_block(self, at: str, floored: str = "") -> str:
        script = (Path(__file__).parent / "daily-town.sh").read_text()
        older = re.search(r"^not_older\(\) \{\n.*?^\}\n", script, re.S | re.M).group(0)
        block = re.search(r'^if \[ -z "\$\{FLOORED:-\}" \].*?^fi\n', script, re.S | re.M).group(0)
        root = Path(self.tmp.name) / f"root-{len(list(Path(self.tmp.name).iterdir()))}"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(root)], check=True, capture_output=True)
        git(root, "checkout", "-q", self.commits[at])
        program = (f'set -euo pipefail\nroot={root}\nNETWORK_COMMIT={self.commits[at]}\nFLOORED={floored}\n'
                   f'PUBLICK_ENGINE_VERSION=v1\naws_py() {{ echo "$1:$2"; }}\n{older}{block}echo "here $(git -C '
                   f'"$root" rev-parse HEAD)"\n')
        return subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=True,
                              env={"PATH": os.environ["PATH"], "HOME": self.tmp.name}).stdout.strip()

    def test_a_later_main_on_the_image_s_engine_is_run_once(self):
        self.commit("item", "v1", "2026-12-10T00:00:00Z")
        self.commit("head", "v1", "2026-12-14T00:00:00Z")
        head = self.commits["head"]
        self.assertEqual(self.run_block("item"), f"again 1 {head} floor:{head}")
        # Once a job: run again, it stays where it is.
        self.assertEqual(self.run_block("item", floored="1"), f"here {self.commits['item']}")

    def test_main_at_the_item_s_commit_runs_there(self):
        self.commit("item", "v1", "2026-12-10T00:00:00Z")
        self.assertEqual(self.run_block("item"), f"here {self.commits['item']}")

    def test_a_main_pinning_another_engine_isnt_run(self):
        self.commit("item", "v1", "2026-12-10T00:00:00Z")
        self.commit("head", "v2", "2026-12-14T00:00:00Z")
        self.assertEqual(self.run_block("item"), f"here {self.commits['item']}")

    def test_a_main_behind_the_item_s_commit_isnt_run(self):
        self.commit("head", "v1", "2026-12-01T00:00:00Z")
        self.commit("item", "v1", "2026-12-10T00:00:00Z")
        git(self.origin, "branch", "-q", "item-branch")
        git(self.origin, "reset", "-q", "--hard", self.commits["head"])
        self.assertEqual(self.run_block("item"), f"here {self.commits['item']}")


class CommitTime(unittest.TestCase):
    def test_a_commit_s_time_or_none(self):
        with tempfile.TemporaryDirectory() as root:
            git(root, "init", "-q")
            git(root, "commit", "-q", "--allow-empty", "-m", "c", when="2026-12-10T00:00:00Z")
            self.assertEqual(d.commit_time(Path(root), git(root, "rev-parse", "HEAD")), 1796860800)
            self.assertIsNone(d.commit_time(Path(root), "0" * 40))
            self.assertIsNone(d.commit_time(Path(root) / "none", "HEAD"))


if __name__ == "__main__":
    unittest.main()
