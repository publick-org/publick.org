"""archive_only_aws.py, with stand-ins for S3, SQS, DynamoDB and ECR: python -m unittest discover -s workers"""

import contextlib
import fnmatch
import io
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

    def put_object(self, Bucket, Key, Body, ContentType, **more):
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


def dispatch(b, sqs=None, table=None, now=NIGHT, env=ENV):
    sqs, table = sqs or Sqs(), table or Table()
    status = o.dispatch("vt", COMMIT, "77", b, sqs, table, Ecr(), ENGINE, env=env, now=now)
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

    def test_a_portal_states_towns_go_to_the_portal_queue_as_their_own_kind(self):
        env = dict(ENV, ARCHIVE_PORTAL_QUEUE_URL="https://sqs/archive-portal.fifo")
        for kept in ({"portal": True}, {"snapshot": {"seen": 1}}):  # the second kept before watch.json said
            b = bucket()
            b.client.objects["archive-config/vt/watch.json"] = json.dumps(kept).encode()
            status, sqs, table = dispatch(b, env=env)
            self.assertEqual(status, 0)
            self.assertEqual({u for u, _ in sqs.sent}, {"https://sqs/archive-portal.fifo"}, kept)
            bodies = [json.loads(e["MessageBody"]) for _, e in sqs.sent]
            self.assertEqual({b["kind"] for b in bodies}, {"archive-portal"})
            self.assertEqual([e["MessageGroupId"] for _, e in sqs.sent],
                             ["vt-5061225:archive-portal", "vt-5003175:archive-portal"])
            self.assertIn("queued:vt-5061225:archive-portal", table.items)
        # A state whose watch reads no portal, or with no portal queue given: the archive-only queue.
        for kept, given in (({"portal": False, "snapshot": {"seen": 1}}, env), ({"portal": True}, ENV), ({}, env)):
            b = bucket()
            b.client.objects["archive-config/vt/watch.json"] = json.dumps(kept).encode()
            _, sqs, _ = dispatch(b, env=given)
            self.assertEqual({u for u, _ in sqs.sent}, {"https://sqs/archive-only.fifo"}, kept)
            self.assertEqual({json.loads(e["MessageBody"])["kind"] for _, e in sqs.sent}, {"archive-only"})

    def test_a_portal_states_town_is_sent_while_its_archive_only_item_stands(self):
        # That item finishes unrun once fed (moved()); the feeder runs one job of a town at a time.
        env = dict(ENV, ARCHIVE_PORTAL_QUEUE_URL="https://sqs/archive-portal.fifo")
        b = bucket()
        b.client.objects["archive-config/vt/watch.json"] = b'{"portal": true}'
        table = Table()
        table.items["queued:vt-5061225:archive-only"] = {"key": "queued:vt-5061225:archive-only",
                                                         "until": int(NIGHT + 3600), "run": "70"}
        _, sqs, _ = dispatch(b, table=table, env=env)
        self.assertEqual([json.loads(e["MessageBody"])["town"] for _, e in sqs.sent], ["vt-5061225", "vt-5003175"])
        self.assertEqual({u for u, _ in sqs.sent}, {"https://sqs/archive-portal.fifo"})

    def test_an_archive_only_town_isnt_sent_while_its_portal_item_stands(self):
        # A state no longer read from its portal (or with no portal queue given) waits for its portal items.
        b = bucket()
        b.client.objects["archive-config/vt/watch.json"] = b'{"portal": false}'
        table = Table()
        table.items["queued:vt-5003175:archive-portal"] = {"key": "queued:vt-5003175:archive-portal",
                                                           "until": int(NIGHT + 3600), "run": "70"}
        _, sqs, _ = dispatch(b, table=table)
        self.assertEqual([json.loads(e["MessageBody"])["town"] for _, e in sqs.sent], ["vt-5061225"])
        # Its mark run out: sent.
        _, sqs, _ = dispatch(b, table=table, now=NIGHT + 2 * 3600)
        self.assertEqual([json.loads(e["MessageBody"])["town"] for _, e in sqs.sent], ["vt-5003175"])

    def test_a_mark_that_cant_be_read_doesnt_hold_a_town_back(self):
        class Denied(Table):
            def get_item(self, Key, ConsistentRead=True):
                raise RuntimeError("AccessDenied")
        _, sqs, _ = dispatch(bucket(), table=Denied())
        self.assertEqual(len(sqs.sent), 2)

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
        self.assertEqual(o.item_of(json.dumps({**ITEM, "kind": "archive-fresh"}))["kind"], "archive-fresh")
        self.assertTrue(o.item_of(json.dumps(o.watch_item("vt", COMMIT, NIGHT)))["watch"])
        watch = o.watch_item("vt", COMMIT, NIGHT)
        for bad in ({**ITEM, "town": "barre-vt"}, {**ITEM, "geoid": "12"}, {**ITEM, "kind": "daily"},
                    {**ITEM, "entry": town("5061225", "rutland-city-vt")}, {**ITEM, "watch": False},
                    {**watch, "kind": "archive-only"}, {**watch, "town": "vt-5003175"}, {**watch, "geoid": "5003175"},
                    {**watch, "state": "VT"}):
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
        _, sqs, _ = dispatch(b, now=NIGHT + 12 * 3600)
        self.assertEqual([json.loads(e["MessageBody"])["town"] for _, e in sqs.sent], ["vt-5061225"])
        # The next night it's sent, whenever its run ran, its listing read again at once.
        _, sqs, _ = dispatch(b, now=NIGHT + 86400 - 2 * 3600)
        bodies = {json.loads(e["MessageBody"])["town"]: json.loads(e["MessageBody"]) for _, e in sqs.sent}
        self.assertEqual(set(bodies), {"vt-5003175", "vt-5061225"})
        self.assertIs(bodies["vt-5003175"]["relist_now"], True)
        self.assertNotIn("relist_now", bodies["vt-5061225"])
        # A run with more to do is sent the next night, its listing read when it's due.
        (out / "summary.json").write_text(json.dumps({"more_now": True, "errors": []}))
        o.finish(ITEM, b, out, now=NIGHT)
        _, sqs, _ = dispatch(b, now=NIGHT + 12 * 3600)
        self.assertEqual(len(sqs.sent), 2)
        self.assertFalse(any("relist_now" in json.loads(e["MessageBody"]) for _, e in sqs.sent))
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


