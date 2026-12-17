"""coverage-state.sh's run of the coverage job and the archive-only sends after it: python -m unittest discover -s
workers"""

import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parent / "coverage-state.sh"


class CoverageAndSends(unittest.TestCase):
    """The script from its coverage job on, under its own shell options, with python3 a stand-in that exits with the
    coverage job's status and writes down each archive-only send."""

    def run_tail(self, coverage_status: int, queue: str = "https://sqs/archive-only.fifo",
                 dispatch_status: int = 0) -> tuple[int, list[str]]:
        script = SCRIPT.read_text()
        start = script.index("cd /engine\n")
        tail = script[start + len("cd /engine\n"):]
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls"
            program = (
                "set -euo pipefail\n"
                f'python3() {{ echo "$*" >> {log}; case "$*" in -m\\ pipeline.coverage_job*) '
                f"return {coverage_status};; *dispatch*) return {dispatch_status};; esac; }}\n"
                'state=ma root=/network commit=abc pinned=1.2.3 COVERAGE_BUCKET=c DOCUMENTS_BUCKET=d '
                f'AWS_BATCH_JOB_ID=job-1 ARCHIVE_ONLY_QUEUE_URL="{queue}"\n'
                + tail)
            done = subprocess.run(["bash", "-c", program], check=False, capture_output=True, text=True)
            calls = log.read_text().splitlines() if log.exists() else []
        return done.returncode, calls

    def test_the_towns_are_sent_after_a_night_that_worked(self):
        code, calls = self.run_tail(0)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].startswith("-m pipeline.coverage_job ma "))
        self.assertIn("/network/workers/archive_only_aws.py dispatch --state ma --commit abc --run job-1", calls[1])

    def test_a_state_search_that_failed_still_sends_the_towns_and_fails_the_job(self):
        # Exit 3: the night's merge is saved; only the state's search files weren't built.
        code, calls = self.run_tail(3)
        self.assertEqual(code, 3)
        self.assertEqual(len(calls), 2)
        self.assertIn("dispatch", calls[1])

    def test_a_night_that_failed_sends_nothing(self):
        code, calls = self.run_tail(1)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)

    def test_a_send_that_fails_fails_the_job(self):
        self.assertEqual(self.run_tail(0, dispatch_status=2)[0], 2)
        self.assertEqual(self.run_tail(3, dispatch_status=2)[0], 2)

    def test_without_a_queue_nothing_is_sent(self):
        code, calls = self.run_tail(3, queue="")
        self.assertEqual(code, 3)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
