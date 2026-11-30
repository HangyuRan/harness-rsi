"""The fixture clock starts with execution and enforces the deadline it publishes."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from harness import validate


class FixtureClockTests(unittest.TestCase):
    def run_fixture(self, work, argv, budget):
        # docker exec sets the working directory to /workspace. Use a fresh
        # local directory for this shell-level test of the same launcher.
        start = ['sh', '-c', 'cd "$1"; shift; exec "$@"', 'fixture', str(work)]
        with (work / 'execution.log').open('wb') as log:
            return validate.clocked_fixture(start, argv, budget, log)

    def test_fixture_can_read_current_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            before = time.time()
            result = self.run_fixture(work, ['cat', '.runtime/task_clock.json'], 10)
            after = time.time()
            self.assertEqual(result.returncode, 0)
            clock = json.loads((work / 'execution.log').read_text())
            self.assertEqual(set(clock), {'start_timestamp', 'deadline_timestamp', 'time_budget_seconds'})
            self.assertLessEqual(before, clock['start_timestamp'])
            self.assertLessEqual(clock['start_timestamp'], after)
            self.assertEqual(clock['time_budget_seconds'], 10)
            self.assertEqual(clock['deadline_timestamp'], clock['start_timestamp'] + 10)

    def test_fixture_process_times_out_at_its_published_deadline(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            with self.assertRaises(subprocess.TimeoutExpired):
                self.run_fixture(work, ['sleep', '10'], 0.25)
            clock = json.loads((work / '.runtime/task_clock.json').read_text())
            self.assertEqual(clock['time_budget_seconds'], 0.25)
            self.assertAlmostEqual(time.time(), clock['deadline_timestamp'], delta=1)


if __name__ == '__main__':
    unittest.main()