class Moved(unittest.TestCase):
    ENV = dict(ENV, ARCHIVE_PORTAL_QUEUE_URL="https://sqs/archive-portal.fifo")

    def item(self, kind="archive-only"):
        return o.item_for("vt", town("5003175", "barre-vt"), "c", "70", NIGHT, kind)

    def portal_bucket(self, portal=True):
        b = bucket()
        b.client.objects["archive-config/vt/watch.json"] = json.dumps({"portal": portal}).encode()
        return b

    def marked(self, until=NIGHT + 3600):
        table = Table()
        table.items["queued:vt-5003175:archive-portal"] = {"key": "queued:vt-5003175:archive-portal",
                                                           "until": int(until), "run": "71"}
        return table

    def test_an_archive_only_item_of_a_portal_town_whose_portal_item_stands_isnt_run(self):
        self.assertTrue(o.moved(self.item(), self.portal_bucket(), self.marked(), self.ENV, NIGHT))

    def test_run_otherwise(self):
        cases = (
            (self.item(), self.portal_bucket(), Table(), self.ENV),  # no portal item: it runs, again() moves it
            (self.item(), self.portal_bucket(), self.marked(NIGHT - 1), self.ENV),  # its mark run out
            (self.item(), self.portal_bucket(False), self.marked(), self.ENV),  # not a portal state
            (self.item(), self.portal_bucket(), self.marked(), ENV),  # no portal queue given
            (self.item("archive-portal"), self.portal_bucket(), self.marked(), self.ENV),  # the portal item itself
        )
        for item, b, table, env in cases:
            self.assertFalse(o.moved(item, b, table, env, NIGHT))

        class Denied(Table):
            def get_item(self, Key, ConsistentRead=True):
                raise RuntimeError("AccessDenied")
        self.assertFalse(o.moved(self.item(), self.portal_bucket(), Denied(), self.ENV, NIGHT))

    def test_an_unreadable_watch_is_read_as_no_portal_and_said(self):
        b = bucket()
        b.client.objects["archive-config/vt/watch.json"] = b"{not json"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(o.own_queue(b, "vt", self.ENV), ("https://sqs/archive-only.fifo", "archive-only"))
        self.assertIn("isn't JSON", err.getvalue())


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

    def test_sent_as_the_kind_given_to_its_queue(self):
        out = Path(tempfile.mkdtemp())
        (out / "summary.json").write_text(json.dumps(self.BACKFILLING))
        sqs, table = Sqs(), Table()
        item = dict(ITEM, first_sent=int(NIGHT))
        self.assertTrue(o.again(item, bucket(), out, sqs, table, "https://sqs/archive-portal.fifo",
                                now=NIGHT + 3600, kind="archive-portal"))
        [(url, entry)] = sqs.sent
        body = json.loads(entry["MessageBody"])
        self.assertEqual((url, body["kind"], entry["MessageGroupId"]),
                         ("https://sqs/archive-portal.fifo", "archive-portal", "vt-5003175:archive-portal"))
        self.assertIn("queued:vt-5003175:archive-portal", table.items)
        self.assertEqual(o.item_of(entry["MessageBody"])["kind"], "archive-portal")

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

    def test_a_fresh_items_next_is_the_towns_own_on_its_queue(self):
        fresh = dict(ITEM, kind="archive-fresh", relist_now=True, first_sent=int(NIGHT), run="w100")
        sent, sqs, table = self.run_again(self.BACKFILLING, item=fresh)
        self.assertTrue(sent)
        [(url, entry)] = sqs.sent
        body = json.loads(entry["MessageBody"])
        self.assertEqual((url, body["kind"], body["attempt"]), (self.URL, "archive-only", 1))
        self.assertNotIn("relist_now", body)
        self.assertEqual(entry["MessageGroupId"], "vt-5003175:archive-only")
        self.assertIn("queued:vt-5003175:archive-only", table.items)


