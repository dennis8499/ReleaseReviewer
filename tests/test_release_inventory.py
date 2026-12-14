"""Test the inventory through the same frozen request used by the skill."""
import copy

from support import *
import review_flow as flow


class ReleaseInventoryTests(RepoTest):
    def start(self):
        started = flow.start(flow.parser().parse_args([
            "start", "--runtime-root", str(self.root / "runtime"), "--workspace", str(self.repo),
            "--project", str(self.repo), "--base", "main", "--head", "feature"]))
        self.assertEqual("ready", started["state"], started)
        context = Path(started["context_dir"])
        self.contexts.append(context)
        return Path(started["runtime_root"]), started["request_id"], context, evidence.load_manifest(context, full=False)

    def additions(self, context, manifest):
        source = release_report.final_version(manifest)[0]

        def item(identifier, kind, name, path, query):
            return {"id": identifier, "kind": kind, "name": name, "introduction": "resource-definition",
                    **diff_anchor(manifest, path), "description": "正式新增定義。",
                    "baseline_reason": "入口 base 沒有相同定義。",
                    "baseline_searches": [baseline_search(context, manifest, query)],
                    "recommendation": "核對目標環境的上版作業。",
                    "evidence": [citation(manifest, source, path, 1)]}

        api = item("A-001", "api", "POST /v1/settlements", "src/routes.py", "/v1/settlements")
        config = item("C-001", "config-file", "deploy/settlement.json", "deploy/settlement.json", "settlement_enabled")
        config.update(definition_status="defined", definition_evidence=config["evidence"])
        table = item("D-001", "table", "BillingDb.dbo.Settlement", "deploy/001.sql", "Settlement")
        table.update(connection="billing", resolution="identified")
        return api, config, table

    def commit_definitions(self):
        git(self.repo, "switch", "-C", "feature", "main")
        write(self.repo, "src/routes.py", 'ROUTES = {("POST", "/v1/settlements"): "settle"}\n')
        write(self.repo, "deploy/settlement.json", '{"settlement_enabled": false}\n')
        write(self.repo, "deploy/001.sql", "CREATE TABLE BillingDb.dbo.Settlement (id INT PRIMARY KEY);\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "register the new production definitions")

    def test_new_production_api_config_and_table_publish_pending_checks(self):
        self.commit_definitions()
        root, identifier, context, manifest = self.start()
        seeded = flow.coordination.read_json(context / "review-result-draft.json")
        self.assertEqual([], seeded["api_changes"])
        self.assertEqual("not-reviewed", seeded["dependency_coverage"][-1]["status"])
        api, config, table = self.additions(context, manifest)
        draft = draft_for(manifest)
        draft["report_layout"] = "engineering-review/v2"
        draft["config_changes"], draft["db_changes"] = [config], [table]
        save_draft(context, draft)
        updates = context / "inventory-update.json"
        flow.coordination.atomic(updates, {"schema": "ReleaseReviewUpdates/v1", "request_id": identifier,
            "expected_revision": 0, "update_id": "record-api", "draft_updates": [
                {"pointer": "/api_changes", "value": [api]}]})
        progress = flow.step(root, identifier, [], updates_file=updates)
        self.assertEqual(1, progress["draft_update"]["revision"])
        self.assertTrue(flow.check(root, identifier)["precheck_passed"])
        published, code = flow.finish(root, identifier)
        self.assertEqual(0, code, published)
        self.assertTrue(published["review_complete"])
        report = Path(published["report_path"])
        body = report.read_text(encoding="utf-8")
        self.assertIn("已確認阻擋｜共 0 項", body)
        self.assertIn("待核對上版條件", body)
        self.assertIn("A-001｜POST /v1/settlements", body)
        self.assertIn("C-001｜deploy/settlement.json", body)
        self.assertIn("D-001｜BillingDb.dbo.Settlement", body)
        for anchor in ("A-001", "C-001", "D-001"):
            self.assertEqual(1, body.count(f'<a id="{anchor}"></a>'))
        self.assertLess(body.index("#### [D-001"), body.index("#### [A-001"))
        self.assertRegex(body, r"(?m)^\| <a id=\"K-007\"></a>K-007 \| .*API.* \| 待確認 \|")
        edited = body.replace("| 待確認 | | | | |", "| 已確認 | 維運 | 2026-12-04 | smoke | |", 1)
        report.write_text(edited, encoding="utf-8", newline="\n")
        expected_report = report.read_bytes()
        self.assertEqual(published["report_path"], flow.finish(root, identifier)[0]["report_path"])
        self.assertEqual(expected_report, report.read_bytes())

    def test_missing_api_coverage_is_repairable(self):
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        coverage = draft["dependency_coverage"].pop()
        self.assertEqual("api", coverage["kind"])
        draft.pop("api_changes")
        save_draft(context, draft)
        check = flow.check(root, identifier)
        self.assertFalse(check["precheck_passed"])
        self.assertIn("/api_changes", [error["pointer"] for error in check["errors"]])
        self.assertIn("missing_dependency", [error["code"] for error in check["errors"]])
        draft["api_changes"] = []
        save_draft(context, draft)
        with self.assertRaisesRegex(release_report.DraftValidationError, "缺少 API 覆蓋"):
            release_report.validate_result(draft, manifest, context)
        failed, code = flow.finish(root, identifier)
        self.assertEqual(3, code, failed)
        self.assertTrue(context.is_dir())
        draft["dependency_coverage"].append(coverage)
        save_draft(context, draft)
        published, code = flow.finish(root, identifier)
        self.assertEqual(0, code, published)
        self.assertTrue(published["review_complete"])

    def test_missing_api_review_marks_new_session_incomplete(self):
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        api = next(item for item in draft["dependency_coverage"] if item["kind"] == "api")
        api.update(status="not-reviewed", reason="尚未核對路由註冊。", evidence=[])
        save_draft(context, draft)
        self.assertEqual(["api"], flow.check(root, identifier)["remaining"]["dependencies"])
        published, code = flow.finish(root, identifier)
        self.assertEqual(0, code, published)
        self.assertFalse(published["review_complete"])
        self.assertEqual(["api"], flow.check(root, identifier)["remaining"]["dependencies"])

    def test_api_inventory_policy_cannot_be_removed_from_a_request(self):
        root, identifier, context, manifest = self.start()
        path = context / "manifest.json"
        policy = manifest.pop("release_inventory_policy")
        self.assertEqual("release-additions/v1", policy)
        flow.coordination.atomic(path, {**manifest, "release_inventory_policy": "unexpected"})
        with self.assertRaisesRegex(ValueError, "Release inventory policy"):
            flow.check(root, identifier)
        flow.coordination.atomic(path, manifest)
        with self.assertRaisesRegex(ValueError, "Release inventory policy"):
            flow.finish(root, identifier)
        self.assertFalse(context.exists())

    def test_legacy_v3_session_finishes_with_its_original_seven_categories(self):
        root, identifier, context, manifest = self.start()
        manifest.pop("release_inventory_policy", None)
        manifest.pop("scope_policy", None)
        manifest.pop("line_policy", None)
        flow.coordination.atomic(context / "manifest.json", manifest)
        job_file = flow.job_path(root, identifier)
        job = flow.coordination.read_json(job_file)
        job.pop("release_inventory_policy", None)
        job.pop("scope_digest", None)
        flow.coordination.atomic(job_file, job)
        draft = draft_for(manifest)
        draft["report_layout"] = "engineering-review/v2"
        self.assertNotIn("api_changes", draft)
        self.assertEqual(7, len(draft["dependency_coverage"]))
        save_draft(context, draft)
        self.assertTrue(flow.check(root, identifier)["precheck_passed"])
        published, code = flow.finish(root, identifier)
        self.assertEqual(0, code, published)
        self.assertTrue(published["review_complete"])
        self.assertIn("新增 API／設定檔／資料表 | 未評估 / 0 / 0",
                      Path(published["report_path"]).read_text(encoding="utf-8"))
        self.assertNotIn("新 API", Path(published["report_path"]).read_text(encoding="utf-8"))

    def test_duplicate_api_identity_is_rejected(self):
        self.commit_definitions()
        root, identifier, context, manifest = self.start()
        api, _, _ = self.additions(context, manifest)
        duplicate = {**copy.deepcopy(api), "id": "A-002"}
        draft = draft_for(manifest)
        draft["api_changes"] = [api, duplicate]
        save_draft(context, draft)
        failed, code = flow.finish(root, identifier)
        self.assertEqual(3, code, failed)
        self.assertIn("不應重複列出", str(failed["errors"]))
        self.assertTrue(context.is_dir())
        self.assertFalse(list((self.repo / "review-reports").glob("*.md")))

    def test_new_definitions_require_clean_merge_preview(self):
        self.commit_definitions()
        git(self.repo, "switch", "main")
        write(self.repo, "src/routes.py", 'ROUTES = {("GET", "/v1/status"): "status"}\n')
        git(self.repo, "add", "src/routes.py")
        git(self.repo, "commit", "-m", "different route registry")
        git(self.repo, "switch", "feature")
        root, identifier, context, manifest = self.start()
        self.assertEqual("conflicts", manifest["merge_preview"]["status"])
        api, config, table = self.additions(context, manifest)
        draft = draft_for(manifest)
        draft["api_changes"], draft["config_changes"], draft["db_changes"] = [api], [config], [table]
        save_draft(context, draft)
        expected_pointers = {"/api_changes/0/evidence", "/config_changes/0/evidence", "/db_changes/0/evidence"}
        errors = flow.check(root, identifier)["errors"]
        self.assertEqual(expected_pointers,
                         {item["pointer"] for item in errors if item["code"] == "definition_preview"})
        with self.assertRaisesRegex(release_report.DraftValidationError, "乾淨合併預覽"):
            release_report.validate_result(draft, manifest, context)
        failed, code = flow.finish(root, identifier)
        self.assertEqual(3, code, failed)
        self.assertEqual(expected_pointers,
                         {item["pointer"] for item in failed["errors"] if item["code"] == "definition_preview"})
        for field in ("api_changes", "config_changes", "db_changes"):
            draft[field] = []
        save_draft(context, draft)
        published, code = flow.finish(root, identifier)
        self.assertEqual(0, code, published)
        self.assertFalse(published["review_complete"])
        self.assertEqual("blocked", published["review_outcome"]["release_assessment"])
