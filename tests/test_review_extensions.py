"""Review hints, scoped deployment checks, pinned joint releases and publication history."""
import base64
import hashlib
from support import *
import release_candidates
import resource_rules
import review_flow as flow
import review_history
import rollout_review
import test_group_resources as group
import test_release_inventory as inventory


class RuleTests(unittest.TestCase):
    def test_minified_registry_requires_a_method_after_routes(self):
        prefix = b'{"routes":[]},' * 2000
        changes = [{"path": "registry.js", "status": "A"}]
        header = [b"diff --git a/registry.js b/registry.js", b"+++ b/registry.js", b"@@ -0,0 +1 @@"]
        for line, expected in [(prefix, []), (b'GET ' + prefix, []), (prefix + b'"pAtCh"', ["route"]),
                               (b'@app.post("/p")', ["route"]), (b'[Route("/x")]', ["route"])]:
            rows = release_candidates.scan(changes, header + [b"+" + line])
            self.assertEqual(expected, [r["rule"] for r in rows])

    def test_overview_distinguishes_legacy_pending_inapplicable_and_reviewed_api(self):
        result = dict(coverage=[], supporting_coverage=[], config_changes=[], db_changes=[])
        for status, n, label in [(None, 0, "未評估"), ("not-reviewed", 0, "待查"),
                                 ("not-reviewed", 2, "待查，已列出 2 項"),
                                 ("not-applicable", 0, "不適用"), ("reviewed", 0, "0"), ("reviewed", 2, "2")]:
            with self.subTest(status=status, count=n):
                result["dependency_coverage"] = [{"kind": "api", "status": status}] if status else []
                if status:
                    result["api_changes"] = [{}] * n
                self.assertIn(f"| 新增 API／設定檔／資料表 | {label} / 0 / 0 |", release_report.overview(result))

    def test_only_shared_network_and_transport_are_consolidated(self):
        scope = {"target": "billing-prod", "service_identity": "app"}
        rows = [{"id": f"D-{i:03}", "kind": "table", "resolution": "identified", "name": f"dbo.T{i}",
                 "connection": "billing", "deployment_scope": scope} for i in range(1, 21)]
        result = {"db_changes": rows}
        resource_rules.attach_checklist(result)
        self.assertEqual(62, len(result["checklist"]))
        shared = [r for r in result["checklist"] if "dependency_ids" in r]
        self.assertEqual(2, len(shared))
        for row in rows:
            self.assertEqual(5, len(row["checklist_ids"]))
            for check in shared:
                self.assertIn(row["id"], check["dependency_ids"])
                self.assertIn(check["id"], row["checklist_ids"])
        for change in ({"connection": "other"}, {"deployment_scope": dict(scope, target="dr")},
                       {"deployment_scope": dict(scope, service_identity="worker")},
                       {"deployment_scope": dict(scope, service_identity="未知")}, {"resolution": "unknown"}):
            pair = [dict(rows[0], **change), rows[1]]
            self.assertEqual(10, len(resource_rules.build_checklist({"db_changes": pair})))
        for row in rows:
            row.pop("deployment_scope")
        self.assertEqual(100, len(resource_rules.build_checklist(result)))

    def test_candidates_are_locations_without_values_and_ignore_deleted_lines(self):
        patch = b"""diff --git a/src/app.cs b/src/app.cs
--- a/src/app.cs
+++ b/src/app.cs
@@ -12,2 +12,8 @@
-DROP TABLE previous
+// CREATE TABLE ignored
+app.MapPost("/v1/invoices", handler)
+configuration["hidden_value"]
+ALTER TABLE items DROP COLUMN legacy
+KafkaProducer.Send()
+RedisConnect()
+services.AddHostedService<Task>()
+new HttpClient()
"""
        rows = release_candidates.scan([{"path": "src/app.cs", "status": "M"}], patch.splitlines())
        self.assertEqual(["route", "binding", "compatibility", "event", "cache", "job", "client"],
                         [r["rule"] for r in rows])
        self.assertEqual(13, rows[0]["line"])
        self.assertNotIn("hidden_value", str(rows))
        self.assertNotIn("invoices", str(rows))

    def test_reachable_pairs_include_reverse_order_and_defaults(self):
        plan = {"current": "old", "planned": "new", "deploy_first": "entry", "rollback_first": "peer"}
        manifest = {"repositories": [{"id": "p", "status": "captured", "ref": "new", "rollout": plan}],
                    "base_sha": "base", "merge_preview": {"status": "clean", "tree_sha": "preview"}}
        def refs():
            return {(r["entry_ref"], r["peer_ref"]) for r in rollout_review.required(manifest)}
        self.assertEqual({("base", "old"), ("preview", "old"), ("preview", "new")}, refs())
        plan["rollback_first"] = "entry"
        self.assertEqual(4, len(refs()))
        plan.update(deploy_first="peer", rollback_first="none")
        self.assertEqual({("base", "old"), ("base", "new"), ("preview", "new")}, refs())
        item = {"path": ".", "ref": "recorded-head"}
        rollout_review.pin(item, {})
        self.assertEqual("recorded-head", item["rollout"]["current"])
        self.assertEqual("recorded-head", item["rollout"]["planned"])
        with self.assertRaises(ValueError):
            rollout_review.pin(item, {"current": None})

    def test_required_routes_change_only_the_api_overview_once(self):
        api = {"kind": "api", "status": "reviewed"}
        result = dict(coverage=[], supporting_coverage=[], config_changes=[], db_changes=[],
                      dependency_coverage=[api, {"kind": "db", "status": "reviewed"}])
        for kind, status, n, count, label in [
                ("api", "not-reviewed", 0, 1, "待查"), ("api", "not-reviewed", 2, 1, "待查，已列出 2 項"),
                ("api", "untriaged", 0, 2, "0"), ("api", "existing", 1, 2, "1"),
                ("db", "not-reviewed", 0, 2, "0")]:
            with self.subTest(kind=kind, status=status, count=n):
                result["api_changes"] = [{}] * n
                result["candidate_reviews"] = [dict(kind=kind, status=status, id=str(i)) for i in range(2)]
                lines = release_report.overview(result)
                self.assertIn(f"| 新增 API／設定檔／資料表 | {label} / 0 / 0 |", lines)
                self.assertIn(f"| 部署依賴分類已核對（含不適用） | {count} / 2 |", lines)
                self.assertEqual("reviewed", api["status"])

    def test_tracking_requires_a_cited_side_of_a_selected_change(self):
        before, after = dict(source="base", ref="a" * 40), dict(source="merge-preview", ref="b" * 40)
        roots = [dict(id="rename", status="R100", old_path="old", path="new", before=before, after=after),
                 dict(id="delete", status="D", path="removed", before=before, after=after),
                 dict(id="add", status="A", path="added", before=before, after=after)]
        manifest = dict(repo=".", risk_causality_policy="diff-causality/v1", diff_roots=roots)
        for selected, path, side, valid in [
                ("rename", "old", before, True), ("rename", "new", after, True),
                ("rename", "old", after, False), ("rename", "new", before, False),
                ("delete", "removed", before, True), ("delete", "removed", after, False),
                ("add", "added", after, True), ("add", "added", before, False),
                ("rename", "added", after, False), ("rename", "context", after, False)]:
            with self.subTest(root=selected, path=path, source=side["source"]):
                evidence_rows = [dict(repo="entry", path=path, **side)]
                risk = dict(id="R-001", title="test", tracking=dict(kind="bug", path=path, symbol="f"),
                            diff_roots=[selected], evidence=evidence_rows)
                errors = []
                row, = review_history.index(manifest, [risk], lambda code, ptr, msg: errors.append((code, ptr)))
                self.assertEqual([] if valid else [("tracking_path", "/code_risks/0/tracking/path")], errors)
                self.assertEqual(valid, bool(row["key"]))

    def test_receipt_distinguishes_missing_index_from_legacy_or_empty(self):
        job = dict(state="published", inputs={"project": "."}, request_id="prior", report_static_sha256="hash")
        def previous(outcome, **receipt):
            data = evidence.canonical(dict(review_complete=True, **receipt))
            body = "<!-- release-review-report:" + base64.b64encode(data).decode() + " -->\n"
            return review_history.previous(dict(job, review_outcome=outcome), Path("."), body)
        legacy = dict(review_complete=True)
        empty = dict(legacy, risk_index=[])
        digest = review_history.index_digest([])
        self.assertFalse(previous(legacy)["available"])
        self.assertTrue(previous(empty, risk_index_sha256=digest)["available"])
        for outcome in (legacy, dict(legacy, risk_index=None), dict(legacy, risk_index={}),
                        dict(empty, review_complete=False), None):
            with self.subTest(outcome=outcome), self.assertRaisesRegex(ValueError, "索引"):
                previous(outcome, risk_index_sha256=digest)
        with self.assertRaisesRegex(ValueError, "索引"):
            previous(empty)
        with self.assertRaisesRegex(ValueError, "索引"):
            previous(legacy, risk_index_sha256=None)

    def test_history_never_implies_fix_from_absence_or_new_from_legacy(self):
        risk = {"id": "R-002", "title": "renamed", "tracking": {"kind": "runtime", "path": "a", "symbol": "init"},
                "evidence": [{"repo": "entry", "path": "a"}]}
        prior = {"risks": [], "complete": True, "available": False}
        manifest = {"repo": ".", "previous_review": prior, "merge_preview": {}}
        def compare(risks, rows=None):
            return review_history.compare(manifest, {"history_reviews": rows or []}, risks,
                                          lambda items, at: items, lambda *e: self.fail(str(e)))
        index, rows = compare([risk])
        self.assertEqual("unconfirmed", rows[0]["status"])
        prior["available"] = True
        self.assertEqual("new", compare([risk])[1][0]["status"])
        prior["risks"] = [dict(index[0], id="R-001", title="old")]
        self.assertEqual("persistent", compare([risk])[1][0]["status"])
        self.assertEqual("unconfirmed", compare([])[1][0]["status"])
        decision = {"previous_id": "R-001", "status": "out-of-scope", "reason": "Not part of this change."}
        self.assertEqual("out-of-scope", compare([], [decision])[1][0]["status"])

    def test_redacted_paths_bind_fixes_to_one_exact_path_or_rename(self):
        path, other = "src/Bearer Handler.cs", "src/Bearer Other.cs"
        original = {"id": "R-001", "title": "risk", "tracking": {"path": path, "symbol": "f", "kind": "k"},
                    "evidence": [{"repo": "entry", "path": path}]}
        old = review_history.index({"repo": "."}, [original], lambda *e: self.fail(str(e)))[0]
        self.assertNotIn(path, json.dumps(old))
        self.assertEqual(hashlib.sha256(path.encode("utf-8")).hexdigest(), old["path_sha256"])
        self.assertEqual(old["tracking"]["path"], review_history.redact(other))
        manifest = {"merge_preview": {"status": "clean", "tree_sha": "tree"},
                    "previous_review": {"available": True, "complete": True, "risks": [old]}}
        proof = {"repo": "entry", "source": "merge-preview", "ref": "tree", "line_start": 1, "line_end": 2}
        draft = {"history_reviews": [{"previous_id": "R-001", "status": "fixed", "reason": "new guard",
                                      "evidence": [proof]}]}
        def errors_for(cited, changes):
            proof["path"] = cited
            manifest["release_changes"] = changes
            errors = []
            review_history.compare(manifest, draft, [], lambda items, at: items, lambda code, *args: errors.append(code))
            return errors
        self.assertEqual([], errors_for(path, []))
        self.assertEqual(["history_proof"], errors_for(other, []))
        rename = {"old_path": path, "path": "src/new.cs", "status": "R095"}
        self.assertEqual([], errors_for(rename["path"], [rename]))
        for invalid in (dict(rename, status="C100"), dict(rename, old_path=other)):
            self.assertEqual(["history_proof"], errors_for(rename["path"], [invalid]))
        old.pop("path_sha256")
        self.assertEqual(["history_proof"], errors_for(old["tracking"]["path"], []))

    def test_fix_proof_may_follow_a_rename_but_not_a_copy(self):
        prior = {"id": "R-001", "key": "old", "title": "risk", "tracking": {"path": "a.py"}}
        change = {"old_path": "a.py", "path": "b.py", "status": "C100"}
        manifest = {"merge_preview": {"status": "clean", "tree_sha": "tree"}, "release_changes": [change],
                    "previous_review": {"available": True, "complete": True, "risks": [prior]}}
        proof = {"repo": "entry", "source": "merge-preview", "ref": "tree",
                 "path": "b.py", "line_start": 10, "line_end": 12}
        draft = {"history_reviews": [{"previous_id": "R-001", "status": "fixed", "reason": "guard",
                                      "evidence": [proof]}]}
        for status in ("C100", "R100"):
            change["status"] = status
            errors = []
            review_history.compare(manifest, draft, [], lambda items, at: items, lambda code, *args: errors.append(code))
            self.assertEqual(["history_proof"] if status == "C100" else [], errors)


