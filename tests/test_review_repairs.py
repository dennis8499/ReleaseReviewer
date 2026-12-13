"""Cross-version and interrupted-request regressions at the public entry points."""
import contextlib
import hashlib
import io
from unittest.mock import patch

from support import *
import review_flow as flow
import review_readonly
import review_runtime
import review_worklist
import test_release_inventory as inventory


class OutputRepairs(unittest.TestCase):
    def test_bearer_before_assignments(self):
        for message in ("accessToken: Bearer CANARY", "Authorization:\n  Bearer CANARY",
                        "bEaReR 'CANARY'", 'Bearer "CANARY"', '"accessToken": "Bearer CANARY"',
                        r'Bearer \"first CANARY\"', r"Bearer \'CANARY\'",
                        'Bearer "first CANARY"', "Bearer CANARY, token_count=3"):
            with self.subTest(message=message):
                self.assertNotIn("CANARY", release_report.redact(message))
                self.assertNotIn("CANARY", flow.coordination.safe_error(ValueError(message)))
        self.assertEqual("token_count=3", release_report.redact("token_count=3"))
        data = b"other\nAuthorization: Bearer\r\n CANARY\nnext\nBearer\n CANARY\n"
        for n in (3, 6):
            self.assertNotIn("CANARY", str(release_report.preview_snapshot(data, "file.py", n, n)))
        self.assertEqual(["4: next"], release_report.preview_snapshot(data, "file.py", 4, 4)["excerpt"])
        for message in ('Bearer \\"x\nCANARY\\"', 'Bearer "x\\\nCANARY"'):
            self.assertNotIn("CANARY", release_report.redact(message))
            self.assertNotIn("CANARY", str(release_report.preview_snapshot(message.encode(), "file.py", 2, 2)))

    def test_long_diagnostic_and_embedded_uri(self):
        # Bound the old quadratic scan even when running against a broken version.
        code = """import review_coordinator as c
assert len(c.safe_error(ValueError('-----BEGIN ' * 95000))) <= 2048
for suffix in ('', ' ssh+git://test:CANARY@example.test/path'):
    value = c.safe_error(ValueError('/bad/' + 'a' * 1048500 + suffix))
    assert 'CANARY' not in value and value.startswith('/bad/') and len(value) <= 2048
"""
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code],
                                cwd=SCRIPTS, capture_output=True, env=command_env(), timeout=15)
        self.assertEqual(0, result.returncode, result.stderr[-500:])
        self.assertEqual("ssh+git://[已遮蔽]@example.test/path",
                         release_report.redact("ssh+git://test:CANARY@example.test/path"))

    def test_repeated_excerpts_do_not_rescan_the_prefix(self):
        class CountedBlob(bytes):
            scans = 0

            def find(self, *args):
                self.scans += 1
                return super().find(*args)

        content = CountedBlob(b"hello\r\n" * 25000 + b"last")
        analysis = release_report.preview_analysis(content, "code.py")
        with patch.object(evidence, "_line_offsets", wraps=evidence._line_offsets) as build:
            for n in range(24971, 25001):
                excerpt = release_report.preview_snapshot(content, "code.py", n, n + 1, analysis=analysis)
                self.assertEqual([f"{n}: hello", f"{n+1}: " + ("last" if n == 25000 else "hello")],
                                 excerpt["excerpt"])
            self.assertEqual(1, build.call_count)
        self.assertLess(content.scans, 26000)

    def test_prior_receipt_with_literal_cr_preserves_only_editable_section(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            report = project / "review-reports" / "earlier.md"
            report.parent.mkdir()
            original = "a\rb\n" + release_report.CHECKLIST_START + "\nmanual\n" + release_report.CHECKLIST_END
            job = {"report_path": str(report), "inputs": {"project": str(project)},
                   "report_static_sha256": hashlib.sha256(release_report.static_body(original).encode()).hexdigest()}
            report.write_bytes(original.replace("manual", "edited").encode())
            flow.verify_receipt(job)
            report.write_bytes(original.replace("a\rb", "a\nb").encode())
            with self.assertRaisesRegex(ValueError, "static content"):
                flow.verify_receipt(job)


class RequestRepairs(RepoTest):
    start = inventory.ReleaseInventoryTests.start

    def test_logical_keys_reach_checklist_gaps_and_saved_receipt(self):
        root, identifier, context, manifest = self.start()
        keys = ["Authorization:Policies:Checkout", "Authorization:Policies:Admin", "ConnectionStrings:Orders"]
        draft = draft_for(manifest)
        for i, name in enumerate(keys + ["token=CANARY", "Authorization:CANARY", "Authorization: Bearer CANARY"], 1):
            change = config_item(context, manifest, name, "unknown")
            change.update(id=f"C-{i:03}", kind="config-key", description="Authorization: Bearer CANARY")
            draft["config_changes"].append(change)
        save_draft(context, draft)
        result = self.cli(root, identifier, "finish")
        report = Path(result["report_path"]).read_text("utf8")
        self.assertNotIn("CANARY", report)
        self.assertNotIn("CANARY", str(result["review_outcome"]))
        checklist = report.split("<!-- release-checklist:start -->")[1].split("<!-- release-checklist:end -->")[0]
        for key in keys:
            self.assertIn(key, checklist)
            self.assertIn(key, release_report.static_body(report))
            self.assertIn(key, str(result["review_outcome"]["gaps"]))
        self.assertEqual(len(result["review_outcome"]["gaps"]), result["review_outcome"]["gap_count"])
        self.assertEqual(result["report_path"], self.cli(root, identifier, "finish")["report_path"])

    def test_configuration_key_snapshot_keeps_names_only(self):
        data = b'{"Authorization:Policies:Admin":"CANARY","token=CANARY":"value"}'
        preview = release_report.preview_snapshot(data, "config.json", None, None)
        cleaned = release_report.redact(preview)
        self.assertIn("Authorization:Policies:Admin", cleaned["configuration_keys"])
        self.assertNotIn("CANARY", str(cleaned))
        self.assertNotIn("CANARY", release_report.redact("Authorization:CANARY"))

    def cli(self, root, identifier, command, *args, expected=0):
        with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
            code = flow.main([command, "--runtime-root", str(root), "--request-id", identifier, *args])
        self.assertEqual(expected, code, errors.getvalue()[:400])
        self.assertLessEqual(len(output.getvalue().encode("utf-8")), 24 * 1024)
        return json.loads(output.getvalue())

    def test_standalone_cannot_publish_or_clean_managed_session(self):
        root, identifier, context, manifest = self.start()
        before = flow.job_path(root, identifier).read_bytes()
        original = (context / "manifest.json").read_bytes()
        for field in ("changed_files", "release_changes"):
            manifest[field] = [r for r in manifest[field] if r["path"] != "src/service.py"]
        flow.coordination.atomic(context / "manifest.json", manifest)
        draft = draft_for(manifest)
        for row in draft["dependency_coverage"]:
            row["evidence"] = [citation(manifest, "merge-preview", "src/settings.json")]
        path = save_draft(context, draft)
        result = python(SCRIPTS / "release_report.py", "--context-dir", context, "--result", path)
        self.assertEqual(2, result.returncode, result.stdout)
        self.assertIn("finish", result.stderr)
        self.assertTrue(path.is_file())
        self.assertFalse(list(self.repo.glob("review-reports/*.md")))
        self.assertEqual(before, flow.job_path(root, identifier).read_bytes())
        (context / "manifest.json").write_bytes(original)
        save_draft(context, draft_for(json.loads(original)))
        with self.assertRaisesRegex(ValueError, "finish"):
            release_report.publish_report(context, path)
        self.assertEqual(0, flow.finish(root, identifier)[1])

    def test_newlines_and_credentials_roundtrip_through_publication(self):
        write(self.repo, "src/special.py", b"first\rlast\r\nnext\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "embedded CR")
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        risk = risk_item(manifest)
        risk["evidence"].append(citation(manifest, "merge-preview", "src/special.py", 1))
        draft.update(code_risks=[risk], summary="accessToken: Bearer CANARY")
        save_draft(context, draft)
        with self.subTest(stage="precheck"):
            self.assertNotIn("CANARY", flow.check(root, identifier)["summary_preview"])
        result, code = flow.finish(root, identifier)
        self.assertEqual(0, code)
        report = Path(result["report_path"]).read_bytes()
        self.assertNotIn(b"CANARY", report)
        self.assertIn(b"first\\rlast", report)
        self.assertTrue(flow.check(root, identifier)["check_passed"])
        self.assertTrue(flow.status_summary(root, identifier)["publication"]["complete"])

    def test_legacy_checkpoint_and_new_reads_share_numbering(self):
        raw = "one\u2028two\rthree\n".encode()
        write(self.repo, "src/legacy.py", raw)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "legacy lines")
        root, identifier, context, manifest = self.start()
        op = {"id": "old", "op": "read", "source": "merge-preview", "path": "src/legacy.py"}
        result = flow.step(root, identifier, [op])["operations"][0]["result"]
        manifest = evidence.load_manifest(context, full=False)
        manifest.pop("line_policy", None)
        manifest.pop("scope_policy")
        job, _ = flow.metadata(root, identifier)
        job.pop("scope_digest")
        flow.coordination.atomic(flow.job_path(root, identifier), job)
        lines = [{"line": n, "text": s} for n, s in enumerate(raw.decode().splitlines(), 1)]
        result["lines"] = lines
        manifest["operations"]["old"]["artifact"] = review_runtime.store_view(context, result)
        flow.coordination.atomic(context / "manifest.json", manifest)
        response = flow.step(root, identifier, [op, dict(op, id="fresh")], response_format="auto")
        self.assertTrue(response["operations"][0]["reused"])
        window = flow.step(root, identifier, [dict(op, id="window", op="read-window", line_start=3, line_count=1)])
        self.assertEqual(lines[2:], window["operations"][0]["result"]["lines"])
        manifest = evidence.load_manifest(context, full=False)
        draft = draft_for(manifest)
        link = citation(manifest, "merge-preview", "src/legacy.py", 3)
        draft["dependency_coverage"][0]["evidence"] = [link]
        save_draft(context, draft)
        self.assertIn(3, review_readonly.known_citation_bounds(context, manifest, draft).values())
        self.assertTrue(flow.check(root, identifier)["precheck_passed"])
        self.assertEqual(0, flow.finish(root, identifier)[1])

    def test_scope_is_checked_before_readonly_counts_and_policy_is_bound(self):
        root, identifier, context, manifest = self.start()
        path = context / "review-worklist.json"
        saved = path.read_bytes()
        path.write_bytes(b"{}")
        before = flow.job_path(root, identifier).read_bytes()
        with patch.object(subprocess, "Popen", side_effect=AssertionError("Git in summary")):
            with self.assertRaisesRegex(ValueError, "scope"):
                flow.status_summary(root, identifier)
        self.assertEqual(before, flow.job_path(root, identifier).read_bytes())
        path.write_bytes(saved)
        self.assertEqual("git-lf/v1", manifest.pop("line_policy"))
        flow.coordination.atomic(context / "manifest.json", manifest)
        with self.assertRaisesRegex(ValueError, "scope"):
            flow.check(root, identifier)
        # Candidate requests created before line_policy already used LF.
        flow.update(root, identifier, scope_digest=review_worklist.scope_digest(manifest))
        self.assertGreater(flow.status_summary(root, identifier)["counts"]["worklist_remaining"], 0)
        manifest["line_policy"] = "future"
        flow.coordination.atomic(context / "manifest.json", manifest)
        with self.assertRaises(ValueError):
            evidence.load_manifest(context, full=False)

    def test_large_progress_keeps_revision_and_complete_cursor(self):
        root, identifier, context, _ = self.start()
        updates = context / "updates.json"
        progress = {"read_evidence_ids": ["😀" * 128] * 20, "excluded_questions": ["😀" * 256] * 10,
                    "next_action": "😀" * 512, "unread_cursor": "x" * 8190}
        document = {"schema": "ReleaseReviewUpdates/v1", "request_id": identifier,
                    "expected_revision": 0, "update_id": "first", "progress": progress}
        flow.coordination.atomic(updates, document)
        flow.step(root, identifier, [], updates_file=updates)
        response = self.cli(root, identifier, "status", "--summary")
        self.assertTrue(response["summary_truncated"])
        retained = response["review_progress"]
        self.assertEqual((1, 1, False, 20, 10), tuple(retained[k] for k in (
            "revision", "update_count", "pending_update", "read_evidence_count", "excluded_question_count")))
        self.assertEqual(progress["unread_cursor"], retained["unread_cursor"])
        document.update(expected_revision=retained["revision"], update_id="second", progress={"next_action": "continue"})
        flow.coordination.atomic(updates, document)
        self.assertEqual(2, flow.step(root, identifier, [], updates_file=updates)["draft_update"]["revision"])

    def large_review(self):
        root, identifier, context, manifest = self.start()
        draft = draft_for(manifest)
        draft["chain_gaps"] = ["未讀" * 24000]
        save_draft(context, draft)
        return root, identifier, context

    def test_paged_cleanup_flags_survive_every_projection(self):
        root, identifier, context = self.large_review()
        flags = {"private_ref_cleanup_pending": True, "repository_private_ref_cleanup_pending": True}
        flow.update(root, identifier, network_log={**flags, "fetches": ["x" * 30000]})
        with patch.object(review_session, "cleanup_session", side_effect=PermissionError("retry")):
            first = self.cli(root, identifier, "finish")
        self.assertTrue(first["cleanup_pending"])
        for command in ("status", "cancel"):
            with patch("review_sync_refs.recover_request", return_value=False):
                flow.update(root, identifier, private_ref_journal={"id": "a" * 32})
                page = self.cli(root, identifier, command)
            for name in flags:
                self.assertTrue(page["network_log"][name])
        page = self.cli(root, identifier, "status", "--summary")
        while True:
            self.assertTrue(page["cleanup_pending"])
            for name in flags:
                self.assertTrue(page[name])
            if not page.get("next_outcome_cursor"):
                break
            page = self.cli(root, identifier, "status", "--summary", "--outcome-cursor", page["next_outcome_cursor"])

    def test_network_log_and_outcome_have_independent_size_limits(self):
        root, identifier, context, manifest = self.start()
        save_draft(context, draft_for(manifest))
        counts = dict(fetch_attempt_count=1, fetch_success_count=1, requested_ref_count=1, synced_ref_count=1)
        small = {"phase": "complete", "reason": "explicit-remote-branches", "private_ref_cleanup_pending": True,
                 "fetches": [{"fetch_attempt_count": 1, "fetch_success_count": 1, "remote": "origin"}]}
        large = {**small, "detail": '群組"\\\n🗂' * 9000}
        flow.update(root, identifier, network_activity=counts, network_log=large)
        first = self.cli(root, identifier, "finish")
        self.assertFalse(context.exists())
        self.assertTrue(first.get("network_log_paged"))
        self.assertFalse(first.get("outcome_paged"))
        original = flow.status(root, identifier)["review_outcome"]
        for big_outcome in (False, True):
            outcome = {**original, "gaps": ["大型結果" * 12000]} if big_outcome else original
            for big_log in (False, True):
                log = large if big_log else small
                flow.update(root, identifier, network_log=log, review_outcome=outcome)
                for args in (("status",), ("status", "--summary"), ("check",), ("finish",)):
                    with self.subTest(outcome=big_outcome, log=big_log, args=args):
                        page = self.cli(root, identifier, *args)
                        self.assertEqual(counts, page["network_activity"])
                        self.assertEqual(big_log, bool(page.get("network_log_paged")))
                        self.assertEqual(big_outcome, bool(page.get("outcome_paged")))
                        if not big_log:
                            self.assertEqual(log, page["network_log"])
                        else:
                            self.assertTrue(page.get("next_network_log_cursor"))
                if not big_log:
                    continue
                cursor = page["next_network_log_cursor"]
                before = flow.job_path(root, identifier).read_bytes()
                chunks = []
                with patch("git_support.run_git", side_effect=AssertionError("read-only paging invoked Git")):
                    while cursor:
                        item = self.cli(root, identifier, "status", "--summary", "--network-log-cursor", cursor)
                        self.assertEqual(counts, item["network_activity"])
                        self.assertTrue(item["private_ref_cleanup_pending"])
                        self.assertNotIn("outcome_json_chunk", item)
                        chunks.append(item["network_log_json_chunk"])
                        cursor = item["next_network_log_cursor"]
                self.assertGreater(len(chunks), 1)
                self.assertEqual(review_runtime.canonical(log), "".join(chunks).encode())
                self.assertEqual(before, flow.job_path(root, identifier).read_bytes())
        cursor = page["next_network_log_cursor"]
        other = page["next_outcome_cursor"]
        cross_request = {**flow.metadata(root, identifier)[0], "request_id": "different"}
        with self.assertRaises(ValueError):
            flow.review_paging.network_log_page(cross_request, cursor)
        summary = flow.status_summary(root, identifier, outcome_cursor=other)
        self.assertEqual(counts, summary["network_activity"])
        with self.assertRaises(ValueError):
            flow.status_summary(root, identifier, outcome_cursor=cursor)
        for bad in (other, cursor.split(".")[0] + ".999999999999", cursor + "bad"):
            with self.assertRaises(ValueError):
                flow.status_summary(root, identifier, network_log_cursor=bad)
        with self.assertRaises(ValueError):
            flow.status_summary(root, identifier, network_log_cursor=cursor, outcome_cursor=other)
        flow.update(root, identifier, network_log=small)
        with self.assertRaises(ValueError):
            flow.status_summary(root, identifier, network_log_cursor=cursor)
        self.assertIn("outcome_json_chunk", flow.status_summary(root, identifier, outcome_cursor=other))
        old = flow.metadata(root, identifier)[0]
        for key in ("network_activity", "network_log"):
            old.pop(key)
        flow.coordination.atomic(flow.job_path(root, identifier), old)
        legacy = self.cli(root, identifier, "status", "--summary")
        self.assertFalse(legacy["network_log_available"])
        self.assertNotIn("network_activity", legacy)

    def test_old_diagnostics_cannot_break_publication(self):
        root, identifier, context = self.large_review()
        updates = context / "invalid.json"
        flow.coordination.atomic(updates, {"schema": "ReleaseReviewUpdates/v1", "request_id": identifier,
            "expected_revision": 0, "update_id": "bad", "draft_updates": [{"pointer": "/" + "x" * 27000, "value": 0}]})
        invalid = flow.step(root, identifier, [], updates_file=updates)
        self.assertFalse(invalid["complete"])
        self.assertTrue(self.cli(root, identifier, "finish")["publication_complete"])
        self.assertFalse(flow.metadata(root, identifier)[0].get("errors"))
        flow.update(root, identifier, errors=[{"pointer": "y" * 27000}])
        self.assertTrue(self.cli(root, identifier, "status")["publication_complete"])

    def test_verified_interruption_pages_before_finish_recovers_once(self):
        root, identifier, context = self.large_review()
        flow.update(root, identifier, network_log={"phase": "complete", "fetches": [], "detail": "大" * 14000})
        update = flow.update
        def interrupt(*args, **kwargs):
            if kwargs.get("state") == "published":
                raise OSError("interrupted callback")
            return update(*args, **kwargs)
        with patch.object(flow, "update", side_effect=interrupt), self.assertRaisesRegex(OSError, "interrupted"):
            flow.finish(root, identifier)
        self.assertFalse(context.exists())
        for command, code in (("status", 0), ("check", 3)):
            first = self.cli(root, identifier, command, expected=code)
            self.assertFalse(first["publication_complete"])
            log = self.cli(root, identifier, "status", "--summary",
                           "--network-log-cursor", first["next_network_log_cursor"])
            self.assertFalse(log["publication_complete"])
            self.assertTrue(log["network_log_json_chunk"])
            chunks = [first["outcome_json_chunk"]]
            cursor = first["next_outcome_cursor"]
            while cursor:
                page = self.cli(root, identifier, "status", "--summary", "--outcome-cursor", cursor)
                self.assertFalse(page["publication"]["complete"])
                chunks.append(page["outcome_json_chunk"])
                cursor = page["next_outcome_cursor"]
            self.assertEqual(flow.metadata(root, identifier)[0]["review_outcome"], json.loads("".join(chunks)))
        self.assertTrue(self.cli(root, identifier, "finish")["publication_complete"])
        self.assertEqual(1, len(list(self.repo.glob("review-reports/*.md"))))
