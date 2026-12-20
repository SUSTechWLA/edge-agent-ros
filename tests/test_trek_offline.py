"""Run the SDD-165 through SDD-177 research suite outside the runtime import path."""
from pathlib import Path
import re
import subprocess
import sys
import unittest


class ResearchCheckout(unittest.TestCase):
    def test_offline_study(self):
        study = Path(__file__).resolve().parents[1] / "research" / "trek-09"
        cases = study / "tests"
        self.assertTrue((cases / "test_tro_live.py").is_file())
        result = subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-m", "unittest", "discover",
             "-s", "tests", "-p", "test_tro_*.py", "-q"],
            cwd=study, capture_output=True, text=True, errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])
        count = re.search(r"Ran (\d+) tests", result.stderr)
        self.assertIsNotNone(count, result.stderr[-4000:])
        self.assertGreaterEqual(int(count[1]), 118)


if __name__ == "__main__":
    unittest.main()