class ExtensionTests(RepoTest):
    start = inventory.ReleaseInventoryTests.start

    def test_git_display_settings_do_not_shift_or_hide_candidate_lines(self):
        git(self.repo, "switch", "main")
        path = "src/routes.py"
        before = "import os\n\n# endpoints\n"
        write(self.repo, path, before)
        git(self.repo, "add", path)
        git(self.repo, "commit", "-m", "base includes blank context")
        git(self.repo, "switch", "-C", "feature", "main")
        write(self.repo, path, before + 'app.get("/health")\n')
        git(self.repo, "commit", "-am", "add endpoint")
        expected_patch = None
        for blank, color, noprefix in [("false", "never", "false"), ("true", "never", "false"),
                                        ("false", "always", "false"), ("true", "always", "true")]:
            with self.subTest(blank=blank, color=color, noprefix=noprefix):
                for option, value in (("diff.suppressBlankEmpty", blank), ("color.diff", color),
                                      ("diff.noprefix", noprefix)):
                    git(self.repo, "config", option, value)
                ctx, manifest = self.capture()
                captured = (ctx / "release.patch").read_bytes()
                rows = manifest.get("release_candidates", [])
                self.assertEqual([(path, 4, "route")], [(r["path"], r["line"], r["rule"]) for r in rows])
                if expected_patch is None:
                    expected_patch = captured
                self.assertEqual(expected_patch, captured)
                self.assertEqual(color, git(self.repo, "config", "--get", "color.diff"))
                self.assertEqual(blank, git(self.repo, "config", "--get", "diff.suppressBlankEmpty"))

    def test_distinct_deployments_of_one_table_keep_separate_checks(self):
        root, key, ctx, m = self.start()
        table = dict(db_item(ctx, m), connection="  billing  ")
        draft = dict(draft_for(m), report_layout="engineering-review/v2")
        draft["db_changes"] = [dict(table, id=f"D-{i:03}", deployment_scope={
            "target": "billing-production", "service_identity": service})
            for i, service in enumerate(("api-node", "event-worker"), 1)]
        save_draft(ctx, draft)
        self.assertTrue(flow.check(root, key)["precheck_passed"])
        result, code = flow.finish(root, key)
        self.assertEqual(0, code, result)
        self.assertEqual(10, result["review_outcome"]["pending_count"])
        body = release_report.static_body(Path(result["report_path"]).read_text(encoding="utf-8"))
        self.assertIn("api-node", body)
        self.assertIn("event-worker", body)

    def test_classification_is_advisory_until_marked_necessary(self):
        inventory.ReleaseInventoryTests.commit_definitions(self)
        git(self.repo, "config", "diff.noprefix", "true")
        write(self.repo, "b/src/routes.py", 'app.MapGet("/health", ready)\n')
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "similar path")
        root, key, ctx, manifest = self.start()
        candidates = flow.coordination.read_json(ctx / "review-worklist.json")["release_candidates"]
        self.assertEqual({"route", "config-file", "table"}, {row["rule"] for row in candidates})
        self.assertEqual({"src/routes.py", "b/src/routes.py"},
                         {r["path"] for r in candidates if r["rule"] == "route"})
        draft = dict(draft_for(manifest), report_layout="engineering-review/v2")
        self.assertTrue(release_report.validate_result(draft, manifest, ctx)["review_complete"])
        draft["candidate_reviews"] = [{"id": c["id"], "status": "not-reviewed", "reason": "需要追查"}
                                      for c in candidates if c["kind"] == "api"]
        save_draft(ctx, draft)
        self.assertTrue(flow.check(root, key)["precheck_passed"])
        result, code = flow.finish(root, key)
        self.assertEqual((0, False), (code, result["review_complete"]))
        self.assertIn("需要追查", str(result["gaps"]))
        body = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("尚未分類", body)
        self.assertIn("變更路徑已審查", body)
        self.assertIn("| 新增 API／設定檔／資料表 | 待查 / 0 / 0 |", body)
        self.assertIn("| 部署依賴分類已核對（含不適用） | 7 / 8 |", body)
        self.assertEqual(0, result["review_outcome"]["pending_count"])

    def test_rollout_resolves_only_exact_local_or_remote_tracking_refs(self):
        head, base = git(self.repo, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "main")
        self.assertNotEqual(head, base)
        for name, ref in (("release", "refs/heads/release"), ("refs/remotes/origin/plan", "refs/remotes/origin/plan")):
            with self.subTest(ref=ref):
                git(self.repo, "tag", ref, head)
                with self.assertRaises(ValueError):
                    rollout_review._resolve(self.repo, name, head)
                git(self.repo, "update-ref", ref, base)
                self.assertEqual(base, rollout_review._resolve(self.repo, name, head))
                self.assertEqual(base, rollout_review._resolve(self.repo, ref, head))
        for name in ("HEAD", None, head):
            self.assertEqual(head, rollout_review._resolve(self.repo, name, head))
        for name in ("refs/tags/refs/heads/release", "main~1", git(self.repo, "rev-parse", "HEAD^{tree}")):
            with self.assertRaises(ValueError):
                rollout_review._resolve(self.repo, name, head)

    def test_tracking_cannot_use_unrelated_context_in_check_or_finish(self):
        root, key, ctx, m = self.start()
        risk = dict(risk_item(m), tracking=dict(kind="division", path="src/existing.py", symbol="average"))
        risk["evidence"].append(citation(m, "merge-preview", "src/existing.py", 1))
        draft = dict(draft_for(m), report_layout="engineering-review/v2", code_risks=[risk])
        save_draft(ctx, draft)
        checked = flow.check(root, key)
        self.assertIn("/code_risks/0/tracking/path", [e["pointer"] for e in checked["errors"]])
        self.assertEqual(0, checked["git_commands"])
        failed, code = flow.finish(root, key)
        self.assertEqual((3, True), (code, failed["context_retained"]))
        risk["tracking"]["path"] = "src/service.py"
        save_draft(ctx, draft)
        self.assertTrue(flow.check(root, key)["precheck_passed"])
        self.assertEqual(0, flow.finish(root, key)[1])

    def test_rollout_versions_are_frozen_and_checked_on_both_sides(self):
        peer = init_repo(self.root, "consumer")
        for branch, value in (("main", "old"), ("plan", "new")):
            if branch != "main":
                git(peer, "switch", "-c", branch)
            write(peer, "src/service.py", f'VERSION = "{value}"\n')
            git(peer, "add", ".")
            git(peer, "commit", "-m", branch)
        hints = {"repositories": [{"path": str(peer), "rollout": {
            "current": "main", "planned": "plan", "deploy_first": "entry", "rollback_first": "peer"}}]}
        self.peers = {"consumer": peer}
        ctx, m = group.GroupTests.group_capture(self, hints)
        repo = m["repositories"][1]
        pairs = flow.coordination.read_json(ctx / "review-worklist.json")["rollout_pairs"]
        self.assertEqual(3, len(pairs))
        git(peer, "branch", "-f", "main", "plan")
        self.assertIn(b"old", evidence.read_blob(m, ctx, "supporting-current", "src/service.py", repo=repo["id"]))
        self.assertIn(b"new", evidence.read_blob(m, ctx, "supporting", "src/service.py", repo=repo["id"]))
        checks = []
        for pair in pairs:
            left = citation(m, pair["entry_source"], "src/service.py", 1)
            right = {"repo": repo["id"], "ref": pair["peer_ref"], "source": pair["peer_source"],
                     "path": "src/service.py", "line_start": 1, "line_end": 1}
            checks.append({"id": pair["id"], "status": "compatible", "reason": "已核對欄位", "evidence": [left, right]})
        draft = dict(draft_for(m), rollout_checks=checks, report_layout="engineering-review/v2")
        search = evidence.record_search(ctx, evidence.search(m, ctx, "supporting", "VERSION", repo=repo["id"]))
        draft["supporting_coverage"] = [{"repo": repo["id"], "status": "unrelated", "searches": [search],
                                         "reason": "僅有獨立版本常數", "evidence": [right]}]
        result = release_report.validate_result(draft, m, ctx)
        self.assertTrue(result["review_complete"])
        self.assertIn("聯合上版", release_report.render_markdown(result))
        checks[0]["evidence"].pop()
        with self.assertRaisesRegex(release_report.DraftValidationError, "兩端"):
            release_report.validate_result(draft, m, ctx)
        checks[0].update(status="not-reviewed", evidence=[])
        self.assertFalse(release_report.validate_result(draft, m, ctx)["review_complete"])
        with self.assertRaises(ValueError):
            rollout_review.pin(dict(repo), {"planned": "missing-plan"})

    def test_prior_receipt_and_final_line_proof_are_required_for_a_fix(self):
        root, key, ctx, m = self.start()
        risk = dict(risk_item(m), tracking={"kind": "division-by-zero", "path": "src/service.py", "symbol": "average"})
        save_draft(ctx, dict(draft_for(m), report_layout="engineering-review/v2", code_risks=[risk]))
        prior, code = flow.finish(root, key)
        self.assertEqual(0, code, prior)
        previous_body = Path(prior["report_path"]).read_bytes()
        job = flow.metadata(root, key)[0]
        altered = flow.metadata(root, key)[0]
        altered["review_outcome"]["risk_index"][0]["path_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "索引"):
            review_history.previous(altered, self.repo, flow.verify_receipt(altered))
        job["review_outcome"]["risk_index"][0]["title"] = "incorrect"
        with self.assertRaisesRegex(ValueError, "索引"):
            review_history.previous(job, self.repo, flow.verify_receipt(job))
        source = self.repo / "src/service.py"
        lines = source.read_text(encoding="utf-8").splitlines()
        lines[7] += " if count else 0"
        write(self.repo, "src/service.py", "\n".join(lines) + "\n")
        git(self.repo, "add", "src/service.py")
        git(self.repo, "commit", "-m", "handle zero count")
        started = flow.start(flow.parser().parse_args([
            "start", "--workspace", str(self.repo), "--project", str(self.repo), "--base", "main",
            "--head", "feature", "--runtime-root", str(root), "--previous-request-id", key, "--no-fsmonitor"]))
        self.assertEqual("ready", started["state"], started)
        ctx = Path(started["context_dir"])
        self.contexts.append(ctx)
        manifest = evidence.load_manifest(ctx, full=False)
        self.assertEqual(key, manifest["previous_review"]["request_id"])
        self.assertTrue(manifest["previous_review"]["risks"][0]["key"])
        new = started["request_id"]
        job, _ = flow.metadata(root, new)
        self.assertTrue(job["inputs"]["no_fsmonitor"])
        self.assertTrue(job["metrics"]["worktree_scan"]["fsmonitor_disabled"])
        self.assertNotIn("worktree_scan", manifest)
        row = {"previous_id": "R-001", "status": "fixed", "reason": "零數量已回傳零。",
               "evidence": [citation(manifest, "base", "src/service.py", 1)]}
        draft = dict(draft_for(manifest), report_layout="engineering-review/v2", history_reviews=[row])
        save_draft(ctx, draft)
        self.assertFalse(flow.check(root, new)["precheck_passed"])
        self.assertEqual(3, flow.finish(root, new)[1])
        row["evidence"] = [citation(manifest, "merge-preview", "src/service.py", 8)]
        save_draft(ctx, draft)
        self.assertTrue(flow.check(root, new)["precheck_passed"])
        result, code = flow.finish(root, new)
        self.assertEqual(0, code, result)
        self.assertIn("已確認修正", Path(result["report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(previous_body, Path(prior["report_path"]).read_bytes())
