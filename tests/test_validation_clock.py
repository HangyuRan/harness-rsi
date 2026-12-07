"""The fixture may finish normally or be killed when its budget expires."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from harness import validate


class FixtureTimeoutTests(unittest.TestCase):
    def test_fixture_finishes_within_budget(self):
        with tempfile.TemporaryFile() as log:
            result = validate.clocked_fixture([], ['printf', '%s', 'fixture complete'], 10, log)
            self.assertEqual(result.returncode, 0)
            log.seek(0)
            self.assertEqual(log.read(), b'fixture complete')

    def test_timeout_kills_fixture_process(self):
        with tempfile.TemporaryDirectory() as temp:
            pid = Path(temp) / 'pid'
            argv = ['sh', '-c', 'echo $$ > "$1"; exec sleep 10', 'fixture', str(pid)]
            with tempfile.TemporaryFile() as log, self.assertRaises(subprocess.TimeoutExpired):
                validate.clocked_fixture([], argv, 0.25, log)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)


if __name__ == '__main__':
    unittest.main()
