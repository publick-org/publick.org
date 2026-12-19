"""archive_aws.py, and the archive items' keys in daily_aws.py, with stand-ins for SQS, DynamoDB and ECR:
python -m unittest discover -s workers"""

import fnmatch
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import archive_aws as a  # noqa: E402
import daily_aws as d  # noqa: E402
from test_daily_aws import Table  # noqa: E402

# The keys the archive job's role may write in the daily table (publick-internal's infra/production/archive.tf).
ROLE_KEYS = ("done:*-archive-*", "queued:*:archive")


class Sqs:
    def __init__(self, fail=()):
        self.sent, self.deleted, self.fail = [], [], set(fail)

    def send_message_batch(self, QueueUrl, Entries):
        failed = []
        for e in Entries:
            if json.loads(e["MessageBody"])["town"] in self.fail:
                failed.append({"Id": e["Id"], "Code": "Throttled"})
            else:
                self.sent.append((QueueUrl, e))
        return {"Failed": failed}

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        return {"Attributes": {n: "0" for n in AttributeNames}}

    def delete_message(self, **k):
        self.deleted.append(k)


class Ecr:
    def __init__(self, tags=("v1.0.0-daily", "current-daily")):
        self.tags = list(tags)

    def describe_images(self, repositoryName, imageIds):
        return {"imageDetails": [{"imageTags": self.tags}]}


ENV = {"ARCHIVE_QUEUE_URL": "https://sqs/archive.fifo", "ENGINE_VERSION": "v1.0.0",
       "ENGINE_IMAGE_REPOSITORY": "x/publick-engine", "QUEUE_URL": "https://sqs/archive.fifo", "RECEIPT_HANDLE": "h"}
COMMIT = "a" * 40


def town(root: Path, folder: str, config: str) -> None:
    (root / "towns" / folder / "config").mkdir(parents=True)
    (root / "towns" / folder / "config" / f"{folder}.toml").write_text(config)


class Where(unittest.TestCase):
    def test_each_town_in_one_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            town(root, "on-aws-ma", '[runs]\narchive = "aws"\n[town_data]\nmode = "store"\n')
            town(root, "said-github-ma", '[runs]\narchive = "github"\n[town_data]\nmode = "store"\n')
            town(root, "unset-ma", '[town_data]\nmode = "store"\n')
            town(root, "daily-only-ma", '[runs]\ndaily = "aws"\n[town_data]\nmode = "store"\n')
            town(root, "not-store-ma", '[runs]\narchive = "aws"\n')
            town(root, "wrong-ma", '[runs]\narchive = "batch"\n[town_data]\nmode = "store"\n')
            names = ["on-aws-ma", "said-github-ma", "unset-ma", "daily-only-ma", "not-store-ma", "wrong-ma", "none-ma"]
            err = io.StringIO()
            with redirect_stderr(err):
                found = a.split(root, names)
        self.assertEqual(found["aws"], ["on-aws-ma"])
        self.assertEqual(sorted(found["github"] + found["aws"]), sorted(names))
        self.assertIn('not-store-ma: [runs] archive = "aws" needs [town_data] mode = "store"', err.getvalue())
        # Refused by the engine's config check, or by town_config.runs_on with an engine that doesn't check it.
        self.assertRegex(err.getvalue(), r"wrong-ma: .*\[runs\] archive (is|should be)")


class Skip(unittest.TestCase):
    def test_limited_vendors_less_those_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            limits = Path(tmp) / "vendor-limits.json"
            limits.write_text(json.dumps({"opengov": 2, "civicplus": 3, "granicus": 4}))
            self.assertEqual(a.skip(limits), "civicplus,granicus")
            self.assertEqual(a.skip(Path(tmp) / "none.json"), "")
            self.assertEqual(a.gated(limits), "civicplus,granicus,opengov")
            self.assertEqual(a.gated(Path(tmp) / "none.json"), "")

    def test_the_networks_own_file(self):
        self.assertNotIn("opengov", a.skip().split(","))


