"""The validated H must be the H the Actor will receive."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from proposer.runner import validation_artifacts, verified_library


class FinalLibraryValidation(unittest.TestCase):
    def test_validation_follows_the_final_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            h = run / 'workspace/H0'
            scripts = h / 'capabilities/test/scripts'
            scripts.mkdir(parents=True)
            (h / 'orchestrator.md').write_text('orchestrator')
            script = scripts / 'test.py'
            script.write_text('print(1)')
            (h.parent / 'bootstrap_report.md').write_text('report')
            (run / 'run-result.json').write_text('{"status":"completed"}')

            def record(name, execution):
                folder = run / 'validation' / name
                folder.mkdir(parents=True)
                shutil.copytree(h, folder / 'h-snapshot')
                result = {'status': 'passed' if execution in (None, 0) else 'execution_failed',
                          'preflight_exit_code': 0, 'execution_exit_code': execution}
                (folder / 'result.json').write_text(json.dumps(result))

            record('original', 0)
            self.assertTrue(verified_library(run))
            script.write_text('print(2)')
            self.assertFalse(verified_library(run))
            record('new-failed', 1)
            record('new-preflight-only', None)
            artifacts = validation_artifacts(run)
            self.assertTrue(artifacts['successful_preflight'])
            self.assertFalse(artifacts['script_validation'])
            self.assertNotIn('validation/original/result.json', artifacts['matching_validation_reports'])
            self.assertFalse(verified_library(run))
            record('new-execution', 0)
            self.assertTrue(verified_library(run))
            (h / 'orchestrator.md').write_text('updated')
            self.assertFalse(verified_library(run))


if __name__ == '__main__':
    unittest.main()
