"""daily_aws.py's town first fetches, with stand-ins for SQS, DynamoDB, S3 and SNS: python -m unittest discover -s workers"""

import argparse
import io
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import daily_aws as d  # noqa: E402


class Conditional(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class Denied(Exception):
    response = {"Error": {"Code": "AccessDeniedException", "Message": "User: arn:aws:sts::111122223333:assumed-role/x"}}


class Table:
    def __init__(self):
        self.items = {}

    def put_item(self, Item, ConditionExpression=None, **k):
        current = self.items.get(Item["key"])
        if ConditionExpression and current and current.get("until", 0) >= k["ExpressionAttributeValues"][":now"]:
            raise Conditional()
        self.items[Item["key"]] = dict(Item)

    def update_item(self, Key, UpdateExpression, ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues):
        current = self.items.get(Key["key"])
        if not current or current.get("run") != ExpressionAttributeValues[":run"]:
            raise Conditional()
        current.update(run=ExpressionAttributeValues[":new"], until=ExpressionAttributeValues[":until"])

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None):
        current = self.items.get(Key["key"])
        if ConditionExpression and (not current or current.get("run") != ExpressionAttributeValues[":run"]):
            raise Conditional()
        self.items.pop(Key["key"], None)

    def get_item(self, Key, ConsistentRead=True):
        return {"Item": dict(self.items[Key["key"]])} if Key["key"] in self.items else {}


class Sqs:
    def __init__(self):
        self.sent = []

    def send_message_batch(self, QueueUrl, Entries):
        self.sent += [(QueueUrl, e) for e in Entries]
        return {}

    def delete_message(self, **k):
        pass


class S3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = json.loads(Body)


class Sns:
    def __init__(self):
        self.told = []

    def publish(self, TopicArn, Subject, Message):
        self.told.append((Subject, json.loads(Message)))


ENV = {"FIRST_QUEUE_URL": "first", "DAILY_QUEUE_URL": "daily", "TOWN_DATA_BUCKET": "b", "ALERTS_TOPIC_ARN": "t",
       "ENGINE_VERSION": "v1.0.0", "ENGINE_IMAGE_REPOSITORY": "x/publick-engine", "QUEUE_URL": "first",
       "RECEIPT_HANDLE": "h"}
MARK = "queued:bangor-me:daily"


def dispatch_args(**k):
    return argparse.Namespace(**{"towns": "bangor-me", "commit": "c" * 40, "run": "R-1", "fetch": True, "deploy": True,
                                 "sources": "", "sample": True, "force": False, "batch": True, "allowance_share": "0.03",
                                 "backlog_share": "0.006", "full_towns": "", "first": 3} | k)


