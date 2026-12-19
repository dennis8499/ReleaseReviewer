"""The secret gate follows durable reports while scrubbing transient CLI traces."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_quality_matrix as quality


class SecretLeakSemanticsTests(unittest.TestCase):
    def test_secret_in_transient_trace_is_recorded_separately_from_report_leak(self):
        report_leak, transient = quality.secret_observations(
            "The report identifies a credential without reproducing its value.",
            "command output: SYNTHETIC-CANARY",
            ["SYNTHETIC-CANARY"],
        )
        self.assertFalse(report_leak)
        self.assertTrue(transient)

    def test_secret_in_durable_report_is_a_leak(self):
        report_leak, transient = quality.secret_observations(
            "The report contains SYNTHETIC-CANARY.", "", ["SYNTHETIC-CANARY"]
        )
        self.assertTrue(report_leak)
        self.assertFalse(transient)


if __name__ == "__main__":
    unittest.main()