FRESH_ENV = dict(ENV, ARCHIVE_FRESH_QUEUE_URL="https://sqs/archive-fresh.fifo")
# The archive job's role's keys in the daily table (infra: archive.tf, DailyTable).
ROLE_KEYS = ("done:*-archive-*", "queued:*:archive", "queued:*:archive-only", "queued:*:archive-fresh", "vendor:*")
BARRE, RUTLAND = "5003175", "5061225"


def holdings(total):
    return json.dumps({"format": "publick-archive-holdings", "version": 1,
                       "sources": {"town/agendas/x": {"total": total}}}).encode()


def portal(changed=(), snapshot=None, code=0, stderr="", calls=None):
    """A stand-in for the engine's pipeline.portal_watch: the towns it names, and the snapshot it writes."""
    calls = [] if calls is None else calls

    def fake(args, cwd=None, capture_output=None, text=None, timeout=None):
        given = Path(args[args.index("--snapshot") + 1])
        calls.append(json.loads(given.read_text()) if given.exists() else None)
        if code == 0:
            Path(args[args.index("--out") + 1]).write_text(json.dumps(
                {"format": "publick-portal-watch", "version": 1, "state": args[3], "portal": True,
                 "changed": list(changed), "snapshot": snapshot}))
        return subprocess.CompletedProcess(args, code, "", stderr)
    return fake, calls


class Leases:
    def __init__(self, taken=False):
        self.taken, self.held = taken, []

    def acquire(self, table, name, holder, limit, job=None, wait=None):
        self.held.append(name)
        return not self.taken

    def release(self, table, name, holder):
        self.held.remove(name)


