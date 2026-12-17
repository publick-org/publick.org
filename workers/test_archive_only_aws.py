"""archive_only_aws.py, with stand-ins for S3, SQS, DynamoDB and ECR: python -m unittest discover -s workers"""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import archive_only_aws as o  # noqa: E402
from test_archive_aws import Sqs  # noqa: E402
from test_daily_aws import Table  # noqa: E402

# 2026-12-15 at 01:00 UTC.
NIGHT = datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc).timestamp()
ENV = {"ARCHIVE_ONLY_QUEUE_URL": "https://sqs/archive-only.fifo", "ENGINE_IMAGE_REPOSITORY": "x/engine",
       "ENGINE_VERSION": "1.2.3"}


def engine_dir(code="v1"):
    """An engine whose config-writing code is `code`."""
    root = Path(tempfile.mkdtemp())
    (root / "pipeline").mkdir()
    for name in o.CONFIG_CODE:
        (root / name).write_text(code)
    return root


ENGINE = engine_dir()
COMMIT = "a" * 40


class Missing(Exception):
    pass


class S3:
    class exceptions:
        NoSuchKey = Missing

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.puts = []

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Missing(Key)
        body = self.objects[Key]
        return {"Body": type("B", (), {"read": lambda self: body})()}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body
        self.puts.append(Key)


class Ecr:
    def describe_images(self, **k):
        return {"imageDetails": [{"imageTags": ["current-daily", "engine-1.2.3"]}]}


def town(geoid, slug, population=1000):
    return {"geoid": geoid, "slug": slug, "name": slug.split("-")[0].title(), "kind": "town", "state": "VT",
            "population": population, "namesake": False, "website": f"https://{slug}.example",
            "prefix": f"archive-only/vt/{geoid}", "since": "2025-01-01",
            "sources": [{"id": "town/agendas/agendacenter", "status": "opening"}], "off": []}


def listing(*towns):
    return json.dumps({"format": "publick-archive-towns", "version": 1, "state": "vt", "towns": list(towns)}).encode()


def bucket(on=True, towns=(town("5003175", "barre-vt", 8500), town("5061225", "rutland-city-vt", 15000)), off=None):
    return o.Bucket(S3({"switches.json": json.dumps({"archive_only": on, "off": off or {}}).encode(),
                        "archive-towns/vt.json": listing(*towns)}), "coverage")


def dispatch(b, sqs=None, table=None, now=NIGHT):
    sqs, table = sqs or Sqs(), table or Table()
    status = o.dispatch("vt", COMMIT, "77", b, sqs, table, Ecr(), ENGINE, env=ENV, now=now)
    return status, sqs, table


class Dispatch(unittest.TestCase):
    def test_off_unless_the_switch_is_true_or_names_the_state(self):
        for on in (False, "true", None, ["ri", "ma"], "vt", []):
            status, sqs, _ = dispatch(bucket(on=on))
            self.assertEqual((status, sqs.sent), (0, []), on)
        for on in (True, ["vt"], ["ri", "vt"]):
            status, sqs, _ = dispatch(bucket(on=on))
            self.assertEqual(len(sqs.sent), 2, on)
        status, sqs, _ = dispatch(o.Bucket(S3({"archive-towns/vt.json": listing(town("5003175", "barre-vt"))}), "c"))
        self.assertEqual(sqs.sent, [])

    def test_sent_at_any_hour_to_be_fed_at_once(self):
        # The feeder stops archive-only jobs when the daily runs need their slots: nothing waits for a time of day.
        morning = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc).timestamp()
        status, sqs, _ = dispatch(bucket(), now=morning)
        self.assertEqual(status, 0)
        bodies = [json.loads(e["MessageBody"]) for _, e in sqs.sent]
        self.assertEqual(len(bodies), 2)
        self.assertFalse(any("not_before" in b for b in bodies))
        self.assertEqual({b["first_sent"] for b in bodies}, {int(morning)})

    def test_a_town_kept_as_having_no_config_isnt_sent_while_that_stands(self):
        b = bucket()
        barre = town("5003175", "barre-vt", 8500)
        b.client.objects["archive-config/vt/5003175.json"] = json.dumps({
            "at": "2026-12-14T01:00:00+00:00", "no_config": "no reader", "for": o.written_for(barre, o.config_code(ENGINE))}).encode()
        _, sqs, _ = dispatch(b)
        self.assertEqual([json.loads(e["MessageBody"])["town"] for _, e in sqs.sent], ["vt-5061225"])
        _, sqs, _ = dispatch(b, now=NIGHT + 8 * 86400)
        self.assertEqual(len(sqs.sent), 2)

    def test_each_town_largest_first_after_the_sites_send_in_its_own_group(self):
        status, sqs, table = dispatch(bucket())
        self.assertEqual(status, 0)
        bodies = [json.loads(e["MessageBody"]) for _, e in sqs.sent]
        self.assertEqual([b["town"] for b in bodies], ["vt-5061225", "vt-5003175"])
        self.assertEqual({b["kind"] for b in bodies}, {"archive-only"})
        self.assertEqual(bodies[0]["state"], "vt")
        self.assertEqual(bodies[0]["geoid"], "5061225")
        self.assertEqual(bodies[0]["entry"]["slug"], "rutland-city-vt")
        self.assertEqual([e["MessageGroupId"] for _, e in sqs.sent], ["vt-5061225:archive-only",
                                                                         "vt-5003175:archive-only"])
        # Sent again the same night, nothing goes twice: each is still queued.
        status, again, _ = dispatch(bucket(), table=table)
        self.assertEqual(again.sent, [])

    def test_a_list_of_another_state_or_format_is_refused(self):
        b = o.Bucket(S3({"switches.json": b'{"archive_only": true}',
                         "archive-towns/vt.json": json.dumps({"format": "x", "version": 1, "state": "vt"}).encode()}),
                     "c")
        with self.assertRaises(ValueError):
            dispatch(b)