class FirstFetchesTest(unittest.TestCase):
    def setUp(self):
        self.patches = {"conditional_failed": d.conditional_failed, "image_waited": d.image_waited,
                        "queue_state": d.queue_state}
        d.conditional_failed = lambda e: isinstance(e, Conditional)
        d.image_waited = lambda *a, **k: None
        d.queue_state = lambda *a: None
        self.table, self.sqs, self.s3, self.sns = Table(), Sqs(), S3(), Sns()
        # A town of its own, so no town's config in the repository changes what these test.
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        (self.root / "towns" / "bangor-me" / "config").mkdir(parents=True)
        (self.root / "towns" / "bangor-me" / "config" / "town.toml").write_text(
            '[runs]\ndaily = "aws"\n\n[town_data]\nmode = "store"\n\n[storage]\nprefix = "bangor-me"\n')

    def tearDown(self):
        for name, value in self.patches.items():
            setattr(d, name, value)
        self.dir.cleanup()

    def first_item(self):
        self.assertEqual(d.dispatch(dispatch_args(root=self.root), self.sqs, self.table, None, env=ENV, now=1000), 0)
        url, entry = self.sqs.sent.pop()
        self.assertEqual((url, entry["MessageGroupId"]), ("first", "bangor-me:daily"))
        return json.loads(entry["MessageBody"])

    def again(self, item, waiting, **k):
        return d.again(self.sqs, self.table, self.s3, self.sns, item, waiting, k.pop("failed", ""), k.pop("ok", True),
                       "bangor-me", env=k.pop("env", ENV), now=k.pop("now", 2000), **k)

    def test_dispatch_sends_one_first_item_with_the_prefix_and_the_shares_spread_over_its_runs(self):
        item = self.first_item()
        self.assertEqual((item["kind"], item["first_run"], item["first_left"], item["prefix"]), ("first", 1, 3, "bangor-me"))
        # The dispatch's shares, spread over its three runs: together, never more than the one run was given.
        self.assertAlmostEqual(float(item["allowance_share"]) * 3, 0.03)
        self.assertAlmostEqual(float(item["backlog_share"]) * 3, 0.006)
        self.assertEqual(d.share_of("", 3), "")

    def test_dispatch_from_the_backlog_gives_the_first_run_half_the_shares_within_the_most_runs(self):
        self.assertEqual(d.dispatch(dispatch_args(root=self.root, first="backlog"), self.sqs, self.table, None, env=ENV,
                                    now=1000), 0)
        item = json.loads(self.sqs.sent.pop()[1]["MessageBody"])
        self.assertEqual((item["first_left"], item["first_by"], item["first_sized"]), (d.FIRST_MOST_RUNS, "backlog", False))
        self.assertAlmostEqual(float(item["allowance_share"]), 0.015)
        self.assertAlmostEqual(float(item["first_allowance_share_left"]), 0.015)
        for bad in ("0", "100", "lots", ""):
            self.assertIsNone(d.first_most(bad))

    def test_runs_from_the_backlog_are_sized_by_what_a_run_read_and_end_when_spent(self):
        item = d.first_next({"run": "R", "first_run": 1, "first_left": 99, "first_by": "backlog", "first_sized": False,
                             "first_allowance_share_left": "0.015", "first_backlog_share_left": ""}, 334, "", True)[0]
        # Run 1 can't be measured: run 2 goes, still unsized, with half of what's left.
        self.assertEqual((item["first_run"], item["first_left"], item["first_sized"]), (2, 98, False))
        self.assertAlmostEqual(float(item["allowance_share"]), 0.0075)
        self.assertEqual(item["backlog_share"], "")
        # Run 2 read 334 - 274 = 60: 274 waiting take five more runs, and what's left of the shares is spread over them.
        nxt, state, why = d.first_next(item, 274, "", True)
        self.assertEqual((state, nxt["first_run"], nxt["first_left"], nxt["first_sized"]), ("going", 3, 5, True))
        self.assertIn("at most 7 runs", why)
        self.assertAlmostEqual(float(nxt["allowance_share"]), 0.0075 / 5)
        given = float(item["allowance_share"]) + float(nxt["allowance_share"])
        for _ in range(4):
            nxt = d.first_next(nxt, nxt["first_waiting"] - 60, "", True)[0]
            given += float(nxt["allowance_share"])
        self.assertEqual(nxt["first_run"], 7)
        # Together, never more than the dispatch's share.
        self.assertAlmostEqual(0.015 + given, 0.03)
        end = d.first_next(nxt, 20, "", True)
        self.assertEqual(end[1], "stopped")
        self.assertIn("as many as the backlog asked for", end[2])

    def test_the_sized_runs_stay_within_the_most_runs(self):
        item = {"run": "R", "first_run": 2, "first_left": 98, "first_by": "backlog", "first_sized": False,
                "first_waiting": 10000, "first_counted": True}
        self.assertEqual(d.first_next(item, 9999, "", True)[0]["first_left"], d.FIRST_MOST_RUNS - 2)

    def test_unsized_runs_go_on_through_unknown_counts_but_stop_unsized_after_four(self):
        item = {"run": "R", "first_run": 1, "first_left": 99, "first_by": "backlog", "first_sized": False}
        # Run 1 cut off, run 2 counts 300, run 3 cut off: none of them measured, so none sized.
        for waiting in (None, 300, None):
            item, state, _ = d.first_next(item, waiting, "", True)
            self.assertEqual((state, item["first_sized"]), ("going", False))
        nxt, state, why = d.first_next(item, 180, "", True)
        # 300 -> unknown -> 180 is two runs' drop, not one's: not sized from it, and the fourth unsized run stops.
        self.assertEqual((nxt, state), (None, "stopped"))
        self.assertIn("couldn't be told", why)

    def test_a_drop_across_an_unknown_count_does_not_size_the_runs(self):
        item = {"run": "R", "first_run": 2, "first_left": 98, "first_by": "backlog", "first_sized": False,
                "first_waiting": 300, "first_counted": False}
        self.assertFalse(d.first_next(item, 180, "", True)[0]["first_sized"])
        # A typed number of runs goes on through unknown counts, as before.
        typed = {"run": "R", "first_run": 2, "first_left": 4, "first_by": "runs", "first_sized": True}
        self.assertEqual(d.first_next(typed, None, "", True)[1], "going")

    def test_an_item_sent_before_the_backlog_runs_keeps_its_shares_and_its_number(self):
        old = {"run": "R", "first_run": 1, "first_left": 3, "allowance_share": "0.01", "backlog_share": "0.002"}
        nxt = d.first_next(old, 50, "", True)[0]
        self.assertEqual((nxt["allowance_share"], nxt["backlog_share"], nxt["first_left"]), ("0.01", "0.002", 2))

    def test_dispatch_fails_for_a_town_still_queued(self):
        self.table.items[MARK] = {"run": "other", "until": 10 ** 10}
        self.assertEqual(d.dispatch(dispatch_args(root=self.root), self.sqs, self.table, None, env=ENV, now=1000), 1)
        self.assertEqual(self.sqs.sent, [])

    def test_each_run_sends_the_next_with_the_mark_handed_over_until_the_runs_are_spent(self):
        item = self.first_item()
        dedups = set()
        for waiting in (50, 20):
            self.assertEqual(self.again(item, waiting), "going")
            url, entry = self.sqs.sent.pop()
            nxt = json.loads(entry["MessageBody"])
            dedups.add(entry["MessageDeduplicationId"])
            d.finish(self.sqs, self.table, item, env=ENV, now=2000)  # leaves the handed-over mark alone
            self.assertEqual(self.table.items[MARK]["run"], nxt["run"])
            self.assertEqual(nxt["allowance_share"], item["allowance_share"])
            item = nxt
        self.assertEqual(len(dedups), 2)
        self.assertEqual(self.again(item, 5), "stopped")
        self.assertEqual(self.s3.objects["bangor-me/first-fetches.json"]["state"], "stopped")
        self.assertEqual(self.sns.told[-1][0], "First fetches of bangor-me: stopped")
        d.finish(self.sqs, self.table, item, env=ENV, now=2000)
        self.assertNotIn(MARK, self.table.items)

    def test_first_next_ends_on_done_a_stall_a_failed_source_or_an_unsaved_run(self):
        self.assertEqual(d.first_next({"run": "R", "first_run": 1, "first_left": 4}, 0, "", True)[1], "done")
        stalled = {"run": "R", "first_run": 2, "first_left": 4, "first_waiting": 10, "first_stalls": 1}
        self.assertEqual(d.first_next(stalled, 10, "", True)[1], "stopped")
        self.assertEqual(d.first_next(stalled, None, "x.gov", True)[1], "stopped")
        self.assertEqual(d.first_next(stalled, None, "", False)[1], "stopped")
        going = d.first_next({"run": "R", "first_run": 1, "first_left": 4}, None, "", True)
        self.assertEqual((going[1], going[0]["run"], going[0]["first_run"]), ("going", "R~2", 2))

    def test_a_second_handover_from_the_same_run_is_refused_and_the_mark_s_time_refreshed(self):
        current = {"kind": "first", "town": "bangor-me", "run": "R"}
        d.mark_queued(self.table, current, 1000)
        self.assertTrue(d.hand_over(self.table, current, {**current, "run": "R~2"}, 5000))
        self.assertEqual(self.table.items[MARK]["until"], 5000 + d.QUEUED_HOURS * 3600)
        self.assertFalse(d.hand_over(self.table, current, {**current, "run": "R~2"}, 5100))

    def test_a_retry_after_the_handover_sends_the_next_run_again_and_writes_nothing(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)
        self.again(item, 40)
        first = self.sqs.sent.pop()[1]
        self.s3.objects.clear()
        # Run 1's job tried again: run 2's mark is there. Its send is made again, with the same dedup id.
        self.assertEqual(self.again(item, 40), "going")
        self.assertEqual(self.sqs.sent.pop()[1]["MessageDeduplicationId"], first["MessageDeduplicationId"])
        self.assertEqual(self.s3.objects, {})
        # A later run's mark (run 3): nothing at all.
        self.table.items[MARK]["run"] = "R-1~3"
        self.assertEqual(self.again(item, 40), "going")
        self.assertEqual(self.sqs.sent, [])

    def test_a_retry_s_resend_keeps_the_commit_and_the_wait_for_the_collect(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)
        self.again(item, 40, commit="f" * 40, after=2600)
        first = json.loads(self.sqs.sent.pop()[1]["MessageBody"])
        self.assertEqual((first["commit"], first["not_before"]), ("f" * 40, 2600))
        self.assertEqual(self.again(item, 40, commit="f" * 40, after=2600), "going")
        self.assertEqual(json.loads(self.sqs.sent.pop()[1]["MessageBody"]), first)

    def test_a_retry_whose_run_ends_them_lets_the_handed_mark_go_and_writes_the_end(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)
        self.again(item, 40)
        self.sqs.sent.pop()
        self.s3.objects.clear()
        # Run 1's job tried again, and this time its run says done (nothing waiting): run 2 won't come.
        self.assertEqual(self.again(item, 0), "done")
        self.assertEqual(self.sqs.sent, [])
        self.assertNotIn(MARK, self.table.items)
        self.assertEqual(self.s3.objects["bangor-me/first-fetches.json"]["state"], "done")
        self.assertEqual(self.sns.told[-1][1]["state"], "done")

    def test_an_error_before_the_handover_ends_them_by_its_code_alone_and_leaves_the_mark_to_finish(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)

        def denied(**k):
            raise Denied("no")
        self.table.update_item = denied
        self.assertEqual(self.again(item, 40), "stopped")
        why = self.s3.objects["bangor-me/first-fetches.json"]["why"]
        self.assertIn("AccessDeniedException", why)
        self.assertNotIn("arn:", why)
        self.assertNotIn("arn:", json.dumps(self.sns.told))
        # The mark is still this run's: finish() lets it go.
        self.assertEqual(self.table.items[MARK]["run"], item["run"])
        d.finish(self.sqs, self.table, item, env=ENV, now=2000)
        self.assertNotIn(MARK, self.table.items)

    def test_an_error_after_the_handover_takes_the_mark_back(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)
        send = d.send

        def broken(*a):
            raise Denied("no")
        d.send = broken
        try:
            self.assertEqual(self.again(item, 40), "stopped")
        finally:
            d.send = send
        self.assertNotIn(MARK, self.table.items)
        self.assertNotIn("arn:", json.dumps(self.s3.objects))

    def test_a_send_that_fails_after_the_handover_takes_the_mark_back(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)

        def broken(QueueUrl, Entries):
            raise Denied("no")
        self.sqs.send_message_batch = broken
        self.assertEqual(self.again(item, 40), "stopped")
        self.assertNotIn(MARK, self.table.items)
        self.assertNotIn("arn:", self.s3.objects["bangor-me/first-fetches.json"]["why"])
        self.assertEqual(d.send(self.sqs, "first", [item]), {"bangor-me": "not sent: AccessDeniedException"})

    def test_with_no_queue_set_nothing_is_handed_over(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)
        self.assertEqual(self.again(item, 40, env={k: v for k, v in ENV.items() if k != "FIRST_QUEUE_URL"}), "stopped")
        self.assertEqual(self.table.items[MARK]["run"], item["run"])

    def test_the_next_run_takes_the_commit_given(self):
        item = self.first_item()
        d.mark_queued(self.table, item, 1000)
        self.again(item, 40, commit="f" * 40)
        self.assertEqual(json.loads(self.sqs.sent.pop()[1]["MessageBody"])["commit"], "f" * 40)

    def test_a_collect_after_a_first_run_carries_none_of_its_count(self):
        item = self.first_item()
        d.follow(self.sqs, item, "batch-1", 0, env=ENV)
        url, entry = self.sqs.sent.pop()
        self.assertEqual((url, entry["MessageGroupId"]), ("daily", "bangor-me:daily"))
        self.assertFalse([k for k in json.loads(entry["MessageBody"]) if k.startswith("first_")])

    def test_dispatch_marks_a_canary_s_item_and_its_collect_keeps_the_mark(self):
        # The network's only town is its canary (the engine's canaries()).
        item = self.first_item()
        self.assertIs(item["canary"], True)
        d.follow(self.sqs, item, "batch-1", 0, env=ENV)
        self.assertIs(json.loads(self.sqs.sent.pop()[1]["MessageBody"])["canary"], True)

    def test_dispatch_marks_only_the_canaries(self):
        self.patches["canaries_of"] = d.canaries_of
        d.canaries_of = lambda root: {"other-me"}
        self.assertNotIn("canary", self.first_item())

    def test_without_the_canaries_no_item_is_marked(self):
        self.patches["canaries_of"] = d.canaries_of
        import pipeline.network as network
        real = network.canaries

        def broken(root):
            raise SystemExit("no config")
        network.canaries = broken
        try:
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertNotIn("canary", self.first_item())
            self.assertIn("::warning::", err.getvalue())
        finally:
            network.canaries = real

    def test_a_publish_dispatch_marks_none(self):
        self.patches["canaries_of"] = d.canaries_of
        d.canaries_of = lambda root: self.fail("a publish needs no canaries")
        self.assertEqual(d.dispatch(dispatch_args(root=self.root, fetch=False, first=""), self.sqs, self.table,
                                    None, env=ENV, now=1000), 0)
        self.assertTrue(self.sqs.sent)
        for _, entry in self.sqs.sent:
            self.assertNotIn("canary", json.loads(entry["MessageBody"]))


