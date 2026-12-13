"""Regression scenarios for fixed scope, repairability and published summaries."""
import contextlib
import io
from unittest.mock import patch

from support import *
import git_support
import group_context
import review_flow as flow
import review_worklist
import test_release_inventory as inventory


class OutputTests(unittest.TestCase):
    def test_mask_secrets_in_prose_and_omit_configuration_values(self):
        for value in ('{"password":"SYNTHETIC"}', 'db_password=SYNTHETIC',
                      'Authorization: Basic SYNTHETIC', '"service-token": "SYNTHETIC"',
                      'Authorization: token SYNTHETIC', 'Authorization: ApiKey SYNTHETIC',
                      '{"apiToken":"SYNTHETIC"}', 'accessToken=SYNTHETIC',
                      '{"authorization":"Digest user=SYNTHETIC, key=SYNTHETIC"}'):
            self.assertNotIn("SYNTHETIC", release_report.redact(value))
            self.assertNotIn("SYNTHETIC", flow.coordination.safe_error(ValueError(value)))
        self.assertNotIn("SYNTHETIC", str(release_report.redact({"db_password": "SYNTHETIC"})))
        self.assertEqual("token_count=3", release_report.redact("token_count=3"))
        for path in ("settings.jsonc", "app.properties", "web.xml"):
            data = b'<configuration><add key="limit" value="SYNTHETIC"/></configuration>'
            self.assertNotIn("SYNTHETIC", str(release_report.preview_snapshot(data, path, 1, 1)))
        self.assertIn("excerpt", release_report.preview_snapshot(b"<doc>example</doc>", "docs.xml", 1, 1))

    def test_git_line_numbers_keep_unicode_separators(self):
        data = 'one\u2028two\vthree\rfour\f\r\nlast\n'.encode()
        self.assertEqual(['one\u2028two\vthree\rfour\f', 'last'],
                         [row['text'] for row in evidence.text_lines(data)])
        self.assertEqual(['2: last'], release_report.preview_snapshot(data, 'code.py', 2, 2)['excerpt'])
        self.assertEqual([], evidence.text_lines(b""))
        self.assertEqual(["", "a\r"], [r["text"] for r in evidence.text_lines(b"\na\r")])

    def test_explicit_workspace_never_falls_back_to_parent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spec = root / 'test.code-workspace'
            remote = {"uri": "vscode-remote://server/project"}
            for item in ({"uri": "file:////server/share"}, {"uri": "file:///%5Cserver/share"},
                         {"path": r"\\server\share"}):
                spec.write_text(json.dumps({"folders": [item]}), encoding="utf-8")
                with self.assertRaises(git_support.ReviewContextError):
                    git_support.workspace_roots(root, spec)
            for folders in ([], [remote], [None], [{"uri": "file://remote/share"}]):
                spec.write_text(json.dumps({"folders": folders}), encoding="utf-8")
                with self.assertRaises(git_support.ReviewContextError):
                    group_context.discover(root, spec)
            spec.write_text(json.dumps({"folders": [{"path": "."}, remote]}), encoding="utf-8")
            self.assertEqual(1, len(group_context.discover(root, spec)[1]))
            self.assertEqual([root], git_support.workspace_roots(root, None))


