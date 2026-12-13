"""Run the matrix transport with synthetic helper jobs, without a model or network."""
import base64
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_quality_matrix as runner

SOURCE = {"base_sha": "a"*40, "head_sha": "b"*40, "peers": {}}
META = {**SOURCE, "repositories": [{"id": "entry", "name": "orders-service"}]}
BODY = "# Fixed\n<!-- release-checklist:start -->\nManual\n<!-- release-checklist:end -->\n"


def footer(metadata):
    payload = base64.b64encode(json.dumps(metadata).encode()).decode()
    return "<!-- release-review-report:" + payload + " -->"


def write_job(workspace, runtime, identifier, attempts=0, **fields):
    directory = workspace / runtime / "jobs"
    directory.mkdir(parents=True, exist_ok=True)
    activity = dict(fetch_attempt_count=attempts, fetch_success_count=0, requested_ref_count=attempts, synced_ref_count=0)
    log = {"fetches": [dict(fetch_attempt_count=1, fetch_success_count=0) for _ in range(attempts)]}
    job = dict(request_id=identifier, network_activity=activity, network_log=log, **fields)
    (directory / (identifier + ".json")).write_text(json.dumps(job), encoding="utf-8")


class MatrixReceipts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rrm-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "output"
        self.footers = [footer(META)]
        self.earlier = 0
        self.broken = None
        self.match = True
        isolation = runner.quality_isolation
        for target, name, method in [
                (runner.create_quality_fixture, "create", self.fixture),
                (runner.create_quality_fixture, "source_identity", lambda fixture: SOURCE),
                (runner, "start_review_process", self.simulate),
                (isolation, "prepare_isolation", self.isolate),
                (isolation, "finish_isolation", lambda *args: args[-1])]:
            mock = patch.object(target, name, side_effect=method)
            mock.start()
            self.addCleanup(mock.stop)

    def fixture(self, path, case):
        ws = path / "workspace"
        project = ws / "orders-service"
        project.mkdir(parents=True)
        (path / "oracle.json").write_text('{"expected":{}}', encoding="utf-8")
        return dict(workspace=str(ws), project=str(project), source_identity=SOURCE)

    def isolate(self, executable, workspace, profile, skill):
        entries = [dict(name="release-reviewer", path=str(skill), enabled=True)]
        return {}, dict(schema="ReviewerSkillIsolation/v1", proven=True, config_sha256="f"*64,
                        expected_skill=str(skill), before=entries, after=entries)

    def simulate(self, arguments, workspace, env):
        path = workspace / "orders-service/review-reports/review.md"
        report = BODY + self.footers.pop(0)
        path.write_bytes(report.encode())
        checksum = hashlib.sha256(runner._static_report_body(report).encode()).hexdigest()
        write_job(workspace, ".rr", "1"*32, state="published", fixed_identity=SOURCE,
                  report_path=str(path if self.match else path.with_name("missing.md")),
                  report_static_sha256=checksum, context_dir=str(workspace / "removed"))
        write_job(workspace, ".release-review-runtime", "1"*32, self.earlier, state="failed")
        write_job(workspace, ".rr", "2"*32, state="cancelled")
        if self.broken is not None:
            (workspace / ".rr/jobs" / ("3"*32 + ".json")).write_text(self.broken, encoding="utf-8")
        process = Mock(returncode=0)
        process.communicate.return_value = (report.encode(), report.encode())
        return process

    def sample(self):
        return runner.run_sample(model="fixture", effort="high", condition="candidate", case="safe",
            run_number=1, scratch=self.root / "scratch", output=self.output, baseline_skill=None,
            candidate_skill=ROOT / "skills/release-reviewer", executable="synthetic", timeout=1)

    def test_failed_fetch_before_matching_local_report(self):
        self.earlier = 1
        row = self.sample()
        self.assertTrue(row["report_receipt_verified"])
        self.assertTrue(row["error"])
        self.assertEqual(1, row["network_activity"]["fetch_attempt_count"])
        self.assertFalse(runner.source_proven(row, BODY + footer(META)))

    def test_distinct_roots_and_cancelled_local_requests(self):
        row = self.sample()
        self.assertIsNone(row["error"])
        self.assertEqual(3, row["network_evidence"]["job_count"])
        self.assertTrue(runner.source_proven(row, BODY + footer(META)))

    def test_malformed_job_is_not_silently_ignored(self):
        self.broken = "{"
        self.assertTrue(self.sample()["error"])

    def test_unmatched_receipt_does_not_fall_back_to_a_different_job(self):
        self.match = False
        row = self.sample()
        self.assertTrue(row["error"])
        self.assertFalse(row["report_receipt_verified"])

    def test_rejected_peer_metadata_never_enters_saved_evidence(self):
        peer = {"name": "RAW-ONLY", "ref": "d"*40, "status": "captured"}
        self.footers = [footer({**META, "repositories": [*META["repositories"], peer], "repo": []})]
        row = self.sample()
        self.assertTrue(row["error"])
        self.assertIsNone(row["source_proof"]["reviewed"])
        self.assertNotIn("RAW-ONLY", json.dumps(row))

    def test_bad_metadata_isolated_between_two_valid_reports(self):
        bad = footer({**META, "repositories": ["orders-service"], "repo": "RAW-ONLY"})
        self.footers = [footer(META), bad, footer(META)]
        args = ["matrix", "--baseline-skill-dir", str(ROOT / "skills/release-reviewer"),
                "--case", "safe", "--condition", "candidate", "--model", next(iter(runner.MODELS)),
                "--output-dir", str(self.output), "--runs", "3", "--codex", "synthetic",
                "--scratch-dir", str(self.root / "scratch")]
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, runner.main())
        matrix = json.loads((self.output / "quality-matrix.json").read_bytes())
        self.assertTrue(matrix["complete"])
        self.assertFalse(matrix["acceptance_complete"])
        first, failed, last = matrix["samples"]
        self.assertIsNone(first["error"])
        self.assertIsNone(last["error"])
        self.assertTrue(failed["error"])
        self.assertFalse(failed["report_created"])
        for key in ("report_path", "report_sha256", "report_bytes", "semantic_score"):
            self.assertIsNone(failed[key])
        self.assertEqual(2, len(list((self.output / "reports").glob("*.md"))))
        for file in self.output.rglob("*"):
            if file.is_file():
                self.assertNotIn(bad.encode(), file.read_bytes())

    def test_single_strict_footer_and_typed_metadata(self):
        invalid = [footer(META)*2, "<!-- release-review-report:! -->", "<!-- release-review-report:/w== -->",
                   "<!-- release-review-report:eA== -->", footer([]), footer({**META, "repositories": None}),
                   footer({**META, "workspace_instructions": [1]}), footer({**META, "workspace_instructions": {}})]
        for marker in invalid:
            with self.subTest(marker=marker[:42]):
                self.assertIsNone(runner.reported_source(BODY + marker))
                with self.assertRaises(ValueError):
                    runner.redact_report_paths(BODY + marker)