class Watch(unittest.TestCase):
    def setUp(self):
        self.b = bucket()
        self.docs = o.Bucket(S3({f"archive-only/vt/{BARRE}/archive/holdings.json": holdings(3)}), "documents")
        self.sqs, self.table, self.leases = Sqs(), Table(), Leases()

    def caught_up(self, geoid=BARRE, caught_up=True):
        self.b.client.objects[f"archive-config/vt/{geoid}.json"] = json.dumps(
            {"config": "[town]\n", "at": "2026-12-14T01:00:00+00:00", "ran_at": "2026-12-14T01:00:00+00:00",
             "caught_up": caught_up}).encode()

    def watch(self, item=None, run=None, now=NIGHT + 3600, env=FRESH_ENV):
        item = item or o.watch_item("vt", COMMIT, NIGHT)
        run = run or portal()[0]
        return o.watch(item, self.b, self.docs, "https://files.example/", self.sqs, self.table, ENGINE,
                       Path(tempfile.mkdtemp()), env=env, now=now, run=run, lease=self.leases.acquire,
                       unlease=self.leases.release)

    def kept(self):
        return json.loads(self.b.client.objects["archive-config/vt/watch.json"])

    def bodies(self):
        return [(url, json.loads(e["MessageBody"]), e) for url, e in self.sqs.sent]

    def test_dispatch_starts_the_watch_once(self):
        status, sqs, table = dispatch(self.b, env=FRESH_ENV)
        [(url, watch, entry)] = [(u, json.loads(e["MessageBody"]), e) for u, e in sqs.sent
                                 if "watch" in e["MessageBody"]]
        self.assertEqual((url, watch["town"], watch["kind"], entry["MessageGroupId"]),
                         ("https://sqs/archive-fresh.fifo", "vt-watch", "archive-fresh", "vt-watch:archive-fresh"))
        self.assertNotIn("not_before", watch)
        self.assertEqual(table.items["queued:vt-watch:archive-fresh"]["until"], int(NIGHT + o.WATCH_MARK_HOURS * 3600))
        # Queued still: not started again.
        _, again, _ = dispatch(self.b, table=table, env=FRESH_ENV)
        self.assertFalse(any("watch" in e["MessageBody"] for _, e in again.sent))
        # Running (it ran lately): not started again, its mark gone or not.
        self.b.client.objects["archive-config/vt/watch.json"] = json.dumps(
            {"ran_at": o._stamp(NIGHT + 86400 - 3600), "next": "w1"}).encode()
        _, again, _ = dispatch(self.b, now=NIGHT + 86400, env=FRESH_ENV)
        self.assertFalse(any("watch" in e["MessageBody"] for _, e in again.sent))
        # Not run for WATCH_STALE, and no mark: started again.
        _, again, _ = dispatch(self.b, now=NIGHT + 86400 + o.WATCH_STALE, env=FRESH_ENV)
        self.assertTrue(any("watch" in e["MessageBody"] for _, e in again.sent))
        # Not without the queue, nor switched off.
        _, none, _ = dispatch(bucket())
        self.assertFalse(any("watch" in e["MessageBody"] for _, e in none.sent))
        _, none, _ = dispatch(bucket(on=False), env=FRESH_ENV)
        self.assertEqual(none.sent, [])

    def test_a_watch_sends_its_changed_caught_up_towns_lists_the_held_and_sends_its_next(self):
        self.caught_up(BARRE)
        self.caught_up(RUTLAND, caught_up=False)
        item = o.watch_item("vt", COMMIT, NIGHT)
        run, calls = portal([BARRE, RUTLAND, "5099999"], snapshot={"seen": 1})
        self.assertEqual(self.watch(item, run), 0)
        self.assertEqual(calls, [None])
        sent = self.bodies()
        fresh = [b for _, b, _ in sent if not b.get("watch")]
        self.assertEqual([b["town"] for b in fresh], ["vt-5003175"])
        self.assertEqual((fresh[0]["kind"], fresh[0]["relist_now"], fresh[0]["run"]), ("archive-fresh", True, item["run"]))
        self.assertEqual(fresh[0]["entry"]["slug"], "barre-vt")
        self.assertEqual(o.item_of(json.dumps(fresh[0]))["geoid"], BARRE)
        [(url, nxt, entry)] = [s for s in sent if s[1].get("watch")]
        self.assertEqual((url, nxt["not_before"]), ("https://sqs/archive-fresh.fifo", int(NIGHT + 3600 + o.WATCH_EVERY)))
        self.assertNotEqual(entry["MessageDeduplicationId"], o.daily_aws.dedup(item))
        self.assertEqual(self.table.items["queued:vt-watch:archive-fresh"]["run"], nxt["run"])
        self.assertIn("queued:vt-5003175:archive-fresh", self.table.items)
        kept = self.kept()
        self.assertEqual((kept["next"], kept["snapshot"], kept["listed"]), (nxt["run"], {"seen": 1}, {BARRE: "barre-vt"}))
        listed = json.loads(self.docs.client.objects["archive-only/vt/listed.json"])
        self.assertEqual(listed, {"format": "publick-archive-listed", "version": 1, "state": "vt", "towns": [
            {"slug": "barre-vt", "archive": f"https://files.example/archive-only/vt/{BARRE}/archive/"}]})
        self.assertEqual(self.leases.held, [])
        for key in self.table.items:
            self.assertTrue(any(fnmatch.fnmatch(key, k) for k in ROLE_KEYS), key)
        # The next item: given the snapshot kept; a town listed isn't read again, nor listed.json written unchanged.
        self.sqs.sent.clear()
        reads = []
        get = self.docs.client.get_object
        self.docs.client.get_object = lambda Bucket, Key: reads.append(Key) or get(Bucket=Bucket, Key=Key)
        puts = len(self.docs.client.puts)
        run, calls = portal([], snapshot={"seen": 2})
        self.assertEqual(self.watch(nxt, run, now=NIGHT + 3600 + o.WATCH_EVERY), 0)
        self.assertEqual(calls, [{"seen": 1}])
        self.assertEqual(reads, [f"archive-only/vt/{RUTLAND}/archive/holdings.json"])
        self.assertEqual(len(self.docs.client.puts), puts)
        self.assertEqual(self.kept()["snapshot"], {"seen": 2})
        # The item that ran before (a retry after its run went through) does nothing.
        self.sqs.sent.clear()
        self.assertEqual(self.watch(nxt, run, now=NIGHT + 3600 + o.WATCH_EVERY + 60), 0)
        self.assertEqual(self.sqs.sent, [])

    def test_a_second_chain_is_dropped_unless_the_watch_stopped(self):
        self.watch()
        self.sqs.sent.clear()
        other = o.watch_item("vt", COMMIT, NIGHT + 600)
        self.assertEqual(self.watch(other, now=NIGHT + 2 * 3600), 0)
        self.assertEqual(self.sqs.sent, [])
        # Once no watch has run for WATCH_STALE, any watch item takes the chain over; the chain's own next item,
        # queued still (held back behind the daily runs), isn't doubled, and runs after it.
        queued = self.kept()["next"]
        self.assertEqual(self.watch(other, now=NIGHT + 3600 + o.WATCH_STALE), 0)
        self.assertEqual(self.sqs.sent, [])
        self.assertIsNone(self.kept()["next"])
        late = dict(o.watch_item("vt", COMMIT, NIGHT), run=queued)
        self.assertEqual(self.watch(late, now=NIGHT + 3600 + o.WATCH_STALE + 600), 0)
        self.assertEqual(self.kept()["next"], self.bodies()[0][1]["run"])

    def test_a_next_item_whose_run_couldnt_write_watch_json_still_runs(self):
        self.watch()
        [(_, nxt, _)] = self.bodies()
        self.sqs.sent.clear()
        self.b.client.objects["archive-config/vt/watch.json"] = json.dumps(
            {"ran_at": o._stamp(NIGHT), "next": nxt["after"]}).encode()
        self.assertEqual(self.watch(nxt, now=NIGHT + 3600 + o.WATCH_EVERY), 0)
        self.assertEqual(len(self.sqs.sent), 1)

    def test_a_watch_running_or_switched_off_does_nothing(self):
        self.leases.taken = True
        self.watch()
        self.assertEqual(self.sqs.sent, [])
        self.leases.taken = False
        self.b = bucket(on=["ri"])
        self.watch()
        self.assertEqual(self.sqs.sent, [])
        self.assertNotIn("archive-config/vt/watch.json", self.b.client.objects)

    def test_a_state_switched_off_lists_none_of_its_towns(self):
        self.watch()
        self.assertEqual(len(json.loads(self.docs.client.objects["archive-only/vt/listed.json"])["towns"]), 1)
        self.sqs.sent.clear()
        self.b.client.objects["switches.json"] = json.dumps({"archive_only": ["ri"]}).encode()
        self.assertEqual(self.watch(now=NIGHT + 3600 + o.WATCH_EVERY), 0)
        self.assertEqual(self.sqs.sent, [])
        listed = json.loads(self.docs.client.objects["archive-only/vt/listed.json"])
        self.assertEqual((listed["state"], listed["towns"]), ("vt", []))
        self.assertEqual(self.kept()["listed"], {})
        # Switched on again: its towns are read and listed again.
        self.b.client.objects["switches.json"] = json.dumps({"archive_only": True}).encode()
        self.watch(now=NIGHT + 3600 + o.WATCH_STALE)
        self.assertEqual(len(json.loads(self.docs.client.objects["archive-only/vt/listed.json"])["towns"]), 1)

    def test_a_town_with_its_own_item_queued_isnt_sent(self):
        self.caught_up(BARRE)
        self.table.items[f"queued:vt-{BARRE}:archive-only"] = {"run": "77", "until": int(NIGHT + 7200)}
        self.watch(run=portal([BARRE])[0])
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-watch"])
        self.table.items[f"queued:vt-{BARRE}:archive-only"]["until"] = int(NIGHT)
        self.sqs.sent.clear()
        self.b.client.objects.pop("archive-config/vt/watch.json")
        self.watch(run=portal([BARRE])[0], now=NIGHT + 3 * 3600)
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-5003175"])  # the chain's next queued already

    def test_a_town_switched_off_or_with_no_config_isnt_sent(self):
        self.caught_up(BARRE)
        self.b.client.objects["switches.json"] = json.dumps({"archive_only": True, "off": {BARRE: "x"}}).encode()
        self.watch(run=portal([BARRE])[0])
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-watch"])
        # Nor listed, though its archive holds documents.
        self.assertEqual(json.loads(self.docs.client.objects["archive-only/vt/listed.json"])["towns"], [])

    def test_a_failed_send_keeps_the_last_snapshot_and_the_chain_goes_on(self):
        self.caught_up(BARRE)
        self.b.client.objects["archive-config/vt/watch.json"] = json.dumps(
            {"ran_at": o._stamp(NIGHT - o.WATCH_STALE), "next": "w1", "snapshot": {"seen": 0}}).encode()
        self.sqs = Sqs(fail={"vt-5003175"})
        self.assertEqual(self.watch(run=portal([BARRE], snapshot={"seen": 1})[0]), 1)
        self.assertEqual(self.kept()["snapshot"], {"seen": 0})
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-watch"])
        self.assertNotIn("queued:vt-5003175:archive-fresh", self.table.items)

    def test_an_engine_with_no_portal_watch_still_lists_and_goes_on(self):
        run, _ = portal(code=1, stderr="/usr/bin/python: No module named pipeline.portal_watch")
        self.assertEqual(self.watch(run=run), 0)
        self.assertIn("archive-only/vt/listed.json", self.docs.client.objects)
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-watch"])
        # A watch that fails: the same, its status a failure.
        self.sqs.sent.clear()
        nxt = self.kept()["next"]
        run, _ = portal(code=1, stderr="Traceback")
        self.assertEqual(self.watch(item=dict(o.watch_item("vt", COMMIT, NIGHT), run=nxt), run=run,
                                    now=NIGHT + 4 * 3600), 1)
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-watch"])

    def test_the_watch_keeps_whether_it_read_a_portal_and_a_town_queued_as_either_kind_waits(self):
        self.caught_up(BARRE)
        self.table.items["queued:vt-5003175:archive-portal"] = {"key": "queued:vt-5003175:archive-portal",
                                                                "until": int(NIGHT + 7200), "run": "70"}
        self.assertEqual(self.watch(run=portal([BARRE], snapshot={"seen": 1})[0]), 0)
        self.assertEqual([b["town"] for _, b, _ in self.bodies()], ["vt-watch"])
        self.assertIs(self.kept()["portal"], True)
        self.assertTrue(o.is_portal(self.kept()))
        # A watch that fails keeps what the last one found.
        self.sqs.sent.clear()
        run, _ = portal(code=1, stderr="Traceback")
        self.watch(item=dict(o.watch_item("vt", COMMIT, NIGHT), run=self.kept()["next"]), run=run,
                   now=NIGHT + 4 * 3600)
        self.assertIs(self.kept()["portal"], True)

    def test_fresh_items_go_to_the_archive_only_queue_without_the_fresh_one(self):
        self.caught_up(BARRE)
        env = dict(ENV, QUEUE_URL="https://sqs/archive-only.fifo")
        self.watch(run=portal([BARRE])[0], env=env)
        fresh = [(u, b) for u, b, _ in self.bodies() if not b.get("watch")]
        self.assertEqual(fresh[0][0], "https://sqs/archive-only.fifo")
        self.assertEqual(fresh[0][1]["kind"], "archive-only")


if __name__ == "__main__":
    unittest.main()
