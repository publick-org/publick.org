"""Tests of scripts/data_readmes.py, with a stand-in for the town data bucket and a town copied from towns/.

    PYTHONPATH=.publick-engine:scripts python -m unittest scripts/test_data_readmes.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import data_readmes
from pipeline import data_readme

REPO = Path(__file__).resolve().parent.parent
TOWN = "westford-ma"


class Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class Denied(Exception):
    response = {"Error": {"Code": "AccessDenied"}}


class Bucket:
    """get_object over a dict of keys, as the engine's town_data.Store reads it; counts what's read."""

    def __init__(self, objects: dict[str, bytes] | None = None, error: Exception | None = None):
        self.objects = objects or {}
        self.error = error
        self.reads: list[str] = []

    def get_object(self, Bucket, Key, VersionId=None):  # noqa: N803 (boto3's names)
        self.reads.append(Key)
        if self.error:
            raise self.error
        if Key not in self.objects:
            raise Missing(Key)
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": '"x"'}


def manifest(writer: str, files: dict[str, bytes]) -> bytes:
    entries = {n: {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for n, b in files.items()}
    return json.dumps({"writer": writer, "town": TOWN, "files": entries}).encode()


class DataReadmes(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(REPO / "defaults", self.root / "defaults")
        town = self.root / "towns" / TOWN
        shutil.copytree(REPO / "towns" / TOWN / "config", town / "config")
        shutil.copytree(REPO / "towns" / TOWN / "data" / "static", town / "data" / "static")
        self.readme = town / "data" / "README.md"
        self.config_file = next((town / "config").glob("*.toml"))
        self.prefix = data_readmes.network.town_config(self.root, TOWN)["storage"]["prefix"].strip("/")
        env = mock.patch.dict(os.environ, {"TOWN_DATA_BUCKET": "bucket"})
        env.start()
        self.addCleanup(env.stop)

    def bucket(self, daily: dict[str, bytes] | None, recordings: dict[str, bytes] | None = None) -> Bucket:
        objects = {}
        if daily is not None:
            objects[f"{self.prefix}/manifests/daily.json"] = manifest("daily", daily)
            for name, body in daily.items():
                objects[f"{self.prefix}/data/{name}"] = body
        if recordings is not None:
            objects[f"{self.prefix}/manifests/recordings.json"] = manifest("recordings", recordings)
        return Bucket(objects)

    def check(self, client) -> dict:
        config = data_readmes.network.town_config(self.root, TOWN)
        with redirect_stdout(io.StringIO()):
            return data_readmes.check(self.root, TOWN, config, client)

    def run_main(self, client, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(data_readmes.town_data, "make_client", return_value=client), \
                mock.patch("sys.argv", ["data_readmes.py", "--root", str(self.root), *args]), redirect_stdout(out):
            status = data_readmes.main()
        return status, out.getvalue()

    FILES = {"run.json": b"{}", "meetings/meetings.json": b"{}", "meetings/status.json": b"{}",
             "summaries/2026-01-01-board.json": b"{}", "housing/housing.json": b"{}", "place.json": b'{"kind": "town"}'}

    def test_missing_written_then_ok(self):
        client = self.bucket(self.FILES, {"meetings/recordings.json": b"{}"})
        status, out = self.run_main(client)
        self.assertEqual(status, 1)
        self.assertIn(f"::error::{TOWN}: no data/README.md.", out)
        self.assertFalse(self.readme.exists())

        status, out = self.run_main(client, "--write")
        self.assertEqual(status, 1)
        text = self.readme.read_text()
        for path in ("meetings/meetings.json", "meetings/status.json", "summaries/", "housing/housing.json",
                     "meetings/recordings.json", "static/westford-precincts-2022.geojson", "place.json", "run.json"):
            self.assertIn(f"`{path}`", text)
        self.assertNotIn("finance/budget.json", text)
        # The place's word, from data/place.json in the bucket.
        self.assertIn('("town")', text)
        self.assertRegex(text, data_readmes.WRITTEN_BY_TOOL)

        status, out = self.run_main(client)
        self.assertEqual(status, 0, out)
        self.assertIn("1 ok", out)

    def test_many_towns_at_once(self):
        # Each town's thread at once, with a bucket slow to answer: the report stays on stdout, every town's.
        towns = self.root / "towns"
        for i in range(24):
            shutil.copytree(towns / TOWN, towns / f"copy{i}-ma")
        client = self.bucket(self.FILES)
        slow = client.get_object
        client.get_object = lambda **kw: (time.sleep(random.random() / 50), slow(**kw))[1]
        real = sys.stdout
        status, out = self.run_main(client, "--write")
        self.assertIs(sys.stdout, real)
        self.assertEqual(out.count("\nWrote towns/"), 25)
        self.assertIn("25 missing", out)

    def test_file_listed_by_another_writer(self):
        # A recordings file the daily manifest still lists (moved between writers), as a pull takes it.
        client = self.bucket({**self.FILES, "meetings/recordings.json": b"{}"})
        self.assertIn("`meetings/recordings.json`", self.check(client)["text"])

    def test_reads_names_not_files(self):
        client = self.bucket(self.FILES)
        self.check(client)
        data = [k for k in client.reads if "/data/" in k]
        self.assertEqual(data, [f"{self.prefix}/data/place.json"])
        self.assertEqual(len([k for k in client.reads if "/manifests/" in k]), 3)

    def test_place_not_read_when_config_gives_kind(self):
        text = self.config_file.read_text()
        self.config_file.write_text(re.sub(r"^\[town\]\n", '[town]\nkind = "town"\n', text, count=1, flags=re.M))
        client = self.bucket(self.FILES)
        self.assertIn("text", self.check(client))
        self.assertFalse([k for k in client.reads if "/data/" in k])

    def test_drift_and_by_hand(self):
        client = self.bucket(self.FILES)
        written = self.check(client)["text"]
        self.readme.write_text(written.replace("| `housing/housing.json`", "| `housing/old.json`"))
        result = self.check(client)
        self.assertEqual(result["state"], "drift")
        self.assertIn("-| `housing/old.json`", result["diff"])
        status, out = self.run_main(client, "--write")
        self.assertEqual(self.readme.read_text(), written)

        by_hand = "# Data\n\nWritten by a person, with more to say.\n"
        self.readme.write_text(by_hand)
        self.assertEqual(self.check(client)["state"], "by_hand")
        status, out = self.run_main(client, "--write")
        self.assertEqual(status, 0, out)
        self.assertEqual(self.readme.read_text(), by_hand)

    def test_no_finished_run(self):
        self.assertEqual(self.check(self.bucket(None))["state"], "not_run")
        no_record = {k: v for k, v in self.FILES.items() if k != "run.json"}
        self.assertEqual(self.check(self.bucket(no_record))["state"], "not_run")
        status, out = self.run_main(self.bucket(None), "--write")
        self.assertEqual(status, 0, out)
        self.assertFalse(self.readme.exists())

    def test_bucket_not_read(self):
        status, out = self.run_main(Bucket(error=Denied()))
        self.assertEqual(status, 1)
        self.assertIn(f"::error::{TOWN}: its README couldn't be checked", out)

    def test_town_in_git(self):
        # The town's own [town_data] wins over the network's defaults/ (and replaces one of its own, where it has it).
        text = re.sub(r'(?m)^\[town_data\]\nmode = "store"\n', "", self.config_file.read_text())
        self.config_file.write_text(text + '\n[town_data]\nmode = "git"\n')
        data = self.root / "towns" / TOWN / "data"
        for name in ("meetings/meetings.json", "run.json", "labor/unemployment.json"):
            (data / name).parent.mkdir(parents=True, exist_ok=True)
            (data / name).write_text("{}")
        (data / "place.json").write_text('{"kind": "town"}')
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"],
                       check=True)
        result = self.check(None)
        self.assertEqual(result["state"], "missing")
        self.assertIn("`labor/unemployment.json`", result["text"])
        self.assertIn('("town")', result["text"])
        self.assertEqual(result["text"], data_readme.text(data_readmes.network.town_config(self.root, TOWN), data))


if __name__ == "__main__":
    unittest.main()
