#!/usr/bin/env python3
"""Capture explicit Git refs for a self-contained Release Reviewer session."""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from datetime import datetime, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_support as git
import evidence
import group_context
import review_session
import review_worklist
import resource_rules
import release_candidates
import frozen_evidence
import review_runtime
import review_paging
import merge_parent_coverage
import coverage_policy

SCHEMA = "ReleaseReviewContext/v3"
SUMMARY_SCHEMA = "ReleaseReviewCaptureSummary/v1"


def capture_summary(manifest: dict) -> dict:
    """Project saved metadata without changing the canonical manifest or evidence."""
    context = Path(manifest["context_dir"])
    worklist = json.loads((context / "review-worklist.json").read_text(encoding="utf-8"))
    identity = ("generated_at", "repo", "project", "report_root", "base_input", "head_input",
                "base_resolved_ref", "head_resolved_ref", "base_sha", "head_sha", "merge_base",
                "diff_base", "mode", "scope", "entry_repo", "repositories", "review_scope",
                "working_tree_unchanged", "fetches", "context_gaps", "context_complete",
                "context_dir", "git_timeout", "snapshot_policy", "capture_completed_at", "workspace_instructions", "diff_roots")
    preview = manifest["merge_preview"]
    files = {"manifest": "manifest.json", "worklist": "review-worklist.json",
             "draft": "review-result-draft.json", "diff": "diff.patch",
             "merge_output": "merge-output.txt"}
    if preview["status"] == "clean":
        files["release_diff"] = "release.patch"
    return {
        "schema": SUMMARY_SCHEMA, "context_schema": manifest["schema"],
        "skill_version": (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip(),
        **{key: manifest[key] for key in identity},
        **{key: manifest[key] for key in ("coverage_policy", "release_inventory_policy", "network_activity", "network_log")
           if key in manifest},
        "merge_preview": {key: preview[key] for key in ("status", "tree_sha")},
        "counts": {"repositories": len(manifest["repositories"]),
                   "changed_files": len(manifest["changed_files"]),
                   "release_changes": len(manifest["release_changes"]),
                   "merge_preview_changed_files": len(preview["changed_files"]),
                   "merge_commits": len(manifest["merge_commits"]),
                   "read_requests": len(worklist["requests"]),
                   "metadata_only": len(worklist["metadata_only"]),
                   "required_coverage": len(worklist["required_coverage"]),
                   "merge_parent_views": len(worklist["merge_parent_views"])},
        "files": {key: str(context / value) for key, value in files.items()},
    }


def capture_summary_v2(manifest: dict) -> dict:
    """Compact catalog; complete tree inventories remain in the manifest."""
    result = capture_summary(manifest)
    result["schema"] = "ReleaseReviewCaptureSummary/v2"
    result["repositories"] = []
    for record in manifest["repositories"]:
        projected = {key: value for key, value in record.items() if key not in ("snapshot", "validation_receipt")}
        snapshot = record.get("snapshot")
        if snapshot:
            projected["snapshot"] = {key: value for key, value in snapshot.items() if key != "sources"}
            projected["sources"] = {ref: {"tree": source["tree"], "file_count": len(source["entries"])}
                                    for ref, source in snapshot["sources"].items()}
        result["repositories"].append(projected)
    return result


def worktree_fingerprint(repo: Path, *, no_fsmonitor=False) -> str:
    """Hash the index, HEAD and saved files without following file symlinks."""
    digest = hashlib.sha256()
    digest.update(str(git.run_git(repo, ["rev-parse", "HEAD"])).encode())
    index = git.git_path(repo, "index")
    digest.update(index.read_bytes() if index.exists() else b"no-index")
    # Limit the override to index enumeration. Never write local/global Git config.
    prefix = ["-c", "core.fsmonitor=false"] if no_fsmonitor else []
    tracked = set(str(git.run_git(repo, [*prefix, "ls-files", "-z"])).split("\0"))
    paths = str(git.run_git(repo, [*prefix, "ls-files", "-co", "--exclude-standard", "-z"]))
    for relative in sorted(set(paths.split("\0")) - {""}):
        if relative.startswith("review-reports/") and relative not in tracked:
            continue
        path = repo / relative
        digest.update(relative.encode("utf-8", errors="surrogateescape") + b"\0")
        if path.is_symlink():
            digest.update(os.readlink(path).encode("utf-8", errors="surrogateescape"))
        elif path.is_file():
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        elif path.is_dir():
            digest.update(b"directory-or-gitlink")
        else:
            digest.update(b"missing")
        digest.update(b"\0")
    return digest.hexdigest()


def preflight_sources(session: Path, catalog: list[dict]) -> list[str]:
    """Check predictable local source/output failures before any explicit fetch."""
    gaps = []
    for record in catalog:
        if record["status"] != "captured":
            continue
        try:
            source = Path(record["path"])
            object_format = str(git.run_git(source, ["rev-parse", "--show-object-format"])).strip()
            frozen_evidence.require(object_format in {"sha1", "sha256"}, "不支援的 Git 物件格式。")
            objects = git.git_path(source, "objects")
            with os.scandir(objects) as entries:
                next(entries, None)
            if record.get("ref"):
                git.run_git(source, ["cat-file", "-e", record["ref"] + "^{tree}"])
            frozen_evidence.owned_path(session, f"repos/{record['id']}/snapshot.git").mkdir(parents=True)
        except (OSError, ValueError, git.ReviewContextError) as exc:
            if record["role"] == "entry":
                raise
            record.update(status="unavailable", reason=str(exc), ref=None)
            gaps.append(f"{record['name']} 關聯快照未完成：{exc}")
    frozen_evidence.owned_path(session, "objects").mkdir()
    return gaps


def capture_ancestor_path(repo: Path, base: str, head: str) -> list[str]:
    """Find one local parent path, then check the original commit bodies."""
    if base == head:
        return [base]
    raw = str(git.run_git(repo, ["rev-list", "--ancestry-path", "--parents", f"{head}..{base}"]))
    graph = {}
    for line in raw.splitlines():
        row = line.split()
        frozen_evidence.require(row and all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", item) for item in row),
                                "無法取得可靠的祖先 commit 路徑。")
        frozen_evidence.require(row[0] not in graph, "祖先 commit 圖包含重複節點。")
        graph[row[0]] = row[1:]
    queue, child = deque([base]), {base: None}
    while queue and head not in child:
        current = queue.popleft()
        for parent in graph.get(current, []):
            if parent not in child and (parent == head or parent in graph):
                child[parent] = current
                queue.append(parent)
    frozen_evidence.require(head in child, "無法取得從基礎版本到比較版本的祖先 commit 路徑。")
    path, current = [], head
    while current is not None:
        path.append(current)
        current = child[current]
    path.reverse()
    # rev-list can simplify parents; verify original bodies in one local process.
    bodies = git.run_git(repo, ["cat-file", "--batch"], binary=True,
                         input_bytes=("\n".join(path) + "\n").encode("ascii"))
    coverage_policy.validate_commit_path(bodies, path, "sha1" if len(base) == 40 else "sha256")
    return path


def build_manifest(args: argparse.Namespace) -> dict:
    activity_token = git.NETWORK_ACTIVITY.set(git.empty_network_activity())
    log_token = git.NETWORK_LOG.set(git.empty_network_log())
    phase_token = git.CAPTURE_PHASE.set("local-preflight")
    remote_token = git.CAPTURE_REMOTES.set(git.CAPTURE_REMOTES.get() or {})
    try:
        return _build_manifest(args)
    except (OSError, ValueError, git.ReviewContextError) as exc:
        exc.phase = git.CAPTURE_PHASE.get()
        exc.network_activity = git.network_activity()
        exc.network_log = git.network_log()
        raise
    finally:
        git.NETWORK_ACTIVITY.reset(activity_token)
        git.NETWORK_LOG.reset(log_token)
        git.CAPTURE_PHASE.reset(phase_token)
        git.CAPTURE_REMOTES.reset(remote_token)


def _build_manifest(args: argparse.Namespace) -> dict:
    import review_coordinator as coordination
    from review_sync_refs import PrivateRefs
    capture_started_at = datetime.now(timezone.utc).isoformat()
    timeout = args.git_timeout
    if not math.isfinite(timeout) or timeout <= 0:
        raise git.ReviewContextError("--git-timeout 必須是正數。")
    token = git.GIT_TIMEOUT_SECONDS.set(timeout)
    session = None
    succeeded = False
    journal = None
    pinned: dict[tuple[str, str], tuple[str, str | None]] = {}
    try:
        raw_workspace = Path(args.workspace).expanduser().absolute()
        if raw_workspace.exists() and group_context.is_link(raw_workspace):
            raise git.ReviewContextError("工作區根目錄不能是連結。")
        workspace = git.normalize_path(args.workspace)
        workspace_file = git.normalize_path(args.workspace_file) if args.workspace_file else None
        if workspace_file and not workspace_file.is_file():
            raise git.ReviewContextError(f"找不到 workspace：{workspace_file}")
        if not workspace.is_dir():
            raise git.ReviewContextError("無法辨識工作區報告根目錄；請確認目前 VSCode 工作區。")
        prepared_discovery = getattr(args, "_prepared_discovery", None)
        if prepared_discovery is None:
            repositories, discovery_gaps = group_context.discover(workspace, workspace_file)
            repo = group_context.choose(repositories, workspace, args.project)
        else:
            repositories, discovery_gaps, repo = prepared_discovery
        report_root = repo / "review-reports"
        catalog, catalog_gaps = group_context.catalog(repositories, repo, args.workspace_context_json)
        # Validate both namespaces before any remote operation. Tags/revisions never fetch.
        base_ref = group_context.branch_ref(repo, args.base)
        head_ref = group_context.branch_ref(repo, args.head)
        if git.is_shallow_repository(repo):
            raise git.ReviewContextError("合併前審查需要完整歷史；請先取得完整歷史。")
        for label, raw, reference in (("基礎版本", args.base, base_ref), ("比較版本", args.head, head_ref)):
            if git.remote_target_for_ref(repo, raw) is None and not git.verified_commit(repo, reference):
                raise git.ReviewContextError(f"找不到{label}（本機分支）：{raw}；不會連線或改用其他同名版本。")
        git.capture_phase("session-preflight")
        prepared = getattr(args, "_prepared_context", None)
        session = review_session.validate_session(prepared) if prepared else review_session.create_session(args.context_dir)
        git.capture_phase("output-preflight")
        frozen_evidence.require(not any(session.resolve().is_relative_to(path.resolve()) for path in repositories),
                                "--context-dir 必須位於所有 repository 外。")
        workspace_instructions = frozen_evidence.capture_workspace_instructions(
            session, git.workspace_roots(workspace, workspace_file), repositories)
        catalog_gaps.extend(preflight_sources(session, catalog))
        started = time.perf_counter()
        before = worktree_fingerprint(repo, no_fsmonitor=args.no_fsmonitor)
        first_scan = time.perf_counter() - started
        if any(git.remote_target_for_ref(repo, value) for value in (args.base, args.head)):
            active = coordination.ACTIVE.get()
            journal = PrivateRefs(repo, active.identifier if active else None)
            if active:
                active.phase(git.CAPTURE_PHASE.get(), private_ref_journal={
                    "id": journal.identifier, "scope_sha256": journal.scope_sha256})
            if not journal.recover():
                git.NETWORK_LOG.get()["repository_private_ref_cleanup_pending"] = True
        fetches = git.fetch_inputs(repo, [args.base, args.head], True, pinned=pinned, journal=journal)
        git.capture_phase("ref-pinning")
        def pinned_commit(raw, reference):
            target = git.remote_target_for_ref(repo, raw)
            if target:
                return pinned[(target.remote, target.branch)][1]
            return git.verified_commit(repo, reference)

        base, head = pinned_commit(args.base, base_ref), pinned_commit(args.head, head_ref)
        for label, sha, raw in (("基礎版本", base, args.base), ("比較版本", head, args.head)):
            if not sha:
                raise git.ReviewContextError(f"找不到{label}：{raw}；不會改用其他同名版本。")
        if git.is_shallow_repository(repo):
            raise git.ReviewContextError("合併前審查需要完整歷史；請先取得完整歷史。")
        code, output, error = git.run_git_capture(repo, ["merge-base", "--all", base, head])
        if code not in (0, 1):
            raise git.ReviewContextError(f"無法取得共同起點：{error}")
        ancestors = output.splitlines()
        if len(ancestors) != 1:
            raise git.ReviewContextError("合併前審查需要唯一共同起點；不會自動改用直接比較。")
        merge_base = ancestors[0] if len(ancestors) == 1 else None
        diff_base = merge_base
        git.capture_phase("snapshot-capture")
        changes = git.collect_changes(repo, diff_base, head)
        (session / "diff.patch").write_bytes(git.run_git(
            repo, ["diff", *git.DIFF_FLAGS, "--binary", "--find-renames",
                   "--find-copies", diff_base, head, "--"], binary=True))
        gaps = discovery_gaps + catalog_gaps
        # New objects are written only inside the owned temporary session.
        preview, preview_env = git.create_merge_preview(repo, base, head, merge_base, session)
        preview.pop("env", None)
        preview.pop("manifest_info", None)
        preview["object_directory"] = "objects"
        (session / "merge-output.txt").write_text(preview["detail"], encoding="utf-8")
        if preview["status"] != "clean":
            gaps.append("無法取得乾淨的合併預覽：" + preview["status"])
            release_changes = []
        else:
            release_changes = git.collect_changes(repo, base, preview["tree_sha"], env=preview_env)
            (session / "release.patch").write_bytes(git.run_git(
                repo, ["-c", "diff.suppressBlankEmpty=false", "diff", "--no-color", *git.DIFF_FLAGS,
                       "--src-prefix=a/", "--dst-prefix=b/", "--binary", "--find-renames",
                       "--find-copies", base, preview["tree_sha"], "--"],
                binary=True, env=preview_env))
        all_changes = changes + release_changes + (preview or {}).get("changed_files", [])
        for item in all_changes:
            if "160000" in (item.get("old_mode"), item.get("new_mode")):
                gaps.append(f"僅取得 submodule 版本指標，未審查內部內容：{item['path']}")
        started = time.perf_counter()
        unchanged = before == worktree_fingerprint(repo, no_fsmonitor=args.no_fsmonitor)
        metrics = git.CAPTURE_METRICS.get()
        if metrics is not None:
            metrics["worktree_scan"] = {"fsmonitor_disabled": args.no_fsmonitor, "before_seconds": first_scan,
                                        "after_seconds": time.perf_counter() - started}
        if not unchanged:
            gaps.append("擷取期間偵測到本機工作檔、HEAD 或暫存區異動。")
        merge_commits = git.merge_commit_records(repo, diff_base, head)
        entry_refs = [base, head, merge_base] + [p for m in merge_commits for p in m["parents"]]
        if preview.get("tree_sha"):
            entry_refs.append(preview["tree_sha"])
        ancestor_path = None
        if head == merge_base and not changes and not release_changes and preview["status"] == "clean":
            git.capture_phase("ancestor-proof")
            base_tree = str(git.run_git(repo, ["rev-parse", f"{base}^{{tree}}"])).strip()
            if preview["tree_sha"] == base_tree:
                ancestor_path = capture_ancestor_path(repo, base, head)
            git.capture_phase("snapshot-capture")
        if ancestor_path is None:
            frozen_evidence.seal(session, catalog[0], entry_refs, env=preview_env)
        else:
            frozen_evidence.seal(session, catalog[0], entry_refs, env=preview_env,
                                 extra_commit_objects=ancestor_path)
        for item in catalog[1:]:
            if item["status"] != "captured":
                continue
            try:
                refs = [item["ref"]]
                if "rollout" in item:
                    refs.append(item["rollout"]["current"])
                frozen_evidence.seal(session, item, refs)
            except (OSError, ValueError, git.ReviewContextError) as exc:
                item.update(status="unavailable", reason=str(exc), ref=None)
                item.pop("snapshot", None)
                item.pop("instructions", None)
                gaps.append(f"{item['name']} 關聯快照未完成：{exc}")
        manifest = {
            "schema": SCHEMA,
            "generated_at": capture_started_at,
            "repo": str(repo), "project": repo.name,
            "report_root": str(report_root),
            "base_input": args.base, "head_input": args.head,
            "base_resolved_ref": base_ref, "head_resolved_ref": head_ref,
            "base_sha": base, "head_sha": head, "merge_base": merge_base,
            "diff_base": diff_base, "mode": "merge",
            "scope": "group" if len(repositories) > 1 or not git.has_git_marker(workspace) else "repository",
            "entry_repo": "entry", "repositories": catalog,
            "review_scope": "committed", "working_tree_unchanged": unchanged,
            "fetches": fetches, "changed_files": changes,
            "network_activity": git.network_activity(), "network_log": git.network_log(), "coverage_policy": "ancestor-noop/v1",
            "risk_causality_policy": review_worklist.RISK_POLICY,
            "risk_baseline_policy": review_worklist.BASELINE_POLICY,
            "release_inventory_policy": resource_rules.RELEASE_INVENTORY_POLICY,
            "release_changes": release_changes, "merge_preview": preview,
            "merge_commits": merge_commits,
            "context_gaps": sorted(set(gaps)), "context_complete": not gaps,
            "context_dir": str(session), "git_timeout": timeout,
            "snapshot_policy": frozen_evidence.POLICY,
            "scope_policy": review_worklist.SCOPE_POLICY,
            "evidence_policy": review_paging.RECEIPT_POLICY,
            "line_policy": evidence.GIT_LINES,
            "validation_policy": frozen_evidence.RECEIPT_POLICY,
            "capture_completed_at": datetime.now(timezone.utc).isoformat(),
            "workspace_instructions": workspace_instructions,
        }
        if ancestor_path is not None:
            manifest["ancestor_path"] = ancestor_path
        git.capture_phase("manifest-finalize")
        if getattr(args, "_previous_review", None):
            manifest["previous_review"] = args._previous_review
        if preview["status"] == "clean" and release_changes:
            with (session / "release.patch").open("rb") as patch:
                candidates = release_candidates.scan(release_changes, patch)
            if candidates:
                manifest["release_candidates"] = candidates
        manifest["diff_roots"] = review_worklist.diff_roots(manifest)
        manifest["merge_parent_policy"] = merge_parent_coverage.POLICY
        manifest["required_merge_views"] = merge_parent_coverage.required(
            release_changes if preview["status"] == "clean" else changes, merge_commits,
            {entry["path"] for entry in catalog[0]["snapshot"]["sources"][preview["tree_sha"] if preview["status"] == "clean" else head]["entries"] if entry["kind"] == "blob"})
        if journal:
            if not journal.close():
                git.NETWORK_LOG.get()["private_ref_cleanup_pending"] = True
            journal = None
            manifest["network_log"] = git.network_log()
        review_runtime.save_manifest(session, manifest)
        review_worklist.write_worklist(session, manifest)
        succeeded = True
        return manifest
    finally:
        try:
            if journal and not journal.close():
                git.NETWORK_LOG.get()["private_ref_cleanup_pending"] = True
        finally:
            git.GIT_TIMEOUT_SECONDS.reset(token)
            if session and not succeeded:
                review_session.cleanup_session(session)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--workspace-file")
    parser.add_argument("--project", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--workspace-context-json", type=json.loads, default={})
    parser.add_argument("--context-dir")
    parser.add_argument("--no-fsmonitor", action="store_true")
    parser.add_argument("--git-timeout", type=float, default=180.0)
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--summary-v2", action="store_true", help="Compact catalog without full tree inventories")
    parser.add_argument("--summary", action="store_true",
                        help="Return capture identity, scope counts and saved evidence paths; keep the full manifest on disk")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        result = build_manifest(args)
    except (OSError, ValueError, git.ReviewContextError) as exc:
        print(f"release-reviewer: {exc}", file=sys.stderr)
        hint = getattr(exc, "hint", None)
        if hint:
            print(f"release-reviewer: 建議：{hint}", file=sys.stderr)
        print("release-reviewer: diagnostic: " + json.dumps(git.capture_diagnostic(exc), ensure_ascii=False),
              file=sys.stderr)
        return 2
    if args.summary or args.summary_v2:
        try:
            result = capture_summary_v2(result) if args.summary_v2 else capture_summary(result)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            review_session.cleanup_session(Path(result["context_dir"]))
            print(f"release-reviewer: {exc}", file=sys.stderr)
            print("release-reviewer: diagnostic: " + json.dumps(
                {"phase": "capture-summary", "network_activity": result["network_activity"],
                 "network_log": result.get("network_log")}, ensure_ascii=False),
                file=sys.stderr)
            return 2
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
