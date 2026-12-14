from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_session as benchmark


class SessionBenchmarkTests(unittest.TestCase):
    def test_compare_same_acknowledgement_work_outside_paging(self):
        skill = benchmark.ROOT / "skills/release-reviewer"
        for scenario in ("group", "repository", "no-change"):
            self.assertTrue(benchmark.use_auto(skill, scenario, "baseline"))
            self.assertTrue(benchmark.use_auto(skill, scenario, "candidate"))
        self.assertFalse(benchmark.use_auto(skill, "paging", "baseline"))
        self.assertTrue(benchmark.use_auto(skill, "paging", "candidate"))
        with self.assertRaises(ValueError):
            benchmark.use_auto(skill / "no-manifest", "group", "baseline")

    def test_cli_probe_for_pre_manifest_helper_is_cached_outside_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            skill = Path(folder)
            script = skill / "scripts/review_session.py"
            script.parent.mkdir()
            script.write_text('import json, sys\nassert sys.argv[1:3] == ["capabilities", "--workspace"]\n'
                              'print(json.dumps(dict(schema="ReviewCapabilities/v1", tool="release-reviewer", '
                              'features=dict(managed_paging=True))))\n', encoding="utf-8")
            with patch.object(benchmark.subprocess, "run", wraps=subprocess.run) as run:
                caps = benchmark.probe_helpers(skill, skill)
                self.assertEqual(1, run.call_count)
                self.assertEqual(30, run.call_args.kwargs["timeout"])
                self.assertEqual("cli", caps["baseline"]["method"])
                self.assertTrue(benchmark.use_auto(skill, "group", "baseline", caps))
                self.assertTrue(benchmark.use_auto(skill, "group", "candidate", caps))
                self.assertEqual(1, run.call_count)
            doc = {"schema": "ReviewCapabilities/v1", "tool": "release-reviewer",
                   "features": {"managed_paging": False}}
            file = skill / "release-capabilities.json"
            file.write_text(json.dumps(doc), encoding="utf-8")
            with patch.object(benchmark.subprocess, "run", side_effect=AssertionError):
                caps = benchmark.probe_helpers(skill, benchmark.ROOT / "skills/release-reviewer")
                for variant in caps:
                    self.assertFalse(benchmark.use_auto(skill, "group", variant, caps))
                with self.assertRaises(ValueError):
                    benchmark.use_auto(skill, "paging", "candidate", benchmark.probe_helpers(skill, skill))
                file.write_text("{}", encoding="utf-8")
                with self.assertRaises(ValueError):
                    benchmark.probe_helpers(skill, skill)

    def test_probe_errors_never_select_legacy_mode(self):
        good = dict(schema="ReviewCapabilities/v1", tool="release-reviewer", features=dict(managed_paging=True))
        with tempfile.TemporaryDirectory() as folder:
            for doc, code in [(None, 0), (dict(good, schema="other"), 0), (dict(good, tool="other"), 0),
                              (dict(good, features={}), 0), (dict(good, features=dict(managed_paging=1)), 0),
                              (good, 1)]:
                result = subprocess.CompletedProcess([], code, json.dumps(doc) if doc else "invalid", "")
                with patch.object(benchmark.subprocess, "run", return_value=result), self.assertRaises(ValueError):
                    benchmark.probe_helpers(folder, folder)
            with patch.object(benchmark.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 30)):
                with self.assertRaises(ValueError):
                    benchmark.probe_helpers(folder, folder)

    def test_identical_evidence_does_not_excuse_skipped_group_views_or_confirmations(self):
        workload = dict(auto=True, reads=48, searches=3, view_calls=4, confirmation_calls=2,
                        managed_rounds=2, acknowledged=51, helper_calls=11)
        samples = [dict(evidence_digest="same", variant=v, workload=workload) for v in ("baseline", "candidate")]
        self.assertTrue(benchmark.workload_equivalent("group", samples))
        for key in workload:
            changed = dict(samples[1], workload={**workload, key: 0})
            self.assertFalse(benchmark.workload_equivalent("group", [samples[0], changed]), key)
        missing = dict(workload, managed_rounds=0, confirmation_calls=0, view_calls=0)
        self.assertFalse(benchmark.workload_equivalent("group", [dict(s, workload=missing) for s in samples]))

    def test_helper_regression_gate_allows_at_most_five_percent(self):
        for scenario in ("repository", "group", "no-change"):
            with self.subTest(scenario=scenario):
                self.assertEqual(1.05, benchmark.helper_target_ratio(scenario))

    def test_unknown_scenario_has_no_implicit_performance_gate(self):
        with self.assertRaisesRegex(ValueError, "unknown benchmark scenario"):
            benchmark.helper_target_ratio("large")

    def test_results_must_be_written_outside_measured_payloads(self):
        root = Path.cwd() / ".benchmark-path-test"
        baseline, candidate = root / "baseline", root / "candidate"
        output = root / "results.json"
        self.assertEqual(output.resolve(), benchmark.validate_output_path(output, (baseline, candidate)))
        with self.assertRaisesRegex(ValueError, "outside the baseline and candidate"):
            benchmark.validate_output_path(baseline / "results.json", (baseline, candidate))


if __name__ == "__main__":
    unittest.main()