def engine(code, config="", stderr="", hang=False):
    """A stand-in for the engine's pipeline.archive_only config: its exit status, and the config it writes."""
    calls = []

    def fake(args, cwd=None, capture_output=None, text=None, timeout=None):
        calls.append(args)
        if hang:
            raise subprocess.TimeoutExpired(args, timeout)
        if code == 0:
            Path(args[args.index("--out") + 1]).write_text(config)
        return subprocess.CompletedProcess(args, code, "", stderr)
    return fake, calls


ITEM = {"kind": "archive-only", "town": "vt-5003175", "state": "vt", "geoid": "5003175", "commit": COMMIT, "run": "77",
        "entry": town("5003175", "barre-vt")}


def prepare(b, out, now=NIGHT, run=None, engine=ENGINE, item=ITEM):
    return o.prepare(item, b, Path("/network"), out, engine, now=now, run=run)


class Prepare(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp())

    def test_a_config_written_kept_and_the_folder_made(self):
        b = bucket()
        run, calls = engine(0, '[town]\nname = "Barre"\n')
        status, slug = prepare(b, self.out, run=run)
        self.assertEqual((status, slug), (0, "barre-vt"))
        self.assertIn("--geoid", calls[0])
        folder = self.out / "towns" / "barre-vt"
        self.assertIn("Barre", (folder / "config" / "barre-vt.toml").read_text())
        self.assertEqual(json.loads((folder / "data" / "meetings" / "meetings.json").read_text()), {})
        self.assertEqual(json.loads((self.out / "entry.json").read_text())["geoid"], "5003175")
        self.assertFalse((self.out / "verify.json").exists())
        kept = json.loads(b.client.objects["archive-config/vt/5003175.json"])
        self.assertIn("Barre", kept["config"])
        # The next night's run uses what was kept, without reading the website again.
        run, calls = engine(0, "")
        self.assertEqual(prepare(b, Path(tempfile.mkdtemp()), NIGHT + 86400, run), (0, "barre-vt"))
        self.assertEqual(calls, [])
        # A month on, it's read again.
        prepare(b, Path(tempfile.mkdtemp()), NIGHT + 40 * 86400, run)
        self.assertEqual(len(calls), 1)
        # And at once for another engine, or an entry that changed.
        prepare(b, Path(tempfile.mkdtemp()), NIGHT + 86400, run, engine=engine_dir("v2"))
        self.assertEqual(len(calls), 2)
        changed = {**ITEM, "entry": {**ITEM["entry"], "off": ["town/agendas/agendacenter"]}}
        prepare(b, Path(tempfile.mkdtemp()), NIGHT + 86400, run, engine=engine_dir("v2"), item=changed)
        self.assertEqual(len(calls), 3)

    def test_no_config_is_kept_a_week_and_the_item_is_over(self):
        b = bucket()
        run, calls = engine(3, stderr="no config: the helper found no meeting reader on its website")
        self.assertEqual(prepare(b, self.out, run=run), (3, None))
        self.assertEqual(prepare(b, self.out, NIGHT + 86400, run), (3, None))
        self.assertEqual(len(calls), 1)
        prepare(b, self.out, NIGHT + 8 * 86400, run)
        self.assertEqual(len(calls), 2)

    def test_switched_off_since_it_was_sent_isnt_run_and_an_engine_error_is_one(self):
        run, calls = engine(0, "[town]\n")
        self.assertEqual(prepare(bucket(on=False), self.out, run=run), (4, None))
        self.assertEqual(prepare(bucket(off={"5003175": "another town's"}), self.out, run=run), (4, None))
        self.assertEqual(calls, [])
        # A source switched off since: the run leaves it out.
        prepare(bucket(off={"5003175:town/minutes/www.barre.gov": "drafts"}), self.out, run=run)
        self.assertEqual(json.loads((self.out / "entry.json").read_text())["off"], ["town/minutes/www.barre.gov"])
        run, _ = engine(1, stderr="Traceback")
        with self.assertRaises(RuntimeError):
            prepare(bucket(), self.out, run=run)

    def test_a_website_that_hangs_is_no_config(self):
        b = bucket()
        run, _ = engine(0, hang=True)
        self.assertEqual(prepare(b, self.out, run=run), (3, None))
        self.assertIn("wasn't read within", json.loads(b.client.objects["archive-config/vt/5003175.json"])["no_config"])

    def test_the_last_check_is_given_if_its_the_towns_and_the_new_one_saved(self):
        def check(geoid="5003175", **more):
            return json.dumps({"format": o.VERIFY_FORMAT, "version": 1, "geoid": geoid, "state": "vt", "sources": {},
                               **more}).encode()
        b = bucket()
        b.client.objects["verify/vt/5003175.json"] = check()
        run, _ = engine(0, "[town]\n")
        prepare(b, self.out, run=run)
        self.assertEqual((self.out / "verify.json").read_bytes(), check())
        self.assertFalse(o.finish(ITEM, b, self.out))
        (self.out / "verify.json").write_bytes(check(at="new"))
        self.assertTrue(o.finish(ITEM, b, self.out))
        self.assertEqual(b.client.objects["verify/vt/5003175.json"], check(at="new"))
        # Another town's, or another version's, isn't given to the run (it checks afresh), nor saved.
        for bad in (check("5061225"), check(version=2), b"{bad"):
            b.client.objects["verify/vt/5003175.json"] = bad
            out = Path(tempfile.mkdtemp())
            prepare(b, out, run=run)
            self.assertFalse((out / "verify.json").exists())
        (self.out / "verify.json").write_bytes(check("5061225"))
        self.assertFalse(o.finish(ITEM, b, self.out))

    def test_only_an_archive_only_item_is_read(self):
        self.assertEqual(o.item_of(json.dumps(ITEM))["geoid"], "5003175")
        for bad in ({**ITEM, "town": "barre-vt"}, {**ITEM, "geoid": "12"}, {**ITEM, "kind": "daily"},
                    {**ITEM, "entry": town("5061225", "rutland-city-vt")}):
            with self.assertRaises(ValueError):
                o.item_of(json.dumps(bad))