class Dispatch(unittest.TestCase):
    def run_dispatch(self, towns, sqs=None, table=None, ecr=None, now=1000.0):
        sqs, table = sqs or Sqs(), table if table is not None else Table()
        out = io.StringIO()
        with redirect_stdout(out):
            status = a.dispatch(towns, COMMIT, "77-1", sqs, table, ecr or Ecr(), env=ENV, now=now, wait=0)
        return status, sqs, table, out.getvalue()

    def test_each_town_its_own_archive_group_and_mark(self):
        status, sqs, table, out = self.run_dispatch(["rockport-ma", "salem-ma"])
        self.assertEqual(status, 0)
        self.assertEqual([e["MessageGroupId"] for _, e in sqs.sent], ["rockport-ma:archive", "salem-ma:archive"])
        self.assertEqual({q for q, _ in sqs.sent}, {ENV["ARCHIVE_QUEUE_URL"]})
        body = json.loads(sqs.sent[0][1]["MessageBody"])
        self.assertEqual(body, {"kind": "archive", "town": "rockport-ma", "commit": COMMIT, "run": "77-1"})
        self.assertEqual(set(table.items), {"queued:rockport-ma:archive", "queued:salem-ma:archive"})
        self.assertEqual(table.items["queued:rockport-ma:archive"]["until"], 1000 + a.QUEUED_HOURS * 3600)
        for key in table.items:
            self.assertTrue(any(fnmatch.fnmatch(key, k) for k in ROLE_KEYS), key)
        self.assertIn("Sent 2 towns", out)

    def test_a_daily_mark_doesnt_hold_the_archive_back(self):
        table = Table()
        table.items["queued:rockport-ma:daily"] = {"key": "queued:rockport-ma:daily", "until": 99999, "run": "1"}
        status, sqs, table, _ = self.run_dispatch(["rockport-ma"], table=table)
        self.assertEqual(status, 0)
        self.assertEqual(len(sqs.sent), 1)
        self.assertEqual(table.items["queued:rockport-ma:daily"]["run"], "1")

    def test_a_town_still_queued_isnt_sent_again(self):
        table = Table()
        self.run_dispatch(["rockport-ma"], table=table)
        status, sqs, _, out = self.run_dispatch(["rockport-ma"], table=table, now=1000.0 + 86400)
        self.assertEqual(status, 0)
        self.assertEqual(sqs.sent, [])
        self.assertIn("Still queued or running from an earlier night, so not sent again: rockport-ma", out)
        # Past its mark, the next night's send goes through.
        _, sqs, _, _ = self.run_dispatch(["rockport-ma"], table=table, now=1000.0 + a.QUEUED_HOURS * 3600 + 1)
        self.assertEqual(len(sqs.sent), 1)

    def test_a_failed_send_takes_its_mark_back(self):
        status, sqs, table, out = self.run_dispatch(["rockport-ma", "salem-ma"], sqs=Sqs(fail={"salem-ma"}))
        self.assertEqual(status, 1)
        self.assertEqual(set(table.items), {"queued:rockport-ma:archive"})
        self.assertIn("::error::salem-ma: its archive on AWS: not sent: Throttled", out)

    def test_nothing_sent_without_the_engines_image(self):
        status, sqs, table, out = self.run_dispatch(["rockport-ma"], ecr=Ecr(tags=("v1.0.0-daily",)))
        self.assertEqual(status, 1)
        self.assertEqual((sqs.sent, table.items), ([], {}))
        self.assertIn("Not archived on AWS", out)


class Worker(unittest.TestCase):
    """daily_aws.py's ran and finish, as archive-town.sh uses them."""

    def test_finish_records_its_own_keys_and_leaves_the_daily_mark(self):
        table, sqs = Table(), Sqs()
        item = a.item_for("rockport-ma", COMMIT, "77-1")
        self.assertTrue(d.mark_queued(table, item, 1000.0, a.QUEUED_HOURS))
        table.items["queued:rockport-ma:daily"] = {"key": "queued:rockport-ma:daily", "until": 99999, "run": "5"}
        self.assertFalse(d.done(table, item))
        with redirect_stdout(io.StringIO()):
            d.finish(sqs, table, item, env=ENV, now=1000.0)
        self.assertTrue(d.done(table, item))
        self.assertNotIn("queued:rockport-ma:archive", table.items)
        self.assertIn("queued:rockport-ma:daily", table.items)
        self.assertEqual(len(sqs.deleted), 1)
        for key in table.items:
            if key != "queued:rockport-ma:daily":
                self.assertTrue(any(fnmatch.fnmatch(key, k) for k in ROLE_KEYS), key)

    def test_the_daily_kinds_keep_their_groups(self):
        self.assertEqual(d.group("daily", "t"), "t:daily")
        self.assertEqual(d.group("collect", "t"), "t:daily")
        self.assertEqual(d.group("first", "t"), "t:daily")
        self.assertEqual(d.group("publish", "t"), "t:publish")
        self.assertEqual(d.group("archive", "t"), "t:archive")
        self.assertEqual(d.group("archive-fresh", "t"), "t:archive-fresh")


if __name__ == "__main__":
    unittest.main()