class RequestTests(RepoTest):
    start = inventory.ReleaseInventoryTests.start

    def test_wrong_path_then_v1_repair_and_warning(self):
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        path = save_draft(context, draft)
        path.write_text("{", encoding="utf-8")
        self.assertGreater(flow.status_summary(root, identifier)["diagnostic_errors"], 0)
        draft["dependency_coverage"][0]["evidence"] = [citation(manifest, "merge-preview", "src/servic.py")]
        save_draft(context, draft)
        response, code = flow.finish(root, identifier)
        self.assertEqual(3, code)
        self.assertTrue(response['context_retained'])
        risk = risk_item(manifest)
        del risk["expected"], risk["actual"]
        risk["evidence"][-1] = citation(manifest, "base", "schema.sql", 1)
        draft = dict(draft_for(manifest), report_layout="engineering-review/v1", code_risks=[risk])
        save_draft(context, draft)
        with patch.object(review_worklist, 'expected_coverage', wraps=review_worklist.expected_coverage) as calls:
            diagnostics = flow.check(root, identifier)
            self.assertEqual(1, calls.call_count)
        self.assertTrue(diagnostics["precheck_passed"], diagnostics)
        self.assertIn("baseline_relation", {warning["code"] for warning in diagnostics["warnings"]})
        self.assertFalse(flow.diagnostics(dict(draft, report_layout="engineering-review/v2"), manifest)["precheck_passed"])
        for field, value in (("expected", " "), ("actual", None)):
            invalid = dict(draft, code_risks=[{**risk, field: value}])
            save_draft(context, invalid)
            errors = flow.check(root, identifier)["errors"]
            self.assertIn("/code_risks/0/" + field, {e["pointer"] for e in errors})
            self.assertEqual(3, flow.finish(root, identifier)[1])
        save_draft(context, draft)
        self.assertEqual(0, flow.finish(root, identifier)[1])

    def test_scope_drift_without_extension_items_cannot_publish(self):
        root, identifier, context, manifest = self.start()
        for field in ("changed_files", "release_changes"):
            manifest[field] = [row for row in manifest[field] if row["path"] != "src/service.py"]
        draft = draft_for(manifest)
        for dep in draft["dependency_coverage"]:
            dep["evidence"] = [citation(manifest, "merge-preview", "src/settings.json")]
        save_draft(context, draft)
        flow.coordination.atomic(context / "manifest.json", manifest)
        for action in (flow.check, flow.finish):
            with self.assertRaisesRegex(ValueError, "scope"):
                action(root, identifier)
        self.assertFalse(list(self.repo.glob("review-reports/*.md")))

    def test_worklist_drift_stops_steps_and_cache_is_capture_scoped(self):
        with patch.object(git_support, "run_git", wraps=git_support.run_git) as calls:
            root, identifier, context, manifest = self.start()
        self.assertEqual(1, sum(call.args[1] == ["remote"] for call in calls.call_args_list))
        self.assertIsNone(git_support.CAPTURE_REMOTES.get())
        job, _ = flow.metadata(root, identifier)
        with self.assertRaisesRegex(ValueError, "scope"):
            flow.receipt_anchors({k: v for k, v in job.items() if k != "scope_digest"}, manifest)
        (context / "review-worklist.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "scope"):
            flow.step(root, identifier, [{"id": "s", "op": "read", "path": "src/service.py"}])

    def test_resource_search_warning_and_single_diff_index(self):
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        draft["config_changes"] = [config_item(context, manifest)]
        draft["config_changes"][0]["baseline_searches"] = [baseline_search(context, manifest, "OTHER_VARIABLE")]
        draft["code_risks"] = [risk_item(manifest)]
        save_draft(context, draft)
        diagnostics = flow.check(root, identifier)
        self.assertTrue(diagnostics["precheck_passed"], diagnostics)
        self.assertIn("search_relation", {row["code"] for row in diagnostics["warnings"]})
        with patch.object(review_worklist, "diff_roots", wraps=review_worklist.diff_roots) as calls:
            self.assertEqual(0, flow.finish(root, identifier)[1])
            self.assertEqual(1, calls.call_count)

    def test_large_outcome_is_readable_after_cleanup(self):
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        draft["chain_gaps"] = ["gap %03d " % n + "缺" * 60 for n in range(200)] + ["大" * 30000]
        save_draft(context, draft)

        def run(command, *args, expected=0):
            with contextlib.redirect_stdout(io.StringIO()) as stream:
                code = flow.main([command, "--runtime-root", str(root), "--request-id", identifier, *args])
            self.assertEqual(expected, code)
            self.assertLessEqual(len(stream.getvalue().encode("utf-8")), 24 * 1024)
            return json.loads(stream.getvalue())

        result = run("finish")
        self.assertFalse(context.exists())
        self.assertFalse(result["review_complete"])
        run("status")
        run("check", expected=3)
        stored = flow.job_path(root, identifier).read_bytes()
        page = run("status", "--summary")
        self.assertEqual(201, page["publication"]["review_outcome"]["gap_count"])
        fragments = []
        while True:
            fragments.append(page["outcome_json_chunk"])
            if not page.get("next_outcome_cursor"):
                break
            page = run("status", "--summary", "--outcome-cursor", page["next_outcome_cursor"])
        self.assertEqual(json.loads(stored)["review_outcome"], json.loads("".join(fragments)))
        self.assertEqual(stored, flow.job_path(root, identifier).read_bytes())
        with self.assertRaises(ValueError):
            flow.status_summary(root, identifier, outcome_cursor="invalid")
