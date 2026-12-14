"""role_credentials.py's copy of the job role's credentials: python -m unittest discover -s workers"""

import configparser
import contextlib
import io
import os
import stat
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import role_credentials as r  # noqa: E402

SECRET = "secret-not-to-print"


class Credentials:
    def __init__(self, method=r.CONTAINER, hours=6.0, token="token-1"):
        self.method = method
        self._expiry_time = datetime.now(timezone.utc) + timedelta(hours=hours)
        self.frozen = SimpleNamespace(access_key="ASIAEXAMPLE", secret_key=SECRET, token=token)

    def get_frozen_credentials(self):
        return self.frozen


class Session:
    def __init__(self, credentials):
        self.credentials = credentials

    def get_credentials(self):
        if isinstance(self.credentials, Exception):
            raise self.credentials
        return self.credentials


class Test(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "credentials"

    def test_saves_the_container_roles_credentials_privately(self):
        self.assertTrue(r.save(self.path, Session(Credentials()), env={}))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        parsed = configparser.ConfigParser()
        parsed.read(self.path)
        self.assertEqual(dict(parsed["default"]), {"aws_access_key_id": "ASIAEXAMPLE", "aws_secret_access_key": SECRET,
                                                   "aws_session_token": "token-1"})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["credentials"])  # no temporary file left

    def test_profile_named_by_the_job(self):
        r.save(self.path, Session(Credentials()), env={"AWS_PROFILE": "job"})
        parsed = configparser.ConfigParser()
        parsed.read(self.path)
        self.assertEqual(parsed.sections(), ["job"])

    def test_other_providers_are_not_copied(self):
        for credentials in (None, Credentials(method="env"), Credentials(method="shared-credentials-file")):
            self.assertFalse(r.save(self.path, Session(credentials), env={}))
            self.assertFalse(self.path.exists())

    def test_fresh_while_they_last_past_the_margin(self):
        r.save(self.path, Session(Credentials(hours=1)), env={})
        self.assertTrue(r.fresh(self.path))
        self.assertFalse(r.fresh(self.path, now=time.time() + 3600 - r.MARGIN + 5))
        self.assertFalse(r.fresh(self.dir / "none"))
        (self.dir / "bad").write_text("[default]\n")
        self.assertFalse(r.fresh(self.dir / "bad"))

    def test_keep_replaces_the_copy_and_keeps_it_when_the_endpoint_stops(self):
        session = Session(Credentials())
        r.save(self.path, session, env={})
        session.credentials = Credentials(token="token-2")
        r.keep(self.path, session, sleep=lambda s: None, rounds=1)
        self.assertIn("token-2", self.path.read_text())
        session.credentials = RuntimeError(f"Error retrieving metadata: {SECRET}")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            r.keep(self.path, session, sleep=lambda s: None, rounds=1)
        self.assertIn("token-2", self.path.read_text())
        self.assertTrue(r.fresh(self.path))
        self.assertNotIn(SECRET, err.getvalue())

    def test_botocore_reads_the_copy(self):
        try:
            import botocore.session
        except ImportError:
            self.skipTest("botocore isn't installed")
        r.save(self.path, Session(Credentials()), env={})
        env = {"AWS_SHARED_CREDENTIALS_FILE": str(self.path), "AWS_CONFIG_FILE": str(self.dir / "none"),
               # Unreachable: the shared file comes before the container provider in the chain.
               "AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://127.0.0.1:9/creds"}
        saved = {k: os.environ.get(k) for k in [*env, "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_PROFILE"]}
        try:
            for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_PROFILE"):
                os.environ.pop(k, None)
            os.environ.update(env)
            credentials = botocore.session.get_session().get_credentials()
            self.assertEqual(credentials.method, "shared-credentials-file")
            self.assertEqual(credentials.get_frozen_credentials().token, "token-1")
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_main_never_prints_a_key(self):
        out, err = io.StringIO(), io.StringIO()
        real = r.resolve
        r.resolve = lambda session=None: (_ for _ in ()).throw(RuntimeError(SECRET))
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(r.main(["save", str(self.path)]), 1)
        finally:
            r.resolve = real
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