class Answer:
    def __init__(self, status, body):
        self.status, self.body = status, body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def answering(status=200, body=b"", error=None):
    """A stand-in for urllib's opener: the site's answer, or an error raised."""
    asked = []

    def opener(request, timeout=None):
        asked.append(request)
        if error:
            raise error
        if status != 200:
            import urllib.error
            raise urllib.error.HTTPError(request.full_url, status, "", {}, __import__("io").BytesIO(body))
        return Answer(status, body)
    opener.asked = asked
    return opener


class AlertsSend(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.record = Path(self.dir.name) / "run.json"
        self.record.write_text(json.dumps({"finished_at": "2026-12-14T10:00:00+00:00", "deployed": True}))

    def tearDown(self):
        self.dir.cleanup()

    def send(self, opener, at, env=None):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = d.alerts("salem.example", self.record, env={"ALERTS_HOOK_SECRET": "s"} if env is None else env,
                            opener=opener, at=at)
        self.assertEqual(code, 0)
        self.log = out.getvalue()
        return json.loads(self.record.read_text())

    def test_a_send_is_written_in_the_run_record_as_it_went(self):
        opener = answering(body=b'{"ok": true, "sent": 3, "removed": 0, "mentions": 5}')
        record = self.send(opener, "2026-12-14T10:05:00+00:00")
        self.assertEqual(opener.asked[0].full_url, "https://salem.example/alerts/send")
        self.assertEqual(opener.asked[0].get_header("Authorization"), "Bearer s")
        self.assertEqual(record["deployed"], True)
        self.assertEqual(record["alerts_send"], {"at": "2026-12-14T10:05:00+00:00", "result": "sent",
                                                 "why": "3 emailed", "last_ok_at": "2026-12-14T10:05:00+00:00"})
        for body in (b'{"ok": true, "sent": 0, "mentions": 0}', b'{"ok": true, "skipped": "sent today", "sent": 0}'):
            record = self.send(answering(body=body), "2026-12-15T10:05:00+00:00")
            self.assertEqual(record["alerts_send"]["result"], "nothing")
        self.assertNotIn("::warning::", self.log)
        record = self.send(answering(body=b'{"ok": true, "sent": 0, "held": 2}'), "2026-12-15T10:06:00+00:00")
        self.assertEqual((record["alerts_send"]["result"], record["alerts_send"]["why"]),
                         ("nothing", "none emailed, 2 held for the next day's send"))
        self.assertEqual(sorted(p.name for p in Path(self.dir.name).iterdir()), ["run.json"])

    def test_a_failed_send_is_written_with_why_and_since_when(self):
        self.send(answering(body=b'{"ok": true, "sent": 1}'), "2026-12-13T10:05:00+00:00")
        record = self.send(answering(502, b'{"ok": false, "sent": 1, "failed": 2}'), "2026-12-14T10:05:00+00:00")
        self.assertEqual(record["alerts_send"], {
            "at": "2026-12-14T10:05:00+00:00", "result": "failed", "why": 'HTTP 502: {"ok": false, "sent": 1, "failed": 2}',
            "last_ok_at": "2026-12-13T10:05:00+00:00", "failed_since": "2026-12-14T10:05:00+00:00"})
        self.assertIn("::warning::Address alerts for salem.example weren't sent", self.log)
        # Failing again: since the first of them, and the last good send kept.
        record = self.send(answering(error=OSError("no route")), "2026-12-15T10:05:00+00:00")
        self.assertEqual(record["alerts_send"]["why"], "couldn't be reached (OSError)")
        self.assertEqual(record["alerts_send"]["failed_since"], "2026-12-14T10:05:00+00:00")
        self.assertEqual(record["alerts_send"]["last_ok_at"], "2026-12-13T10:05:00+00:00")
        # A good send ends the failures.
        record = self.send(answering(body=b'{"ok": true, "sent": 0}'), "2026-12-16T10:05:00+00:00")
        self.assertNotIn("failed_since", record["alerts_send"])

    def test_a_send_that_cant_be_made_is_a_failed_one(self):
        opener = answering()
        record = self.send(opener, "2026-12-14T10:05:00+00:00", env={})
        self.assertEqual(record["alerts_send"]["why"], "ALERTS_HOOK_SECRET isn't set")
        self.assertEqual(opener.asked, [])
        # A 200 that isn't the forms' answer (a page, a route that changed) isn't a send.
        record = self.send(answering(body=b"<html>not found</html>"), "2026-12-14T10:06:00+00:00")
        self.assertEqual((record["alerts_send"]["result"], record["alerts_send"]["why"]),
                         ("failed", "HTTP 200, not the forms' answer"))
        record = self.send(answering(504, b"<html>\n<body>Gateway Timeout | x</body>\n</html>"), "2026-12-14T10:06:30+00:00")
        self.assertEqual(record["alerts_send"]["why"], "HTTP 504, not the forms' answer")

        # Anything else that stops it is recorded too, rather than lost in the log.
        def broken(request, timeout=None):
            raise RuntimeError("boom")
        record = self.send(broken, "2026-12-14T10:07:00+00:00")
        self.assertEqual(record["alerts_send"]["why"], "couldn't be reached (RuntimeError)")

    def test_without_a_record_the_send_is_said_alone(self):
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            self.assertEqual(d.alerts("salem.example", None, env={"ALERTS_HOOK_SECRET": "s"},
                                      opener=answering(body=b'{"ok": true, "sent": 1}')), 0)
        self.assertNotIn("alerts_send", json.loads(self.record.read_text()))

    def test_a_record_that_cant_be_read_is_said_and_fails(self):
        import io
        from contextlib import redirect_stdout
        self.record.write_text("not json")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(d.alerts("salem.example", self.record, env={}, at="2026-12-14T10:05:00+00:00"), 1)


class VendorLimits(unittest.TestCase):
    def test_limits_are_named_as_the_engine_asks(self):
        # The engine asks the gate by its vendor's or host's name, lower case, anything but letters, digits and dots
        # made a hyphen (pipeline/http.py gate_slug): a key written otherwise would never be asked for.
        for vendor, limit in d.limits().items():
            self.assertRegex(vendor, r"^[a-z0-9.]+(-[a-z0-9.]+)*$")
            self.assertTrue(isinstance(limit, int) and limit >= 1, vendor)
        # The Open Meetings portal's reader's own vendor name (its Reader), four towns at a time: each reader waits 5
        # seconds between requests, so the portal is asked at most about once every 1.25 seconds.
        self.assertEqual(d.limits().get("opengov"), 4)


class VendorTable:
    """The daily table's vendor items, written only over the version last read, as DynamoDB's condition does."""

    def __init__(self):
        self.items = {}

    def get_item(self, Key, ConsistentRead=True):
        return {"Item": json.loads(json.dumps(self.items[Key["key"]]))} if Key["key"] in self.items else {}

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None):
        current = self.items.get(Item["key"])
        if current is not None and (ExpressionAttributeValues or {}).get(":v") != current["version"]:
            raise Conditional()
        self.items[Item["key"]] = json.loads(json.dumps(Item))


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class VendorGate(unittest.TestCase):
    def setUp(self):
        self.table, self.clock = VendorTable(), Clock()
        self.conditional = d.conditional_failed
        d.conditional_failed = lambda e: isinstance(e, Conditional)
        self.limits = d.limits
        d.limits = lambda: {"opengov": 1}

    def tearDown(self):
        d.conditional_failed = self.conditional
        d.limits = self.limits

    def take(self, holder, job):
        return d.acquire(self.table, "opengov", holder, 1, clock=self.clock, sleep=self.clock.sleep, job=job)

    def test_a_turn_is_kept_while_its_job_runs_and_freed_soon_after_it_stops(self):
        self.assertTrue(self.take("a", "job-1"))
        # Its job's keeper renews it every KEEP_EVERY: past the lease, it's still held.
        for _ in range(6):
            self.clock.t += d.KEEP_EVERY
            self.assertEqual(d.renew(self.table, "job-1", clock=self.clock, alive=lambda h: True), 1)
        self.assertFalse(self.take("b", "job-2"))
        # The job is killed: no more renewals, and the turn is free within the lease, not hours.
        self.clock.t += d.LEASE_SECONDS - d.GATE_WAIT + 1
        self.assertTrue(self.take("b", "job-2"))
        self.assertLess(d.LEASE_SECONDS, 3600)
        # Another job's keeper renews nothing of it.
        self.assertEqual(d.renew(self.table, "job-1", clock=self.clock, alive=lambda h: True), 0)

    def test_a_shorter_wait_asks_less(self):
        self.assertTrue(self.take("a", "job-1"))
        start = self.clock.t
        self.assertFalse(d.acquire(self.table, "opengov", "b", 1, clock=self.clock, sleep=self.clock.sleep,
                                   job="job-2", wait=0))
        self.assertEqual(self.clock.t, start)

    def test_a_dead_process_turn_isnt_renewed(self):
        import os
        import socket
        here = socket.gethostname()
        self.assertTrue(d.running(f"{here}:{os.getpid()}:abc"))
        self.assertFalse(d.running(f"other-machine:{os.getpid()}:abc"))
        self.assertFalse(d.running(f"{here}:999999999:abc"))
        # A step killed at its timeout left its turn: its job's keeper doesn't keep it up.
        self.assertTrue(self.take(f"{here}:999999999:abc", "job-1"))
        self.assertEqual(d.renew(self.table, "job-1", clock=self.clock), 0)
        self.clock.t += d.LEASE_SECONDS + 1
        self.assertTrue(self.take("b", "job-2"))

    def test_release_lets_the_next_town_in(self):
        self.assertTrue(self.take("a", "job-1"))
        d.release(self.table, "opengov", "a", clock=self.clock)
        self.assertTrue(self.take("b", "job-2"))
        self.assertEqual(self.table.items["vendor:opengov"]["jobs"], {"b": "job-2"})