class Runs(unittest.TestCase):
    def test_a_town_caught_up_lately_rests_and_one_with_more_to_do_is_sent(self):
        b = bucket()
        run, _ = engine(0, "[town]\n")
        out = Path(tempfile.mkdtemp())
        prepare(b, out, run=run)
        (out / "summary.json").write_text(json.dumps({"more_now": False, "listing_complete": True, "errors": []}))
        o.finish(ITEM, b, out, now=NIGHT)
        kept = json.loads(b.client.objects["archive-config/vt/5003175.json"])
        self.assertTrue(kept["caught_up"] and kept["config"])
        _, sqs, _ = dispatch(b, now=NIGHT + 86400)
        self.assertEqual([json.loads(e["MessageBody"])["town"] for _, e in sqs.sent], ["vt-5061225"])
        _, sqs, _ = dispatch(b, now=NIGHT + 11 * 86400)
        self.assertEqual(len(sqs.sent), 2)
        # A run with more to do is sent the next night.
        (out / "summary.json").write_text(json.dumps({"more_now": True, "errors": []}))
        o.finish(ITEM, b, out, now=NIGHT)
        _, sqs, _ = dispatch(b, now=NIGHT + 86400)
        self.assertEqual(len(sqs.sent), 2)
        # A config written again keeps the town's last run.
        prepare(b, Path(tempfile.mkdtemp()), NIGHT + 86400, run, engine=engine_dir("v3"))
        self.assertIn("ran_at", json.loads(b.client.objects["archive-config/vt/5003175.json"]))

    def test_a_state_switched_off_since_the_send_isnt_run(self):
        run, _ = engine(0, "[town]\n")
        self.assertEqual(prepare(bucket(on=["ri"]), Path(tempfile.mkdtemp()), run=run), (4, None))
        self.assertEqual(prepare(bucket(on=["vt"]), Path(tempfile.mkdtemp()), run=run)[0], 0)

    def test_a_kept_config_stands_across_engine_releases_that_dont_change_its_code(self):
        b = bucket()
        run, calls = engine(0, "[town]\n")
        prepare(b, Path(tempfile.mkdtemp()), run=run, engine=engine_dir("same"))
        prepare(b, Path(tempfile.mkdtemp()), NIGHT + 86400, run, engine=engine_dir("same"))
        self.assertEqual(len(calls), 1)

    def test_a_run_with_its_listing_unfinished_isnt_caught_up(self):
        b = bucket()
        run, _ = engine(0, "[town]\n")
        out = Path(tempfile.mkdtemp())
        prepare(b, out, run=run)
        (out / "summary.json").write_text(json.dumps({"more_now": False, "listing_complete": False, "errors": []}))
        o.finish(ITEM, b, out, now=NIGHT)
        self.assertFalse(json.loads(b.client.objects["archive-config/vt/5003175.json"])["caught_up"])

    def test_a_town_whose_entry_changed_since_it_caught_up_is_sent(self):
        b = bucket()
        run, _ = engine(0, "[town]\n")
        out = Path(tempfile.mkdtemp())
        prepare(b, out, run=run)
        (out / "summary.json").write_text(json.dumps({"more_now": False, "listing_complete": True, "errors": []}))
        o.finish(ITEM, b, out, now=NIGHT)
        b.client.objects["switches.json"] = json.dumps(
            {"archive_only": True, "off": {"5003175:town/minutes/x": "drafts"}}).encode()
        _, sqs, _ = dispatch(b, now=NIGHT + 86400)
        self.assertEqual(len(sqs.sent), 2)

    def test_the_config_code_follows_the_modules_it_imports(self):
        root = engine_dir("from pipeline import agendacenter, civicplus\n")
        (root / "pipeline" / "agendacenter.py").write_text("one")
        first = o.config_code(root)
        (root / "pipeline" / "agendacenter.py").write_text("two")
        self.assertNotEqual(o.config_code(root), first)
        (root / "pipeline" / "unrelated.py").write_text("x")
        second = o.config_code(root)
        (root / "pipeline" / "unrelated.py").write_text("y")
        self.assertEqual(o.config_code(root), second)


