"""Manual smoke test for the helper benchmark; excluded from normal PR CI."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name("benchmark_review.py")
SPEC = importlib.util.spec_from_file_location("benchmark_review", SCRIPT)
benchmark = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = benchmark
SPEC.loader.exec_module(benchmark)


class BenchmarkSmokeTests(unittest.TestCase):
    def test_same_payload_smoke_produces_equivalent_evidence(self):
        skill = SCRIPT.parents[1] / "skills/release-reviewer"
        with tempfile.TemporaryDirectory(prefix="benchmark-smoke-") as temporary:
            output = Path(temporary) / "benchmark.json"
            code = benchmark.main(["--baseline-skill-dir", str(skill), "--runs", "1",
                                   "--scenario", "no-diff", "--output", str(output)])
            self.assertEqual(code, 0)
            result = json.loads(output.read_text(encoding="utf-8"))
        self.assertTrue(result["summary"]["success"])
        self.assertEqual(len(result["samples"]), 2)
        for sample in result["samples"]:
            self.assertEqual(sample["stages"]["capture"]["helper_commands"], 1)
            self.assertEqual(sample["stages"]["publish"]["helper_commands"], 1)
            self.assertGreater(sample["stages"]["validate"]["git_subprocesses"], -1)
            self.assertGreater(sample["stages"]["publish"]["artifact_bytes"], 0)
            self.assertGreaterEqual(sample["stages"]["publish"]["wall_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