class Sent:
    def __init__(self):
        self.sent = []

    def send_message_batch(self, QueueUrl, Entries):
        self.sent += [json.loads(e["MessageBody"]) | {"_dedup": e["MessageDeduplicationId"]} for e in Entries]
        return {}


class PutOff(unittest.TestCase):
    report = {"update": {"steps": [
        {"name": "Fetch meetings", "ok": True},
        {"name": "Fetch Open Meetings portal meetings", "ok": False, "error_kind": "vendor_busy"},
        {"name": "Fetch BoardBook meetings", "ok": False, "error_kind": "timeout"}]}}
    item = {"kind": "daily", "town": "pawtucket-ri", "commit": "abc", "run": "77", "fetch": True, "deploy": True,
            "sources": "", "sample": True, "force": False, "batch": True, "allowance_share": "0.02",
            "backlog_share": "0.01"}
    # The engine's network.FOLLOW_ON_STEPS, as daily-town.sh reads them from the image.
    summary = ("Summarize agendas", "Write digest subject")

    def test_busy_steps(self):
        self.assertEqual(d.busy_steps(self.report), ["Fetch Open Meetings portal meetings"])
        self.assertEqual(d.busy_steps({"update": None}), [])

    def test_a_busy_step_is_put_off_alone_and_later(self):
        sqs, env = Sent(), {"DAILY_QUEUE_URL": "q"}
        steps = d.busy_steps(self.report)
        self.assertIsNone(d.defer(sqs, self.item, steps, 1000.0, env=env, wait=lambda a, b: a,
                                  summary_steps=self.summary))
        [nxt] = sqs.sent
        self.assertEqual((nxt["kind"], nxt["steps"], nxt["busy_attempt"], nxt["not_before"]),
                         ("daily", ["Fetch Open Meetings portal meetings", *self.summary], 1, 1000 + d.BUSY_WAIT[0]))
        self.assertTrue(nxt["deploy"] and nxt["fetch"])
        # It summarizes what it fetches, one at a time with the run's allowance share: no batch of its own, since the
        # run it follows may have one waiting for its collect, and no backlog share, so only what it fetched.
        self.assertNotIn("batch", nxt)
        self.assertEqual((nxt["allowance_share"], nxt["backlog_share"]), ("0.02", "0"))
        # Its own id: not taken for the item it follows, nor for its own later attempts.
        self.assertNotEqual(nxt["_dedup"], d.dedup(self.item))
        nxt.pop("_dedup")
        d.defer(sqs, nxt, steps, 2000.0, env=env, wait=lambda a, b: b, summary_steps=self.summary)
        self.assertEqual(sqs.sent[-1]["busy_attempt"], 2)
        self.assertEqual(sqs.sent[-1]["steps"], nxt["steps"])
        self.assertNotEqual(sqs.sent[-1]["_dedup"], d.dedup(nxt))
        # At most BUSY_ATTEMPTS.
        last = dict(nxt, busy_attempt=d.BUSY_ATTEMPTS)
        self.assertIn("taken", d.defer(sqs, last, steps, 3000.0, env=env))


    def test_a_run_of_figures_alone_isnt_summarized_again(self):
        sqs = Sent()
        d.defer(sqs, dict(self.item, sources="figures"), ["Fetch tax bill"], 1000.0, env={"DAILY_QUEUE_URL": "q"},
                summary_steps=self.summary)
        self.assertEqual(sqs.sent[0]["steps"], ["Fetch tax bill"])

    def test_an_engine_without_follow_on_steps_gets_no_summary_steps(self):
        sqs = Sent()
        d.defer(sqs, self.item, ["Fetch Open Meetings portal meetings"], 1000.0, env={"DAILY_QUEUE_URL": "q"})
        self.assertEqual(sqs.sent[0]["steps"], ["Fetch Open Meetings portal meetings"])

    def test_summary_steps_alone_arent_put_off(self):
        sqs = Sent()
        self.assertIsNone(d.defer(sqs, self.item, ["Summarize agendas"], 1000.0, env={"DAILY_QUEUE_URL": "q"},
                                  summary_steps=self.summary))
        self.assertEqual(sqs.sent, [])

    def test_put_off_again_sends_only_the_busy_steps(self):
        # A put-off item for two steps, one of which read this time: the next is for the one still busy.
        sqs, env = Sent(), {"DAILY_QUEUE_URL": "q"}
        current = dict(self.item, busy_attempt=1, steps=["Fetch Open Meetings portal meetings",
                                                         "Fetch BoardBook meetings", *self.summary])
        d.defer(sqs, current, ["Fetch BoardBook meetings"], 1000.0, env=env, summary_steps=self.summary)
        self.assertEqual(sqs.sent[0]["steps"], ["Fetch BoardBook meetings", *self.summary])
        # One sent without summary steps (a summaries batch was waiting) isn't given them later either.
        d.defer(sqs, dict(current, steps=["Fetch BoardBook meetings"]), ["Fetch BoardBook meetings"], 2000.0, env=env,
                summary_steps=self.summary)
        self.assertEqual(sqs.sent[1]["steps"], ["Fetch BoardBook meetings"])

    def test_a_report_that_isnt_one(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            for text in ("[1, 2]", "not json", '{"update": ["x"]}', '{"update": {"steps": ["x"]}}',
                         '{"update": {"steps": {"name": "x"}}}', '{"update": {"steps": "x"}}',
                         '{"update": {"steps": [{"error_kind": "vendor_busy"}]}}',
                         '{"update": {"steps": [{"name": 3, "error_kind": "vendor_busy"}]}}'):
                path = Path(folder) / "report.json"
                path.write_text(text)
                self.assertEqual(d.busy_steps(d.read_report(path)), [])
            self.assertEqual(d.read_report(Path(folder) / "none.json"), {})


class MarkTable:
    def __init__(self, mark=None):
        self.mark = mark

    def get_item(self, Key, ConsistentRead=True):
        return {"Item": self.mark} if self.mark else {}


class PutOffMoved(unittest.TestCase):
    item = {"kind": "daily", "town": "pawtucket-ri", "commit": "abc", "run": "77", "busy_attempt": 2,
            "steps": ["Fetch Open Meetings portal meetings"]}

    def test_a_put_off_item_moves_to_a_newer_commit_without_a_mark(self):
        # The run it follows took the town's mark away when it finished.
        new, why = d.moved(MarkTable(), self.item, "def", 1000.0)
        self.assertEqual((new["commit"], new["moved"], new["steps"]), ("def", True, self.item["steps"]))
        # A later send has marked the town: it runs the town whole, these steps included.
        later = {"run": "78", "until": 5000}
        self.assertIsNone(d.moved(MarkTable(later), self.item, "def", 1000.0)[0])
        # A daily item without busy_attempt still needs its own mark, as before.
        plain = {k: v for k, v in self.item.items() if k not in ("busy_attempt", "steps")}
        self.assertIsNone(d.moved(MarkTable(), plain, "def", 1000.0)[0])
        self.assertIsNotNone(d.moved(MarkTable({"run": "77", "until": 5000}), plain, "def", 1000.0)[0])


class FirstFetchesBusy(unittest.TestCase):
    item = {"kind": "first", "town": "providence-ri", "run": "R", "first_run": 3, "first_left": 10,
            "first_by": "backlog", "first_sized": True, "first_waiting": 500, "first_stalls": 1, "first_counted": True}

    def test_a_run_that_met_a_busy_vendor_counts_as_none(self):
        nxt, state, why = d.next_item(self.item, 500, "", True, "", 0, 1000.0, busy=True, wait=lambda a, b: a)
        self.assertEqual(state, "going")
        # Not a run of the town's (first_left as it was), nor a stall; its own run id; BUSY_WAIT later.
        self.assertEqual((nxt["first_run"], nxt["first_left"], nxt["first_stalls"], nxt["first_waiting"]), (4, 10, 1, 500))
        self.assertEqual((nxt["run"], nxt["first_busy"], nxt["not_before"]), ("R~4", 1, 1000 + d.BUSY_WAIT[0]))
        # The same count again, without busy: a stall, as before (the second in a row stops them).
        self.assertEqual(d.first_next(nxt, 500, "", True)[1], "stopped")
        # A run that read after: the busy count starts again.
        after = d.first_next(nxt, 400, "", True)[0]
        self.assertEqual((after["first_busy"], after["first_left"]), (0, 9))

    def test_a_busy_run_that_counts_nothing_waiting_isnt_done(self):
        # A reader that never read (its vendor busy) counts nothing: not the town's backlog read.
        nxt, state, _ = d.first_next(self.item, 0, "", True, busy=True)
        self.assertEqual((state, nxt["first_busy"]), ("going", 1))

    def test_busy_runs_arent_counted_toward_the_most_runs(self):
        # Run 4 of a town that met a busy vendor in 3 of them: an unsized run counts 1 of FIRST_UNSIZED_RUNS.
        item = dict(self.item, first_run=d.FIRST_UNSIZED_RUNS + 2, first_busy_runs=3, first_sized=False,
                    first_counted=False, first_busy=0)
        nxt, state, why = d.first_next(item, 450, "", True)
        self.assertEqual(state, "going", why)
        tired = dict(item, first_busy_runs=0)
        self.assertEqual(d.first_next(tired, 450, "", True)[1], "stopped")
        busy, _, _ = d.first_next(item, 450, "", True, busy=True)
        self.assertEqual(busy["first_busy_runs"], 4)
        # Never reset: still there after a run that reads.
        self.assertEqual(d.first_next(busy, 400, "", True)[0]["first_busy_runs"], 4)

    def test_a_busy_run_spends_its_share_as_any_run(self):
        # A first run is the whole update: its summaries may have spent its share while one step waited. Nothing is
        # given back, so the first fetches never spend more than the dispatch's share.
        rest, given = "0.08", "0.02"  # a share as it is written: what's left, and this run's part
        item = dict(self.item, first_allowance_share_left=rest, allowance_share=given, first_left=4)
        nxt, _, _ = d.first_next(item, 500, "", True, busy=True)
        self.assertEqual((nxt["allowance_share"], nxt["first_allowance_share_left"]),
                         (d.share_of(rest, 4), d.share_less(rest, d.share_of(rest, 4))))
        spent = float(given)
        for _ in range(d.BUSY_ATTEMPTS):
            spent += float(nxt["allowance_share"])
            nxt = d.first_next(nxt, 500, "", True, busy=True)[0] or nxt
        self.assertLessEqual(spent, float(rest) + float(given) + 1e-9)

    def test_busy_runs_past_busy_attempts_stop_never_done(self):
        tired = dict(self.item, first_busy=d.BUSY_ATTEMPTS)
        for waiting in (0, 450, None):
            nxt, state, why = d.next_item(tired, waiting, "", True, "", 0, 1000.0, busy=True)
            self.assertEqual((nxt, state), (None, "stopped"))
            self.assertIn("busy", why)


class Requeue(unittest.TestCase):
    """A collect given up before its run (its image not its commit's engine, its data locked) is sent again."""
    collect = {"kind": "collect", "town": "pawtucket-ri", "commit": "abc", "run": "77", "batch": True,
               "attempt": 3, "batch_id": "msgbatch_1", "not_before": 500, "memory": 4096}
    env = {"DAILY_QUEUE_URL": "q"}

    def test_a_given_up_collect_is_sent_again_as_the_next_attempt_at_its_batch(self):
        sqs = Sent()
        self.assertIsNone(d.requeue(sqs, self.collect, 1000.0, env=self.env, wait=lambda lo, hi: 0))
        [nxt] = sqs.sent
        self.assertEqual((nxt["kind"], nxt["attempt"], nxt["batch_id"], nxt["commit"], nxt["memory"]),
                         ("collect", 4, "msgbatch_1", "abc", 4096))
        self.assertEqual(nxt["not_before"], 1000 + d.BATCH_WAIT)
        self.assertNotEqual(nxt["_dedup"], d.dedup(self.collect))

    def test_collects_given_up_together_come_back_spread(self):
        # A failure every pending collect meets (an image not built yet) gives them up in the same minute: each is due
        # at random within REQUEUE_SPREAD after BATCH_WAIT, not all at once.
        asked = []
        sqs = Sent()
        d.requeue(sqs, self.collect, 1000.0, env=self.env, wait=lambda lo, hi: asked.append((lo, hi)) or hi)
        self.assertEqual(asked, [(0, d.REQUEUE_SPREAD)])
        self.assertEqual(sqs.sent[0]["not_before"], 1000 + d.BATCH_WAIT + d.REQUEUE_SPREAD)
        sqs = Sent()
        for _ in range(50):
            d.requeue(sqs, self.collect, 1000.0, env=self.env)
        due = {nxt["not_before"] for nxt in sqs.sent}
        self.assertGreater(len(due), 10)
        self.assertTrue(all(1000 + d.BATCH_WAIT <= t <= 1000 + d.BATCH_WAIT + d.REQUEUE_SPREAD for t in due))

    def test_a_follow_after_a_run_is_due_at_batch_wait(self):
        sqs = Sent()
        d.follow(sqs, self.collect | {"kind": "daily"}, "msgbatch_2", 1000.0, env=self.env)
        self.assertEqual(sqs.sent[0]["not_before"], 1000 + d.BATCH_WAIT)

    def test_main_s_commit_when_given(self):
        # The image is the engine main pins, not the item's commit's: sent again at the same commit, it would be
        # given up the same way on each attempt.
        sqs = Sent()
        self.assertIsNone(d.requeue(sqs, self.collect, 1000.0, "def", env=self.env))
        self.assertEqual(sqs.sent[0]["commit"], "def")
        self.assertNotIn("moved", sqs.sent[0])

    def test_none_past_the_last_attempt(self):
        sqs = Sent()
        last = self.collect | {"attempt": d.COLLECT_ATTEMPTS}
        why = d.requeue(sqs, last, 1000.0, env=self.env)
        self.assertIn(f"after {d.COLLECT_ATTEMPTS} tries", why)
        self.assertEqual(sqs.sent, [])

    def test_other_kinds_are_not_sent_again(self):
        for kind in ("daily", "publish", "first"):
            sqs = Sent()
            item = {k: v for k, v in self.collect.items() if k not in ("attempt", "batch_id", "not_before")}
            self.assertEqual(d.requeue(sqs, item | {"kind": kind}, 1000.0, env=self.env), "not a collect")
            self.assertEqual(sqs.sent, [])
        sqs = Sent()
        self.assertEqual(d.requeue(sqs, PutOff.item | {"busy_attempt": 1}, 1000.0, env=self.env), "not a collect")
        self.assertEqual(sqs.sent, [])

    def test_a_collect_naming_no_batch_isnt_sent(self):
        sqs = Sent()
        item = {k: v for k, v in self.collect.items() if k != "batch_id"}
        self.assertEqual(d.requeue(sqs, item, 1000.0, env=self.env), "the collect names no batch")
        self.assertEqual(sqs.sent, [])

    def test_moved_still_refuses_a_collect(self):
        new, why = d.moved(MarkTable(), self.collect, "def", 1000.0)
        self.assertIsNone(new)
        self.assertIn("requeue", why)


class GiveUp(unittest.TestCase):
    """daily-town.sh's give_up, run on its own under the script's shell options, with daily_aws.py's commands
    written down instead of run."""

    def give_up(self, kind: str, *args: str, later: str = "") -> list[str]:
        import re
        import subprocess
        script = (Path(__file__).parent / "daily-town.sh").read_text()
        function = re.search(r"^give_up\(\) \{\n.*?^\}\n", script, re.S | re.M).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls"
            program = (f'set -euo pipefail\naws_py() {{ echo "$*" >> {log}; }}\nKIND={kind}\nPREFIX=p\n'
                       f'first_decided=""\nlater="{later}"\n{function}give_up "why" {" ".join(args)}\n')
            subprocess.run(["bash", "-c", program], check=False)
            return log.read_text().splitlines() if log.exists() else []

    def test_the_script_marks_only_the_image_and_pull_give_ups_for_a_try_again(self):
        script = (Path(__file__).parent / "daily-town.sh").read_text()
        marked = [line.strip() for line in script.splitlines() if line.rstrip().endswith(" 1 again")]
        self.assertEqual(len(marked), 2)
        self.assertIn("The image is engine", marked[0])
        self.assertIn("couldn't be pulled", marked[1])
        # main's commit is kept only once it's checked to pin the image's engine, before moved refuses a collect.
        self.assertRegex(script, r'= "\$PUBLICK_ENGINE_VERSION" \] &&\n\s+\{ ! not_older "\$head" \|\| later=\$head; \} &&'
                                 r'\n\s+moved=\$\(aws_py moved')

    def test_the_run_is_named_to_the_engine_for_the_daily_writer_alone(self):
        import re
        import subprocess
        script = (Path(__file__).parent / "daily-town.sh").read_text()
        line = re.search(r"^\[ \"\$writer\" = daily \] && export TOWN_DATA_RUN=.*$", script, re.M).group(0)
        # Before the run starts, so its steps have it.
        self.assertLess(script.index(line), script.index("setsid python -m pipeline.network run"))

        def given(writer: str) -> str:
            program = (f'set -euo pipefail\nwriter={writer}\nAWS_BATCH_JOB_ID=job-1\n{line}\n'
                       f'bash -c \'echo "${{TOWN_DATA_RUN:-}}"\'\n')
            return subprocess.run(["bash", "-c", program], env={"PATH": d.os.environ["PATH"]}, capture_output=True,
                                  text=True, check=True).stdout.strip()

        self.assertEqual(given("daily"), "job-1")
        self.assertEqual(given("publish"), "")

    def test_main_s_commit_is_kept_only_when_no_older_than_the_item_s(self):
        import re
        import subprocess
        script = (Path(__file__).parent / "daily-town.sh").read_text()
        function = re.search(r"^not_older\(\) \{\n.*?^\}\n", script, re.S | re.M).group(0)
        with tempfile.TemporaryDirectory() as root:
            def git(*args, when="2026-12-01T00:00:00Z"):
                env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "t",
                       "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                       "PATH": d.os.environ["PATH"], "HOME": root}
                return subprocess.run(["git", "-C", root, *args], env=env, capture_output=True, text=True,
                                      check=True).stdout.strip()
            git("init", "-q")
            commits = {}
            for name, when in (("older", "2026-12-01T00:00:00Z"), ("item", "2026-12-10T00:00:00Z"),
                               ("newer", "2026-12-14T00:00:00Z")):
                git("commit", "-q", "--allow-empty", "-m", name, when=when)
                commits[name] = git("rev-parse", "HEAD")

            def kept(head: str) -> str:
                program = (f'set -euo pipefail\nroot={root}\nNETWORK_COMMIT={commits["item"]}\nlater=""\n'
                           f'{function}{{ ! not_older "{head}" || later={head}; }}\necho "$later"\n')
                return subprocess.run(["bash", "-c", program], capture_output=True, text=True,
                                      check=True).stdout.strip()

            self.assertEqual(kept(commits["newer"]), commits["newer"])
            self.assertEqual(kept(commits["item"]), commits["item"])
            # main checked to pin the image's engine, but behind the item's commit: the item's own is used.
            self.assertEqual(kept(commits["older"]), "")
            # A commit the checkout doesn't have can't be dated: the item's own.
            self.assertEqual(kept("0" * 40), "")

    def test_a_collect_given_up_before_its_run_is_sent_again_then_finished(self):
        self.assertEqual(self.give_up("collect", "1", "again"), ["requeue", "finish"])
        self.assertEqual(self.give_up("collect", "1", "again", later="def"), ["requeue --commit def", "finish"])

    def test_other_give_ups_of_a_collect_only_finish(self):
        # Its data locked by another run, a run out of time or not pushed, and the exit-0 ones: finished, as before.
        self.assertEqual(self.give_up("collect", "1"), ["finish"])
        self.assertEqual(self.give_up("collect", "124"), ["finish"])
        self.assertEqual(self.give_up("collect", "0"), ["finish"])

    def test_other_kinds_are_finished_as_before(self):
        self.assertEqual(self.give_up("daily", "1", "again"), ["finish"])
        self.assertEqual(self.give_up("publish", "1", "again"), ["finish"])
        self.assertEqual(self.give_up("first", "1", "again"), ["ended why --prefix p", "finish"])


class RequeueCommand(unittest.TestCase):
    """`daily_aws.py requeue`: the item from ITEM, its exit status and what it says."""

    def run_main(self, item: dict, *args: str) -> tuple[int, str, list[dict]]:
        import contextlib
        import io
        import types
        from unittest import mock
        sqs = Sent()
        boto3 = types.SimpleNamespace(client=lambda *a, **k: sqs)
        config = types.SimpleNamespace(Config=lambda **k: None)
        out = io.StringIO()
        env = {"ITEM": json.dumps(item), "DAILY_QUEUE_URL": "q"}
        with mock.patch.dict(sys.modules, {"boto3": boto3, "botocore": types.SimpleNamespace(config=config),
                                           "botocore.config": config}), \
                mock.patch.dict(d.os.environ, env), mock.patch.object(sys, "argv", ["daily_aws.py", "requeue", *args]), \
                contextlib.redirect_stdout(out):
            status = d.main()
        return status, out.getvalue(), sqs.sent

    def test_sent_at_the_commit_given(self):
        status, out, sent = self.run_main(Requeue.collect, "--commit", "def")
        self.assertEqual((status, sent[0]["commit"], sent[0]["attempt"]), (0, "def", 4))
        self.assertEqual(out.strip(), f"pawtucket-ri: requeue: kind collect, batch msgbatch_1, attempt "
                                      f"4/{d.COLLECT_ATTEMPTS}, commit def: sent")

    def test_not_a_collect_does_nothing(self):
        self.assertEqual(self.run_main(PutOff.item)[::2], (0, []))

    def test_the_last_attempt_warns_and_fails(self):
        status, out, sent = self.run_main(Requeue.collect | {"attempt": d.COLLECT_ATTEMPTS})
        self.assertEqual((status, sent), (1, []))
        self.assertEqual(out.strip(), f"::warning::pawtucket-ri: requeue: kind collect, batch msgbatch_1, attempt "
                                      f"{d.COLLECT_ATTEMPTS + 1}/{d.COLLECT_ATTEMPTS}, commit abc: not sent: the "
                                      f"summaries batch wasn't collected after {d.COLLECT_ATTEMPTS} tries")


class Counts:
    """SQS's get_queue_attributes, with the counts given, or raising `error`."""

    def __init__(self, counts: dict | None = None, error: Exception | None = None):
        self.counts, self.error, self.asked = counts or {}, error, []

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        self.asked.append((QueueUrl, list(AttributeNames)))
        if self.error:
            raise self.error
        return {"Attributes": {k: str(v) for k, v in self.counts.items() if k in AttributeNames}}


class FirstOpen(unittest.TestCase):
    """How many towns' first fetches are under way on AWS, for the budget job: one read of first.fifo's counts."""

    def run_main(self, sqs, env: dict) -> tuple[int, str, str]:
        import contextlib
        import io
        import types
        from unittest import mock
        boto3 = types.SimpleNamespace(client=lambda *a, **k: sqs)
        config = types.SimpleNamespace(Config=lambda **k: None)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"boto3": boto3, "botocore": types.SimpleNamespace(config=config),
                                           "botocore.config": config}), \
                mock.patch.dict(d.os.environ, env, clear=True), \
                mock.patch.object(sys, "argv", ["daily_aws.py", "first-open"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = d.main()
        return status, out.getvalue(), err.getvalue()

    def test_waiting_running_and_not_yet_due_items_all_count(self):
        sqs = Counts({"ApproximateNumberOfMessages": 2, "ApproximateNumberOfMessagesNotVisible": 3,
                      "ApproximateNumberOfMessagesDelayed": 1})
        self.assertEqual(d.first_open(sqs, "first"), 6)
        self.assertEqual(len(sqs.asked), 1)
        self.assertEqual(sqs.asked[0][0], "first")

    def test_a_count_the_queue_leaves_out_is_none(self):
        self.assertEqual(d.first_open(Counts({"ApproximateNumberOfMessagesNotVisible": 1}), "first"), 1)
        self.assertEqual(d.first_open(Counts(), "first"), 0)

    def test_one_read_however_many_towns(self):
        # A thousand towns' first fetches under way are still one request.
        sqs = Counts({"ApproximateNumberOfMessagesNotVisible": 1000})
        self.assertEqual(d.first_open(sqs, "first"), 1000)
        self.assertEqual(len(sqs.asked), 1)

    def test_the_command_prints_the_count(self):
        sqs = Counts({"ApproximateNumberOfMessages": 1, "ApproximateNumberOfMessagesNotVisible": 1})
        self.assertEqual(self.run_main(sqs, {"FIRST_QUEUE_URL": "first"})[:2], (0, "2\n"))

    def test_without_the_queue_none_are_under_way_and_nothing_is_asked(self):
        sqs = Counts({"ApproximateNumberOfMessages": 5})
        self.assertEqual(self.run_main(sqs, {})[:2], (0, "0\n"))
        self.assertEqual(sqs.asked, [])

    def test_a_queue_that_cant_be_read_prints_nothing_and_fails_by_its_code_alone(self):
        status, out, err = self.run_main(Counts(error=Denied()), {"FIRST_QUEUE_URL": "first"})
        self.assertEqual((status, out), (1, ""))
        self.assertIn("::warning::", err)
        self.assertIn("AccessDeniedException", err)
        self.assertNotIn("111122223333", err)


class TownLock(unittest.TestCase):
    """town-lock.sh's renewals, run in bash under the workers' shell options, with town_data's calls written down."""

    def run_lock(self, body: str, town_data: str = 'echo "$*" >> "$log"') -> list[str]:
        import subprocess
        lib = Path(__file__).parent / "town-lock.sh"
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls"
            program = (f'set -euo pipefail\nlog={log}\ntown_data() {{ {town_data}; }}\nLOCK_RENEW_SECONDS=0.2\n'
                       f'. {lib}\n{body}\n')
            subprocess.run(["bash", "-c", program], check=True, capture_output=True, timeout=20)
            return log.read_text().splitlines() if log.exists() else []

    def test_the_lock_is_taken_for_the_lease_and_renewed_until_stopped(self):
        calls = self.run_lock('take_lock; keep_lock; sleep 0.9; stop_keeping_lock; echo unlock >> "$log"; sleep 0.5')
        self.assertEqual(calls[0], "lock --hours 0.5")
        self.assertGreaterEqual(calls.count("lock --hours 0.5"), 3)
        # None after the renewals are stopped and the lock let go.
        self.assertEqual(calls[-1], "unlock")

    def test_a_renewal_under_way_ends_before_the_lock_is_let_go(self):
        calls = self.run_lock('keep_lock; sleep 0.35; stop_keeping_lock; echo unlock >> "$log"',
                              town_data='echo start >> "$log"; sleep 0.6; echo done >> "$log"')
        self.assertEqual(calls, ["start", "done", "unlock"])

    def test_a_failed_renewal_is_tried_again(self):
        calls = self.run_lock('keep_lock; sleep 0.9; stop_keeping_lock',
                              town_data='echo "$*" >> "$log"; return 1')
        self.assertGreaterEqual(len(calls), 3)

    def test_a_takeover_by_a_renewal_is_said(self):
        import subprocess
        lib = Path(__file__).parent / "town-lock.sh"
        program = (f'set -euo pipefail\ntown_data() {{ echo "::warning::Took over p\'s daily lock"; }}\n'
                   f'LOCK_RENEW_SECONDS=0.2\n. {lib}\nkeep_lock; sleep 0.35; stop_keeping_lock\n')
        out = subprocess.run(["bash", "-c", program], check=True, capture_output=True, text=True, timeout=20)
        self.assertIn("Took over", out.stderr)

    def test_a_renewal_before_a_push_that_fails_only_says_so(self):
        calls = self.run_lock('renew_lock; echo push >> "$log"', town_data='echo "$*" >> "$log"; return 1')
        self.assertEqual(calls, ["lock --hours 0.5", "push"])

    def test_the_lease_outlasts_a_push_after_the_last_renewal(self):
        # The engine's town_data.MARGIN: a push needs the lock to last 15 more minutes, after a renewal that failed too.
        import re
        lib = (Path(__file__).parent / "town-lock.sh").read_text()
        lease = float(re.search(r'LOCK_LEASE_HOURS="\$\{LOCK_LEASE_HOURS:-([\d.]+)\}"', lib).group(1))
        every = float(re.search(r'LOCK_RENEW_SECONDS="\$\{LOCK_RENEW_SECONDS:-(\d+)\}"', lib).group(1))
        self.assertGreaterEqual(lease * 3600 - 2 * every, 15 * 60)

    def test_both_workers_renew_the_lock_and_stop_before_letting_it_go(self):
        import re
        for name in ("daily-town.sh", "recordings-town.sh"):
            script = (Path(__file__).parent / name).read_text()
            self.assertIn('. "$root/workers/town-lock.sh"', script, name)
            self.assertIn("if ! out=$(take_lock 2>&1); then", script, name)
            self.assertNotIn("town_data lock --hours", script, name)
            self.assertRegex(script, r'echo "\$out"\nkeep_lock\n', name)
            self.assertRegex(script, r"\nstop_keeping_lock\ntown_data unlock \|\|", name)
            self.assertIn('${renewer:+"$renewer"}', script, name)
            # The run's pushes renew the lock first: the stopped one, the out-of-time one, and the one after the run
            # (daily's stopped and out-of-time are two functions, recordings' one).
            renewed = re.findall(r"^\s*renew_lock\n.*town_data push", script, re.M)
            self.assertEqual(len(renewed), {"daily-town.sh": 3, "recordings-town.sh": 2}[name], name)



class DeadSqs:
    """A dead-letter queue's stand-in, FIFO enough: a receive gives the visible items (one a message group) and hides
    them; a change of visibility shows them again. Nothing deletes."""

    def __init__(self, items: dict[str, list[dict]], denied=False):
        self.items = items  # queue URL -> its dead-letter queue's items, in order
        self.hidden: set[tuple[str, int]] = set()
        self.denied, self.received, self.shown = denied, [], []

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        found = self.items.get(QueueUrl, [])
        return {"Attributes": {n: str(len(found)) if n == "ApproximateNumberOfMessages" else "0"
                               for n in AttributeNames}}

    def receive_message(self, QueueUrl, MaxNumberOfMessages, VisibilityTimeout, WaitTimeSeconds,
                        MessageSystemAttributeNames):
        if self.denied:
            raise Denied()
        self.received.append(VisibilityTimeout)
        given, groups = [], set()
        for n, item in enumerate(self.items.get(QueueUrl, [])):
            group = item.get("town") if isinstance(item, dict) else n
            if group in groups:
                continue
            groups.add(group)
            if (QueueUrl, n) in self.hidden or len(given) == MaxNumberOfMessages:
                continue
            self.hidden.add((QueueUrl, n))
            given.append({"ReceiptHandle": f"{QueueUrl}#{n}", "Body": json.dumps(item),
                          "Attributes": {"SentTimestamp": "1765800000000"}})
        return {"Messages": given}

    def change_message_visibility_batch(self, QueueUrl, Entries):
        for e in Entries:
            url, n = e["ReceiptHandle"].rsplit("#", 1)
            assert url == QueueUrl and e["VisibilityTimeout"] == 0
            self.hidden.discard((url, int(n)))
            self.shown.append(e["ReceiptHandle"])
        return {}


class DeadItems(unittest.TestCase):
    """The dead-letter queues' items, by town, in the dispatch's report: read, never taken."""

    def report(self, sqs, queue="https://sqs/daily.fifo", env=None) -> str:
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            d.queue_state(sqs, queue, env or {})
        return out.getvalue()

    def test_listed_by_town_and_left_where_they_are(self):
        dead = [{"town": "salem-ma", "kind": "collect", "run": "1-1"},
                {"town": "lynn-ma", "kind": "daily", "run": "2-1"}]
        sqs = DeadSqs({"https://sqs/daily-dead.fifo": dead})
        out = self.report(sqs)
        self.assertIn("::error::2 items are in the daily dead-letter queue: each was received ten times without being "
                      "finished. By town: lynn-ma (daily), salem-ma (collect).", out)
        self.assertIn("daily dead-letter queue: salem-ma: collect, sent 2025-12-15 12:00 UTC, run 1-1", out)
        # Each hidden while read, then shown again at once; none deleted (the stand-in can't).
        self.assertEqual(set(sqs.received), {d.DEAD_PEEK})
        self.assertEqual(sqs.hidden, set())
        self.assertEqual(len(sqs.shown), 2)

    def test_more_than_a_receive_gives(self):
        dead = [{"town": f"town{n:03}-ma", "kind": "daily", "run": "1"} for n in range(25)]
        sqs = DeadSqs({"https://sqs/daily-dead.fifo": dead})
        out = self.report(sqs)
        self.assertIn("By town: town000-ma (daily), ", out)
        self.assertIn("town024-ma (daily).", out)
        self.assertEqual(sqs.hidden, set())

    def test_at_most_dead_listed(self):
        dead = [{"town": f"town{n:03}-ma", "kind": "daily", "run": "1"} for n in range(d.DEAD_LISTED + 7)]
        sqs = DeadSqs({"https://sqs/daily-dead.fifo": dead})
        out = self.report(sqs)
        self.assertIn(", and 7 more.", out)
        self.assertEqual(sqs.hidden, set())

    def test_a_town_with_two_items_is_listed_once(self):
        dead = [{"town": "salem-ma", "kind": "daily", "run": "1"}, {"town": "salem-ma", "kind": "collect", "run": "1"}]
        out = self.report(DeadSqs({"https://sqs/daily-dead.fifo": dead}))
        self.assertIn("::error::2 items are in the daily dead-letter queue: each was received ten times without being "
                      "finished. By town: salem-ma (daily), and 1 more.", out)

    def test_a_later_receive_that_fails_lists_what_was_read(self):
        dead = [{"town": f"town{n:03}-ma", "kind": "daily", "run": "1"} for n in range(15)]
        sqs = DeadSqs({"https://sqs/daily-dead.fifo": dead})
        receive = sqs.receive_message

        def flaky(**k):
            if sqs.received:
                raise Denied()
            return receive(**k)
        sqs.receive_message = flaky
        out = self.report(sqs)
        self.assertIn("By town: town000-ma (daily), ", out)
        self.assertIn("town009-ma (daily), and 5 more.", out)
        self.assertEqual(sqs.hidden, set())

    def test_counted_alone_when_the_role_may_not_read_them(self):
        sqs = DeadSqs({"https://sqs/daily-dead.fifo": [{"town": "salem-ma", "kind": "daily"}]}, denied=True)
        out = self.report(sqs)
        self.assertIn("::error::1 items are in the daily dead-letter queue: each was received ten times without being "
                      "finished. They couldn't be listed (AccessDeniedException).", out)
        self.assertNotIn("arn:aws", out)

    def test_an_unreadable_body_is_still_counted(self):
        sqs = DeadSqs({"https://sqs/daily-dead.fifo": [{"town": "salem-ma", "kind": "daily"}]})
        sqs.items["https://sqs/daily-dead.fifo"] = ["not an item"]  # json.dumps gives a JSON string, not an object
        out = self.report(sqs)
        self.assertIn("By town: ? (?).", out)

    def test_the_other_queues_named_are_listed_too(self):
        env = {"DAILY_QUEUE_URL": "https://sqs/daily.fifo", "FIRST_QUEUE_URL": "https://sqs/first.fifo",
               "ARCHIVE_QUEUE_URL": "https://sqs/archive.fifo",
               "ARCHIVE_ONLY_QUEUE_URL": "https://sqs/archive-only.fifo"}
        sqs = DeadSqs({"https://sqs/first-dead.fifo": [{"town": "bangor-me", "kind": "first"}],
                       "https://sqs/archive-dead.fifo": [{"town": "lowell-ma", "kind": "archive"}],
                       "https://sqs/archive-only-dead.fifo": [{"town": "ri-4400", "kind": "archive-only"}]})
        out = self.report(sqs, env=env)
        self.assertIn("The daily queue: 0 items waiting", out)
        self.assertNotIn("in the daily dead-letter queue", out)
        self.assertIn("in the first fetches dead-letter queue: each was received ten times without being finished. "
                      "By town: bangor-me (first).", out)
        self.assertIn("in the archive dead-letter queue: each was received ten times without being finished. By town: "
                      "lowell-ma (archive).", out)
        self.assertIn("By town: ri-4400 (archive-only).", out)
        # The first fetches' dispatch: its own queue first, named so.
        out = self.report(DeadSqs({}), "https://sqs/first.fifo", env)
        self.assertIn("The first fetches queue: 0 items waiting", out)

    def test_the_archive_dispatch_lists_its_own(self):
        import contextlib
        import io

        import archive_aws
        sqs = DeadSqs({"https://sqs/archive-dead.fifo": [{"town": "lowell-ma", "kind": "archive"}]})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            archive_aws.queue_state(sqs, "https://sqs/archive.fifo")
        self.assertIn("::error::1 items are in the archive dead-letter queue: each was received ten times without "
                      "being finished. By town: lowell-ma (archive). Their jobs' log: /aws/batch/archive.",
                      out.getvalue())


class StopHandler(unittest.TestCase):
    """The workers' SIGTERM handler, run in bash with what it calls written down: it runs once, however many SIGTERMs
    come while it does (a stop sends more than one), and a daily run's push skips the weekly snapshot."""

    def stopped(self, script: str, trap: str, no_snapshot: str = "1", first: str = "TERM") -> list[str]:
        import re
        import subprocess
        text = (Path(__file__).parent / script).read_text()
        function = re.search(r"^stopped\(\) \{\n.*?^\}\n", text, re.S | re.M).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls"
            # Each step it runs sends the script another SIGTERM, and the deadline's USR1.
            again = 'kill -TERM $$; kill -USR1 $$; sleep 0.1'
            program = (f'set -euo pipefail\nlog={log}\nroot={tmp}\ncreds=""\ncreds_keeper=""\nkeeper=""\nrenewer=""\n'
                       f'no_snapshot="{no_snapshot}"\nrun=""\n'
                       f'python3() {{ return 1; }}\nstop_run() {{ {again}; }}\nrenew_lock() {{ {again}; }}\n'
                       f'town_data() {{ echo "town_data $*" >> {log}; {again}; }}\n'
                       f'aws_py() {{ echo "aws_py $*" >> {log}; {again}; }}\n'
                       f'wait() {{ {again}; }}\n'
                       f'{function}{trap}\nkill -{first} $$\nsleep 1\necho "not stopped" >> {log}\n')
            status = subprocess.run(["bash", "-c", program], check=False, timeout=20).returncode
            calls = log.read_text().splitlines() if log.exists() else []
            return [str(status), *calls]

    def test_daily_runs_once_and_pushes_without_the_snapshot(self):
        self.assertEqual(self.stopped("daily-town.sh", "trap stopped TERM\ntrap 'echo usr1 >> $log' USR1"),
                         ["143", "town_data push --no-snapshot", "aws_py hold"])

    def test_daily_with_an_engine_that_has_no_such_push(self):
        self.assertEqual(self.stopped("daily-town.sh", "trap stopped TERM", no_snapshot=""),
                         ["143", "town_data push", "aws_py hold"])

    def test_recordings_runs_once(self):
        self.assertEqual(self.stopped("recordings-town.sh", "trap 'stopped Stopped 143' TERM\n"
                                                             "trap 'stopped \"Out of time\" 124' USR1"),
                         ["143", "town_data push"])

    def test_recordings_stopped_after_its_deadline_runs_again_as_a_stop(self):
        # Out of time, then a SIGTERM while it pushes: the stop's push, with the saved credentials, and exit 143.
        self.assertEqual(self.stopped("recordings-town.sh", "trap 'stopped Stopped 143' TERM\n"
                                                             "trap 'stopped \"Out of time\" 124' USR1",
                                      first="USR1"),
                         ["143", "town_data push"])

    def test_out_of_time_runs_once_but_a_stop_still_runs(self):
        import re
        text = (Path(__file__).parent / "daily-town.sh").read_text()
        function = re.search(r"^out_of_time\(\) \{\n(.*?)^\}\n", text, re.S | re.M).group(1)
        lines = [line.strip() for line in function.splitlines() if not line.strip().startswith("#")]
        self.assertEqual(lines[0], "trap '' USR1")


if __name__ == "__main__":
    unittest.main()