class Again(unittest.TestCase):
    """A town still backfilling after a whole run: its next item sent by the run (again())."""

    URL = "https://sqs/archive-only.fifo"

    def run_again(self, summary, item=None, b=None, now=NIGHT + 3600, sqs=None, table=None):
        out = Path(tempfile.mkdtemp())
        if summary is not None:
            (out / "summary.json").write_text(json.dumps(summary))
        sqs, table = sqs or Sqs(), table or Table()
        item = item or dict(ITEM, first_sent=int(NIGHT))
        sent = o.again(item, b or bucket(), out, sqs, table, self.URL, now=now)
        return sent, sqs, table

    BACKFILLING = {"more_now": True, "archived": 40, "errors": []}

    def test_sent_again_with_its_attempt_counted(self):
        sent, sqs, table = self.run_again(self.BACKFILLING)
        self.assertTrue(sent)
        [(url, entry)] = sqs.sent
        body = json.loads(entry["MessageBody"])
        self.assertEqual((url, body["attempt"], body["first_sent"], body["commit"]), (self.URL, 1, int(NIGHT), COMMIT))
        self.assertEqual(entry["MessageGroupId"], "vt-5003175:archive-only")
        self.assertIn("queued:vt-5003175:archive-only", table.items)
        # Its next run's item: counted again, so its id differs from the last.
        sent, again, _ = self.run_again(self.BACKFILLING, item=body)
        self.assertEqual(json.loads(again.sent[0][1]["MessageBody"])["attempt"], 2)
        self.assertNotEqual(again.sent[0][1]["MessageDeduplicationId"], entry["MessageDeduplicationId"])

    def test_not_sent_when_its_run_left_nothing_to_go_on_with(self):
        for summary in (None, {"more_now": False, "archived": 40, "errors": []},
                        {"more_now": True, "archived": 0, "errors": []},
                        {"more_now": True, "archived": 40, "errors": ["The search file could not be built"]},
                        {"more_now": True, "errors": []}, ["not a summary"]):
            sent, sqs, _ = self.run_again(summary)
            self.assertEqual((sent, sqs.sent), (False, []), summary)

    def test_a_listing_with_more_to_read_is_sent_to_wait_its_turn(self):
        listing = {"more_now": False, "archived": 0, "errors": [], "listing_more": True}
        sent, sqs, table = self.run_again(listing)
        self.assertTrue(sent)
        body = json.loads(sqs.sent[0][1]["MessageBody"])
        self.assertEqual((body["attempt"], body["not_before"]), (1, int(NIGHT + 3600 + o.LISTING_WAIT)))
        self.assertIn("queued:vt-5003175:archive-only", table.items)
        # Even with a download's error: the listing goes on.
        self.assertTrue(self.run_again(dict(listing, errors=["a download failed"]))[0])
        # Backfilling too: fed at once.
        sent, sqs, _ = self.run_again(dict(self.BACKFILLING, listing_more=True))
        self.assertNotIn("not_before", json.loads(sqs.sent[0][1]["MessageBody"]))
        # Not past its days, nor switched off.
        self.assertFalse(self.run_again(listing, now=NIGHT + (o.AGAIN_DAYS + 1) * 86400)[0])
        self.assertFalse(self.run_again(listing, b=bucket(on=False))[0])
        # A listing with nothing more to read (a step that failed waits its week) isn't sent.
        self.assertFalse(self.run_again(dict(listing, listing_more=False))[0])

    def test_a_town_that_found_its_vendors_turn_taken_waits_longer_each_time(self):
        wait = {"more_now": False, "archived": 0, "errors": [], "listing_turn_wait": True}
        item = dict(ITEM, first_sent=int(NIGHT))
        waits = []
        for n in range(8):
            sent, sqs, _ = self.run_again(wait, item=item)
            self.assertTrue(sent)
            item = json.loads(sqs.sent[0][1]["MessageBody"])
            self.assertEqual(item["turn_waits"], n + 1)
            waits.append(item["not_before"] - (NIGHT + 3600))
        floors = [min(o.LISTING_WAIT * 2 ** n, o.TURN_WAIT_MAX) for n in range(8)]
        for got, floor in zip(waits, floors):
            self.assertTrue(floor - 1 <= got <= floor * 1.25, (got, floor))
        self.assertEqual(floors[-1], o.TURN_WAIT_MAX)
        # A run that got somewhere starts the count over: fed LISTING_WAIT later, its turn_waits gone.
        sent, sqs, _ = self.run_again(dict(wait, listing_more=True), item=item)
        body = json.loads(sqs.sent[0][1]["MessageBody"])
        self.assertNotIn("turn_waits", body)
        self.assertEqual(body["not_before"], int(NIGHT + 3600 + o.LISTING_WAIT))
        # Backfilling: fed at once, the count gone too.
        sent, sqs, _ = self.run_again(dict(self.BACKFILLING, listing_turn_wait=True), item=item)
        body = json.loads(sqs.sent[0][1]["MessageBody"])
        self.assertNotIn("not_before", body)
        self.assertNotIn("turn_waits", body)
        # A count that isn't one is taken as none.
        sent, sqs, _ = self.run_again(wait, item=dict(item, turn_waits="9"))
        self.assertEqual(json.loads(sqs.sent[0][1]["MessageBody"])["turn_waits"], 1)
        # Not past its days.
        self.assertFalse(self.run_again(wait, now=NIGHT + (o.AGAIN_DAYS + 1) * 86400)[0])

    def test_not_sent_once_switched_off_or_past_its_days(self):
        for b in (bucket(on=False), bucket(on=["ri"]), bucket(off={"5003175": "another town's documents"})):
            self.assertFalse(self.run_again(self.BACKFILLING, b=b)[0])
        self.assertFalse(self.run_again(self.BACKFILLING, now=NIGHT + (o.AGAIN_DAYS + 1) * 86400)[0])
        # An item sent before first_sent existed: its state's coverage job sends it.
        self.assertFalse(self.run_again(self.BACKFILLING, item=dict(ITEM))[0])

    def test_not_sent_while_its_town_is_still_marked_queued_and_unmarked_when_the_send_fails(self):
        table = Table()
        table.items["queued:vt-5003175:archive-only"] = {"key": "queued:vt-5003175:archive-only", "run": "other",
                                                         "until": int(NIGHT + 86400)}
        sent, sqs, _ = self.run_again(self.BACKFILLING, table=table)
        self.assertEqual((sent, sqs.sent), (False, []))
        sent, _, table = self.run_again(self.BACKFILLING, sqs=Sqs(fail={"vt-5003175"}))
        self.assertFalse(sent)
        self.assertNotIn("queued:vt-5003175:archive-only", table.items)


if __name__ == "__main__":
    unittest.main()
