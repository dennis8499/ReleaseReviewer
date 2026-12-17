"""Reproduce large review sessions without project source or network access."""
import argparse
import copy
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

import support
import review_flow as flow
import review_paging as pages
import review_runtime as runtime
import test_session_guards as guards


def replay(context, grouped, paging=pages):
    # 84 paths, with multiple source identities mapping to the same fixed content.
    operations, ids = [], {}
    for i in range(298):
        key = "worklist-" + hashlib.sha256(str(i).encode()).hexdigest()
        lines = ["rule %d" % (i % 84)] * 8
        value = {"repo": "entry", "source": ("base", "head", "merge-preview", "merge-parent")[i // 84],
                 "ref": str(i // 84) * 40, "path": f"src/feature-{i % 84}/policy.py", "lines": lines}
        operations.append({"id": key, "artifact": runtime.store_view(context, value), "result": value})
        ids[key] = hashlib.sha256(runtime.canonical(lines)).hexdigest()
    projection = flow.shared_step({"operations": operations}, ids)
    key = "a" * 32
    queue = paging.load(context, key, None)
    if grouped:
        paging.seed(context, queue, projection, grouped=True)
    else:
        paging.seed(context, queue, projection)
    batches, initial, identities, bodies, artifacts = 0, len(queue["pending"]), {}, {}, {}
    while queue["pending"]:
        batch = paging.view(context, key, queue, flow.artifact_view)
        if len(runtime.canonical(batch)) + 2 > paging.LIMIT or not batch["results"]:
            raise AssertionError("unreadable or oversized batch")
        for row in batch["results"]:
            value = row["result"]["value"]
            if "lines" in value:
                bodies[value["content_id"]] = value["lines"]
            elif "read_index" in value:
                for group in value["read_index"]:
                    source = {k: group[k] for k in ("repo", "source", "ref")}
                    for item in group["reads"]:
                        artifacts[item["operation_id"]] = item["artifact"]
                        identities[item["operation_id"]] = {**source, "path": item["path"], "content_id": item["content_id"]}
            else:
                identities[row["operation_id"]] = value
        if grouped:
            doc = {"paging_receipts": [batch["paging_receipt"]]}
            paging.confirm(context, key, queue, flow.artifact_view, doc, strict=True)
        else:
            paging.acknowledge(context, queue, batch["paging_acknowledgements"], flow.artifact_view)
        batches += 1
    rebuilt = {name: {**{k: v for k, v in item.items() if k != "content_id"},
                      "lines": bodies[item["content_id"]]} for name, item in identities.items()}
    if rebuilt != {row["id"]: row["result"] for row in operations}:
        raise AssertionError("read identity or content changed")
    if grouped and artifacts != {row["id"]: row["artifact"] for row in operations}:
        raise AssertionError("saved read artifact changed")
    return {"initial_pages": initial, "view_batches": batches, "view_and_update_calls": batches * 2}


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ctx = Path(directory.name)
        self.key = "b" * 32

    def test_replay_preserves_evidence_and_reduces_calls(self):
        old, new = (replay(self.ctx, grouped) for grouped in (False, True))
        # The unmodified 0.14.0 paging envelope takes nine batches, without receipts.
        self.assertLessEqual(new["view_batches"], min(9, old["view_batches"]) * .7, (old, new))

    def test_queue_sizes_and_unreceived_or_stale_pages(self):
        for count in (62, 80, 243):
            with self.subTest(count=count):
                queue = pages.load(self.ctx, self.key, None)
                pages.enqueue(queue, [pages.request(runtime.store_view(self.ctx, {"id": i, "data": "a" * 680}), "")
                                      for i in range(count)])
                original = copy.deepcopy(queue)
                batch = pages.view(self.ctx, self.key, queue, flow.artifact_view)
                receipt = batch["paging_receipt"]
                self.assertLess(len(batch["results"]), count)
                for document in ({"paging_acknowledgements": [page["id"] for page in queue["pending"]]},
                                 {"paging_receipts": [dict(receipt, sha256="0" * 64)]},
                                 {"paging_receipts": [receipt, receipt]},
                                 {"paging_receipts": [receipt], "paging_acknowledgements": [queue["pending"][-1]["id"]]}):
                    with self.assertRaises(ValueError):
                        pages.confirm(self.ctx, self.key, queue, flow.artifact_view, document, strict=True)
                    self.assertEqual(original, queue)
                doc = {"paging_receipts": [receipt]}
                pages.confirm(self.ctx, self.key, queue, flow.artifact_view, doc, strict=True)
                self.assertEqual(batch["paging_acknowledgements"], queue["acknowledged"])
                with self.assertRaises(ValueError):
                    pages.confirm(self.ctx, self.key, queue, flow.artifact_view, doc, strict=True)

    def test_blocked_first_page_does_not_hide_a_readable_successor(self):
        queue = pages.load(self.ctx, self.key, None)
        value = runtime.store_view(self.ctx, {"value": "fixed"})
        pages.enqueue(queue, [pages.request(value, "/missing"), pages.request(value, "")])
        state = {"progress": {}, "paging_artifact": runtime.store_view(self.ctx, queue)}
        def gate():
            return flow.reading_gate(self.ctx, self.key, {"evidence_policy": pages.RECEIPT_POLICY}, state,
                                     flow.unread_evidence(self.ctx, self.key, state))
        state["progress"]["read_obstruction"] = {"reading_key": gate()["reading_key"],
            "scope": "first page", "reason": "invalid pointer", "attempt": "retried view"}
        self.assertEqual(1, gate()["readable_offset"])
        batch = pages.view(self.ctx, self.key, queue, flow.artifact_view, 1)
        state["paging_artifact"] = pages.confirm(self.ctx, self.key, queue, flow.artifact_view,
                                                {"paging_receipts": [batch["paging_receipt"]]}, strict=True)
        self.assertEqual("continue-reading", gate()["next_action"])
        state["progress"]["read_obstruction"]["reading_key"] = gate()["reading_key"]
        self.assertEqual("publish-incomplete", gate()["next_action"])

    def test_saved_native_cursor_is_retried_before_accepting_an_obstruction(self):
        artifact = runtime.store_view(self.ctx, {"lines": ["evidence"]})
        cursor = {"artifact": artifact, "pointer": "/lines", "offset": 0}
        progress = {"unread_cursor": [{"artifact": artifact, "pointer": "/missing"}, cursor]}
        state = {"progress": progress}
        job = {"evidence_policy": pages.RECEIPT_POLICY}
        unread = flow.unread_evidence(self.ctx, self.key, state)
        check = flow.reading_gate(self.ctx, self.key, job, state, unread)
        progress["read_obstruction"] = {"reading_key": check["reading_key"], "scope": "all",
                                        "reason": "invalid pointer", "attempt": "retried"}
        decision = flow.reading_gate(self.ctx, self.key, job, state, unread)
        self.assertEqual("continue-reading", decision["next_action"])
        self.assertEqual(cursor, decision["readable_cursor"])


class SessionDeliveryTests(support.RepoTest):
    start = guards.SessionGuardTests.start
    prepare = guards.SessionGuardTests.prepare
    edit = guards.SessionGuardTests.edit

    def test_slices_preserve_ids_and_cite_only_saved_lines(self):
        root, key, ctx, manifest, _ = self.prepare()
        worklist = ctx / "review-worklist.json"
        ops = flow.worklist_operations(worklist)
        first = flow.step(root, key, worklist=worklist, worklist_limit=1)
        self.assertEqual(1, first["worklist_progress"]["next_offset"])
        self.assertEqual(1, flow.status_summary(root, key)["worklist_next_offset"])
        tail = flow.step(root, key, worklist=worklist, worklist_offset=1)
        self.assertIsNone(tail["worklist_progress"]["next_offset"])
        self.assertIsNone(flow.status_summary(root, key)["worklist_next_offset"])
        self.assertEqual([row["id"] for row in ops], [row["id"] for row in first["operations"] + tail["operations"]])
        self.assertFalse(flow.step(root, key, worklist=worklist, worklist_limit=0)["complete"])
        read = next(op for op in ops if op.get("source") == "head" and op.get("path") == "src/service.py")
        window = dict(read, op="read-window", id="range", line_start=1, line_count=1)
        cite = {"id": "cite", "op": "cite", "read_id": "range"}
        result = flow.step(root, key, [window, cite, dict(cite, id="bad", line_start=1, line_end=2)])
        self.assertEqual(2, result["next_index"], result)
        self.assertFalse(result["complete"])
        selection = result["operations"][1]["result"]
        self.assertEqual([1, 1], selection["available_range"])
        self.assertEqual("src/service.py", selection["evidence"]["path"])
        self.assertEqual(read["ref"], selection["evidence"]["ref"])
        self.assertTrue(selection["diff_root_candidates"])
        flow.cancel(root, key)

    def test_readable_queue_blocks_even_an_incomplete_draft_then_resumes(self):
        root, key, ctx, manifest, draft = self.prepare()
        draft["coverage"][0].update(status="not-reviewed", reason="仍待確認", evidence=[])
        support.save_draft(ctx, draft)
        queue = pages.load(ctx, key, None)
        pages.enqueue(queue, [pages.request(runtime.store_view(ctx, {"body": "fixed evidence"}), "")])
        state = flow.read_progress(ctx, key)
        state["paging_artifact"] = runtime.store_view(ctx, queue)
        flow.coordination.atomic(flow.progress_path(ctx), state)
        check = flow.check(root, key)
        self.assertEqual("continue-reading", check["next_action"])
        self.assertFalse(check["ready_for_finish"])
        self.assertEqual(3, flow.finish(root, key)[1])
        self.assertTrue(ctx.exists())
        batch = pages.view(ctx, key, queue, flow.artifact_view)
        update = self.edit(ctx, key, "received", paging_receipts=[batch["paging_receipt"]])
        self.assertTrue(flow.step(root, key, [], updates_file=update)["complete"])
        self.assertEqual(0, flow.check(root, key)["unread_evidence"]["pending_pages"])
        flow.cancel(root, key)

    def test_documented_cursor_failure_preserves_blocking_risk(self):
        root, key, ctx, manifest, draft = self.prepare()
        draft["code_risks"] = [support.risk_item(manifest)]
        support.save_draft(ctx, draft)
        cursor = self.edit(ctx, key, "cursor", progress={"unread_cursor": "peer:1"})
        self.assertTrue(flow.step(root, key, [], updates_file=cursor)["complete"])
        check = flow.check(root, key)
        self.assertEqual("continue-reading", check["next_action"])
        blocker = {"reading_key": check["reading_key"], "scope": "peer:1",
                   "reason": "缺少固定來源", "attempt": "以相同請求重新讀取，來源仍不可取得"}
        update = self.edit(ctx, key, "blocked", 1, progress={"read_obstruction": blocker})
        self.assertTrue(flow.step(root, key, [], updates_file=update)["complete"])
        self.assertEqual("publish-incomplete", flow.check(root, key)["next_action"])
        result, code = flow.finish(root, key)
        self.assertEqual(0, code, result)
        self.assertFalse(result["review_complete"])
        self.assertEqual("blocked", result["review_outcome"]["release_assessment"])
        self.assertIn(blocker["reason"], str(result["gaps"]))

    def test_one_check_groups_21_range_and_18_root_errors_without_git(self):
        root, key, ctx, manifest, draft = self.prepare()
        saved = flow.step(root, key, worklist=ctx / "review-worklist.json")
        self.assertTrue(saved["complete"])
        risk = support.risk_item(manifest)
        draft["code_risks"] = [dict(copy.deepcopy(risk), id=f"R-{i:03}", diff_roots=["DIFF-999999"])
                               for i in range(1, 19)]
        draft["code_risks"][0]["evidence"].extend(
            dict(risk["evidence"][1], line_end=500 + i) for i in range(21))
        support.save_draft(ctx, draft)
        check = flow.check(root, key)
        self.assertEqual("repair-draft", check["next_action"])
        self.assertEqual(0, check["git_commands"])
        self.assertEqual(21, len(check["repair_groups"]["evidence_lines"]))
        self.assertEqual(18, len(check["repair_groups"]["diff_roots"]))
        for error in check["errors"]:
            if error["code"] == "evidence_lines":
                self.assertEqual(4, error["max_line_end"])
            if error["code"] == "diff_roots":
                self.assertIn(risk["diff_roots"][0], [item["id"] for item in error["diff_root_candidates"]])
        short = flow.compact(check, ctx, force=True)
        self.assertEqual(21, short["repair_counts"]["evidence_lines"])
        self.assertEqual(18, short["repair_counts"]["diff_roots"])
        self.assertLessEqual(len(runtime.canonical(short)) + 2, pages.LIMIT)
        support.save_draft(ctx, dict(draft, code_risks=[risk]))
        self.assertTrue(flow.check(root, key)["ready_for_finish"])
        flow.cancel(root, key)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--baseline-skill-dir", type=Path)
    options, extra = parser.parse_known_args()
    if options.baseline_skill_dir:
        # Compare the two paging implementations with the same fixture, reader and content oracle.
        path = options.baseline_skill_dir / "scripts/review_paging.py"
        spec = importlib.util.spec_from_file_location("baseline_paging", path)
        legacy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(legacy)
        with tempfile.TemporaryDirectory() as directory:
            old = replay(Path(directory), False, legacy)
            new = replay(Path(directory), True)
        print("baseline", old)
        print("candidate", new)
        if new["view_batches"] > old["view_batches"] * .7:
            raise SystemExit("Fewer than 30% of view batches were eliminated.")
    else:
        unittest.main(argv=[__file__, *extra])
