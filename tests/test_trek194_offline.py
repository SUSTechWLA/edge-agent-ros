"""SDD-194. Test the standalone mission implementation, never the installed Agent."""
from pathlib import Path
import subprocess
import sys
import unittest


STUDY = Path(__file__).resolve().parents[1] / "research" / "trek-194"


class OfflineMissionStudy(unittest.TestCase):
    def run_study(self, *args):
        # A new interpreter prevents the root checkout's imports from leaking into this study.
        subprocess.run([sys.executable, "-E", "-s", "-B", "-m", *args], cwd=STUDY, check=True)

    def test_permissions_plans_and_station(self):
        self.run_study("unittest", "discover", "-s", "tests", "-p", "test_*.py", "-q")

    def test_replay_and_reconcile_all_arms(self):
        self.run_study("tests.system.sdd194_evidence")


if __name__ == "__main__":
    unittest.main()
