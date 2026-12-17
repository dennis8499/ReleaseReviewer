"""Interrupted writes and unread evidence must survive until an explicit decision."""
from unittest.mock import patch

from support import *
import review_flow as flow
import test_release_inventory as inventory


class SessionGuardTests(RepoTest):
    start = inventory.ReleaseInventoryTests.start

    def prepare(self):
        root, key, ctx, manifest = self.start()
        draft = dict(draft_for(manifest), report_layout="engineering-review/v2")
        save_draft(ctx, draft)
        return root, key, ctx, manifest, draft

    def edit(self, ctx, key, tag="add-risk", revision=0, **fields):
        file = ctx / (tag + ".json")
        flow.coordination.atomic(file, {"schema": "ReleaseReviewUpdates/v1", "request_id": key,
            "expected_revision": revision, "update_id": tag, **fields})
        return file

    def test_interrupted_risk_is_repaired_once_before_any_new_work(self):
        root, key, ctx, manifest, draft = self.prepare()
        up = self.edit(ctx, key, draft_updates=[{"pointer": "/code_risks", "value": [risk_item(manifest)]}])
        with patch.object(flow, "atomic_draft", side_effect=PermissionError("interrupted")):
            self.assertTrue(flow.step(root, key, [], updates_file=up)["recoverable"])
        self.assertTrue(flow.status_summary(root, key)["review_progress"]["pending_update"])
        self.assertFalse(flow.check(root, key)["precheck_passed"])
        replacement = self.edit(ctx, key, "another", progress={"next_action": "do not apply"})
        self.assertFalse(flow.step(root, key, [], updates_file=replacement)["complete"])
        changed = flow.coordination.read_json(up)
        changed["progress"] = {"next_action": "changed"}
        flow.coordination.atomic(replacement, changed)
        self.assertFalse(flow.step(root, key, [], updates_file=replacement)["complete"])
        self.assertEqual(0, flow.read_progress(ctx, key)["revision"])
        op = {"op": "read", "id": "second", "source": "head", "path": "src/service.py"}
        self.assertFalse(flow.step(root, key, [op])["complete"])
        self.assertNotIn("second", evidence.load_manifest(ctx, full=False).get("operations", {}))
        failed, code = flow.finish(root, key)
        self.assertEqual((3, True, True), (code, failed["context_retained"], ctx.exists()))
        self.assertFalse(list((self.repo / "review-reports").glob("*.md")))
        self.assertEqual(1, flow.step(root, key, [], updates_file=up)["draft_update"]["revision"])
        self.assertTrue(flow.step(root, key, [], updates_file=up)["draft_update"]["replayed"])
        done, code = flow.finish(root, key)
        self.assertEqual((0, 1), (code, done["review_outcome"]["blocker_count"]))

    def test_retry_before_install_replays_aliases_in_order_and_detects_manual_edits(self):
        root, key, ctx, m, draft = self.prepare()
        file = ctx / "review-result-draft.json"
        original = draft["coverage"][0]
        self.assertNotIn("reason", original)
        final = dict(original, reason="final")
        up = self.edit(ctx, key, draft_updates=[
            {"pointer": "/coverage/0", "value": dict(original, reason="created")},
            {"pointer": "/coverage/00/reason", "value": "edited"},
            {"pointer": "/coverage/0", "value": final}])
        with patch.object(flow, "atomic_draft", side_effect=PermissionError("before replace")):
            self.assertTrue(flow.step(root, key, [], updates_file=up)["recoverable"])
        state = flow.read_progress(ctx, key)
        self.assertEqual(flow.coordination.digest(draft), state["pending_update"]["before_draft_sha256"])
        # A user edit to the same field would disappear even if the final digest matched.
        manual = dict(draft, coverage=[dict(original, reason="keep me"), *draft["coverage"][1:]])
        save_draft(ctx, manual)
        failed = flow.step(root, key, [], updates_file=up)
        self.assertFalse(failed["complete"])
        self.assertTrue(failed["recoverable"])
        self.assertEqual(manual, flow.coordination.read_json(file))
        self.assertEqual(state, flow.read_progress(ctx, key))
        save_draft(ctx, draft)
        self.assertEqual(1, flow.step(root, key, [], updates_file=up)["draft_update"]["revision"])
        self.assertEqual(final, flow.coordination.read_json(file)["coverage"][0])
        self.assertTrue(flow.step(root, key, [], updates_file=up)["draft_update"]["replayed"])
        flow.cancel(root, key)

    def test_old_journals_replay_from_a_clean_copy_and_verify_known_target(self):
        root, key, ctx, m, draft = self.prepare()
        file = ctx / "review-result-draft.json"
        for rev, known_target in enumerate((True, False)):
            up = self.edit(ctx, key, f"old-{rev}", rev, draft_updates=[
                {"pointer": "/coverage/0", "value": {"reason": "created"}},
                {"pointer": "/coverage/00/reason", "value": "edited"},
                {"pointer": "/coverage/0", "value": {"status": str(rev)}}])
            with patch.object(flow, "atomic_draft", side_effect=PermissionError("before replace")):
                self.assertTrue(flow.step(root, key, [], updates_file=up)["recoverable"])
            state = flow.read_progress(ctx, key)
            state["pending_update"].pop("before_draft_sha256", None)
            if known_target:
                flow.coordination.atomic(flow.progress_path(ctx), state)
                changed = dict(draft, summary="manually changed")
                save_draft(ctx, changed)
                self.assertFalse(flow.step(root, key, [], updates_file=up)["complete"])
                self.assertEqual(changed, flow.coordination.read_json(file))
                save_draft(ctx, draft)
            else:
                state["pending_update"].pop("draft_sha256")
            flow.coordination.atomic(flow.progress_path(ctx), state)
            saved = flow.step(root, key, [], updates_file=up)
            self.assertEqual(rev + 1, saved["draft_update"]["revision"])
            self.assertEqual({"status": str(rev)}, flow.coordination.read_json(file)["coverage"][0])
        flow.cancel(root, key)

    def test_recover_after_draft_replace_preserves_newer_legacy_pages(self):
        root, key, ctx, manifest, draft = self.prepare()
        store = flow.review_runtime.store_view
        pages = flow.review_paging
        one, two = [pages.request(store(ctx, {"data": s}), "") for s in ("one", "two")]
        queue = pages.load(ctx, key, None)
        pages.enqueue(queue, [one])
        state = flow.read_progress(ctx, key)
        state["paging_artifact"] = store(ctx, queue)
        flow.coordination.atomic(flow.progress_path(ctx), state)
        # A later parent replacement may make an earlier pointer disappear.
        receipt = pages.view(ctx, key, queue, flow.artifact_view)["paging_receipt"]
        up = self.edit(ctx, key, paging_receipts=[receipt],
                       draft_updates=[{"pointer": "/summary", "value": "updated"},
                                      {"pointer": "/coverage/00/status", "value": "reviewed"},
                                      {"pointer": "/coverage/0", "value": {}},
                                      {"pointer": "/next_steps/0", "value": "superseded"},
                                      {"pointer": "/next_steps", "value": []}])
        original = flow.coordination.atomic
        def interrupt(path, document, *args, **kwargs):
            if path == flow.progress_path(ctx) and document.get("revision") == 1:
                raise PermissionError("after draft replacement")
            return original(path, document, *args, **kwargs)
        with patch.object(flow.coordination, "atomic", side_effect=interrupt):
            self.assertTrue(flow.step(root, key, [], updates_file=up)["recoverable"])
        self.assertEqual("updated", flow.coordination.read_json(ctx / "review-result-draft.json")["summary"])
        # Older helpers could append a second page during an incomplete draft write.
        state = flow.read_progress(ctx, key)
        pages.enqueue(queue, [two])
        state["paging_artifact"] = store(ctx, queue)
        original(flow.progress_path(ctx), state)
        with patch.object(flow, "atomic_draft", side_effect=AssertionError("already installed")):
            self.assertTrue(flow.step(root, key, [], updates_file=up)["complete"])
        self.assertEqual([], flow.coordination.read_json(ctx / "review-result-draft.json")["next_steps"])
        merged = pages.load(ctx, key, flow.read_progress(ctx, key)["paging_artifact"])
        self.assertEqual([two], merged["pending"])
        self.assertEqual([one["id"]], merged["acknowledged"])
        flow.cancel(root, key)

    def test_legacy_pending_replay_skips_superseded_children_without_draft_digest(self):
        edits = [{"pointer": path} for path in ("/coverage/0/status", "/coverage", "/summary", "/coverage/1")]
        self.assertEqual([(1, edits[1]), (2, edits[2]), (3, edits[3])], list(flow.retry_patches(edits)))
        installed = {"coverage": [{"name": "saved"}], "summary": "done"}
        patches = [{"pointer": "/summary", "value": "earlier"},
                   {"pointer": "/coverage/00/reason", "value": "gone"},
                   {"pointer": "/coverage/0", "value": {"name": "saved"}},
                   {"pointer": "/summary", "value": "done"}]
        recovered, hashes = flow._prepare_draft(installed, patches, {"update_id": "legacy"})
        self.assertEqual(({"coverage": [{"name": "saved"}], "summary": "done"}, {}), (recovered, hashes))
        keys = [{"pointer": "/coverage/0/00"}, {"pointer": "/coverage/0/0"}]
        self.assertEqual(list(enumerate(keys)), list(flow.retry_patches(keys, recovered)))

    def test_progress_or_same_value_does_not_replace_draft(self):
        root, key, ctx, manifest, draft = self.prepare()
        with patch.object(flow, "atomic_draft", side_effect=AssertionError("unchanged draft")):
            for revision, edits in enumerate(([], [{"pointer": "/summary", "value": draft["summary"]}])):
                up = self.edit(ctx, key, f"progress-{revision}", revision, draft_updates=edits,
                               progress={"next_action": "continue"})
                saved = flow.step(root, key, [], updates_file=up)
                self.assertEqual(revision + 1, saved["draft_update"]["revision"])
                self.assertTrue(flow.step(root, key, [], updates_file=up)["draft_update"]["replayed"])
        flow.cancel(root, key)

    def test_legacy_managed_pages_prevent_complete_but_not_honest_incomplete(self):
        write(self.repo, "src/long.py", "row = 42\n" * 2700)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "large file")
        with patch.object(flow.review_paging, "RECEIPT_POLICY", None):
            root, key, ctx, manifest, draft = self.prepare()
        st = flow.step(root, key, worklist=ctx / "review-worklist.json", response_format="auto", managed_paging=True)
        self.assertGreater(st["paging"]["pending_count"], 0)
        check = flow.check(root, key)
        self.assertGreater(check["unread_evidence"]["pending_pages"], 0)
        result, code = flow.finish(root, key)
        self.assertEqual((3, True), (code, ctx.exists()))
        self.assertFalse(result["precheck_passed"])
        next(row for row in draft["coverage"] if row["path"] == "src/long.py").update(
            status="not-reviewed", reason="分頁未完成", evidence=[])
        draft["code_risks"] = [risk_item(manifest)]
        save_draft(ctx, draft)
        published, code = flow.finish(root, key)
        self.assertEqual((0, False), (code, published["review_complete"]))
        self.assertEqual("blocked", published["review_outcome"]["release_assessment"])
        self.assertIn("待讀", str(published["gaps"]))
        self.assertEqual(0, published["review_outcome"]["pending_count"])

    def test_owned_progress_must_not_silently_reset(self):
        root, key, ctx, m, draft = self.prepare()
        path = flow.progress_path(ctx)
        state = flow.read_progress(ctx, key)
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing owned"):
            flow.status_summary(root, key)
        for corrupt in ({}, dict(state["progress"], unread_cursor=0), dict(state["progress"], excluded_questions=False)):
            flow.coordination.atomic(path, dict(state, progress=corrupt))
            with self.assertRaises(ValueError):
                flow.check(root, key)
        with self.assertRaises(ValueError):
            flow.finish(root, key)
        self.assertEqual("failed", flow.metadata(root, key)[0]["state"])

    def test_saved_cursor_can_be_cleared_then_finish(self):
        root, key, ctx, manifest, draft = self.prepare()
        for rev, cursor in enumerate(({"offset": 1}, None)):
            up = self.edit(ctx, key, f"save-{rev}", rev, progress={"unread_cursor": cursor})
            flow.step(root, key, [], updates_file=up)
            result, code = flow.finish(root, key)
            self.assertEqual(3 if cursor else 0, code)
        self.assertTrue(result["review_complete"])

    def test_malformed_parent_is_repairable(self):
        root, key, ctx, manifest, draft = self.prepare()
        draft["merge_parent_review"] = [{"id": ["invalid"]}]
        save_draft(ctx, draft)
        result, code = flow.finish(root, key)
        self.assertEqual((3, True), (code, ctx.exists()))
        self.assertIn("/merge_parent_review/0/id", str(result["errors"]))
        draft["merge_parent_review"] = []
        save_draft(ctx, draft)
        self.assertEqual(0, flow.finish(root, key)[1])

    def test_duplicate_precheck_has_exact_pointer(self):
        root, key, ctx, manifest, draft = self.prepare()
        change = db_item(ctx, manifest)
        draft["db_changes"] = [change, dict(change, id="D-002")]
        save_draft(ctx, draft)
        diag = flow.check(root, key)
        self.assertFalse(diag["precheck_passed"])
        self.assertIn("/db_changes/1/name", str(diag["errors"]))
        self.assertEqual(0, diag["git_commands"])
        flow.cancel(root, key)

    def test_wrong_saved_search_reference_is_repairable(self):
        root, key, ctx, m, draft = self.prepare()
        row = db_item(ctx, m)
        draft["db_changes"] = [row]
        valid = row["baseline_searches"]
        wrong_source = evidence.record_search(ctx, evidence.search(m, ctx, "head", "InvoiceTax"))
        for wrong in ["0" * 64, wrong_source]:
            row["baseline_searches"] = [wrong]
            save_draft(ctx, draft)
            result, code = flow.finish(root, key)
            self.assertEqual((3, True, True), (code, result["context_retained"], ctx.exists()))
            self.assertIn("/db_changes/0/baseline_searches/0", str(result["errors"]))
        row["baseline_searches"] = valid
        save_draft(ctx, draft)
        self.assertEqual(0, flow.finish(root, key)[1])

    def test_missing_owned_search_checkpoint_remains_terminal(self):
        root, key, ctx, m, draft = self.prepare()
        response = flow.step(root, key, [{"op": "search", "id": "one", "source": "base", "query": "InvoiceTax"}])
        identifier = response["operations"][0]["result"]["search_id"]
        (ctx / "searches" / (identifier + ".json")).unlink()
        with self.assertRaisesRegex(ValueError, "搜尋紀錄遺失"):
            flow.finish(root, key)
        self.assertEqual("failed", flow.metadata(root, key)[0]["state"])
