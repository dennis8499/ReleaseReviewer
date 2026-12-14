"""Plan fixed-source reads and seed an explicitly unfinished v3 review draft."""
from __future__ import annotations

import hashlib
import json
import re
from functools import cached_property
from pathlib import Path

import evidence as ev
import merge_parent_coverage
import coverage_policy
import resource_rules
import rollout_review

RISK_POLICY = "diff-causality/v1"
SCOPE_POLICY = "review-scope/v1"
LAYOUTS = (None, "engineering-review/v1", "engineering-review/v2")
TECHNICAL_FIELDS = ("explanation", "impact_scope", "engineering_fix")
RISK_PROSE_FIELDS = ("blocking_reason", "trigger", "impact", "recommendation", "scenario", "expected", "actual")
BASELINE_POLICY = "entry-base/v1"
DEFAULT_SUMMARY = "尚未完成本次審查。"


def default_summary(value):
    return isinstance(value, str) and value.strip().rstrip("。.!！") == DEFAULT_SUMMARY.rstrip("。")


def worklist_bytes(manifest):
    worklist = Path(manifest["context_dir"]) / "review-worklist.json"
    ev.require(worklist.is_file() and not worklist.is_symlink(), "Invalid scope worklist.")
    return worklist.read_bytes()


def scope_digest(manifest, *, worklist=None):
    """Seal the fixed inputs independently of draft edits and operation checkpoints."""
    if worklist is None:
        worklist = worklist_bytes(manifest)
    fixed = {key: value for key, value in manifest.items()
             if key not in ("generation", "operations", "repositories")}
    # Snapshot inventories are already bound to the request by snapshot receipts.
    fixed["repositories"] = [{k: v for k, v in record.items() if k != "snapshot"}
                             for record in manifest["repositories"]]
    fixed["worklist_sha256"] = hashlib.sha256(worklist).hexdigest()
    return hashlib.sha256(ev.canonical(fixed)).hexdigest()


def risk_layout_fields(layout):
    if layout == "engineering-review/v2":
        return ("scenario", "expected", "actual")
    return ("scenario",) if layout else ()


def risk_prose(value):
    """A standard inference note alone is not an explanation."""
    return value.replace("依程式推導，未實際重現。", "").strip()


class ValidationIndex:
    """One short-lived index per diagnostic or full validation pass."""
    def __init__(self, manifest):
        self.manifest = manifest
        self.roots = {row["id"]: row for row in manifest.get("diff_roots", [])}

    @cached_property
    def roots_match(self):
        return self.manifest["diff_roots"] == diff_roots(self.manifest)

    @cached_property
    def base_paths(self):
        sources = self.manifest["repositories"][0]["snapshot"]["sources"]
        return {entry["path"] for entry in sources[self.manifest["base_sha"]]["entries"]}

    def selected(self, item):
        identifiers = item.get("diff_roots")
        if not isinstance(identifiers, list):
            return []
        return [self.roots[key] for key in identifiers if isinstance(key, str) and key in self.roots]

    def relation_warning(self, row, evidence, queries):
        # Location and naming are hints. Cross-file callers and aliases are valid.
        paths = {path for root in self.selected(row) for path in (root["path"], root.get("old_path")) if path}
        if not paths:
            return None
        if queries is None:
            base = {e["path"] for e in evidence if e["source"] == "base" and e["repo"] == "entry"}
            if base and paths.isdisjoint(base):
                return ("baseline_relation", "基準引用與所選變更路徑不同，請核對跨檔案因果或改名關係。")
        elif queries:
            terms = set(re.findall(r"[^\W_]+", str(row.get("name", "")).casefold()))
            if not any(terms.intersection(re.findall(r"[^\W_]+", query.casefold())) for query in queries):
                return ("search_relation", "基準搜尋與資源名稱沒有共同詞，請核對別名、定義或等價移動。")
        return None


def validate_risk_baseline(item, manifest, evidence, *, require=ev.require, index=None):
    """Require an explicit base/final judgment; source structure cannot prove a bug."""
    policy = manifest.get("risk_baseline_policy")
    if policy is None:
        return None  # Historical v3 contexts retain their authored contract.
    ev.require(policy == BASELINE_POLICY, "unsupported risk baseline policy")
    reason = item.get("baseline_reason")
    require(isinstance(reason, str) and bool(reason.strip()),
            "baseline_reason 須說明入口 base 與最終版本的差異，以及新增的觸發條件。")
    base = manifest["base_sha"]
    has_base = any(c.get("repo") == "entry" and c.get("source") == "base" and c.get("ref") == base
                   for c in evidence)
    index = index or ValidationIndex(manifest)
    preview = manifest.get("merge_preview") or {}
    final_ref = preview["tree_sha"] if preview.get("status") == "clean" else manifest["head_sha"]
    roots = index.selected(item)
    new_path = any(root["path"] not in index.base_paths and any(
        c.get("repo") == "entry" and c.get("path") == root["path"] and c.get("ref") == final_ref
        for c in evidence) for root in roots)
    require(has_base or new_path, "程式風險須附入口 base 證據，或固定 catalog 可證實的新增路徑。")
    return reason.strip()


def comparison_scopes(manifest):
    if coverage_policy.ancestor_noop(manifest):
        return []
    head = ("head", manifest["head_sha"])
    scopes = [(manifest["changed_files"], ("merge-base", manifest["diff_base"]), head)]
    preview = manifest.get("merge_preview") or {}
    if preview.get("status") == "clean":
        merged = ("merge-preview", preview["tree_sha"])
        scopes += [(preview["changed_files"], head, merged),
                   (manifest["release_changes"], ("base", manifest["base_sha"]), merged)]
    return scopes


def diff_roots(manifest):
    result = []
    for changes, before, after in comparison_scopes(manifest):
        for change in changes:
            result.append({"id": f"DIFF-{len(result) + 1:03}", "path": change["path"],
                           "old_path": change.get("old_path"), "status": change["status"],
                           "before": {"source": before[0], "ref": before[1]},
                           "after": {"source": after[0], "ref": after[1]}})
    return result


def validate_diff_roots(item, manifest, evidence, *, require=ev.require, index=None):
    """Every extension points back to a captured code change, even across peers."""
    roots = manifest.get("diff_roots")
    if roots is None:  # Older v3 contexts keep their original contract.
        return []
    index = index or ValidationIndex(manifest)
    require(index.roots_match, "固定 Diff 起點與變更範圍不符。")
    by_id = index.roots
    identifiers = item.get("diff_roots")
    require(isinstance(identifiers, list) and bool(identifiers) and all(
        isinstance(value, str) and value in by_id for value in identifiers),
        "延伸項目須連回本次固定 Diff 起點。")
    require(len(identifiers) == len(set(identifiers)), "Diff 起點不能重複。")
    require(isinstance(item.get("diff_reason"), str) and item["diff_reason"].strip(),
            "延伸項目須說明與固定 Diff 的因果關係。")
    return identifiers


def risk_root_candidates(manifest, evidence, roots=None):
    positions = {(item["path"], item["ref"]) for item in evidence if item["repo"] == "entry"}
    return [root for root in (manifest.get("diff_roots", []) if roots is None else roots)
            if (root.get("old_path") or root["path"], root["before"]["ref"]) in positions
            or (root["path"], root["after"]["ref"]) in positions]


def validate_risk_links(item, manifest, evidence, *, require=ev.require, index=None):
    """Check structural Diff links and fixed-source absence; never infer a bug."""
    index = index or ValidationIndex(manifest)
    identifiers = validate_diff_roots(item, manifest, evidence, require=require, index=index)
    roots = index.selected(item)

    def before_path(root):
        return root.get("old_path") or root["path"]

    require(bool(risk_root_candidates(manifest, evidence, roots)),
            "程式風險須引用所選 Diff 起點的新舊版本位置。")
    absence = item.get("final_absence", [])
    require(isinstance(absence, list), "final_absence 必須是陣列。")
    preview = manifest.get("merge_preview") or {}
    final = ("merge-preview", preview["tree_sha"]) if preview.get("status") == "clean" else ("head", manifest["head_sha"])
    entries = ev.repository(manifest, "entry")["snapshot"]["sources"][final[1]]["entries"]
    for proof in absence:
        require(isinstance(proof, dict) and proof.get("repo") == "entry"
                and (proof.get("source"), proof.get("ref")) == final and ev.safe_path(proof.get("path")),
                "final_absence 須指定最終固定來源與安全路徑。")
        path = proof["path"]
        require(not any(entry["path"] == path for entry in entries), "最終版本仍包含聲稱不存在的路徑。")
        require(any((root["status"].startswith("D") or root.get("old_path")) and before_path(root) == path
                    and any(c.get("repo") == "entry" and c.get("path") == path
                            and c.get("ref") == root["before"]["ref"] for c in evidence)
                    for root in roots), "刪除或改名缺失須附固定 Diff 舊版位置。")
    return identifiers, absence


def expected_coverage(manifest):
    expected = {}
    for changes, before, after in comparison_scopes(manifest):
        for change in changes:
            path = change["path"]
            ev.require(ev.safe_path(path), "變更清單包含無法安全引用的路徑。")
            pair = before if change["status"].startswith("D") else after
            expected.setdefault(path, set()).add(pair)
            old = change.get("old_path")
            if old:
                ev.require(ev.safe_path(old), "變更清單包含無法安全引用的舊路徑。")
                expected.setdefault(old, set()).add(before)
    return expected


def prepare(manifest):
    """Only infer identities and required sources, never semantic review status."""
    requests, metadata, visited = [], [], set()

    def add(change, pair, path, *, old=False):
        ev.require(ev.safe_path(path), "待讀清單包含無法安全引用的路徑。")
        source, ref = pair
        key = (source, ref, path)
        if key in visited:
            return
        visited.add(key)
        mode = change.get("old_mode" if old else "new_mode")
        request = {"action": "read", "repo": "entry", "source": source, "ref": ref, "path": path}
        if change.get("binary") or mode == "160000":
            metadata.append({**request, "reason": "二進位或 submodule，須保留內容審查缺口。"})
        else:
            requests.append(request)

    for changes, before, after in comparison_scopes(manifest):
        for change in changes:
            status = change["status"]
            if not status.startswith("A"):
                add(change, before, change.get("old_path") or change["path"], old=True)
            if not status.startswith("D"):
                add(change, after, change["path"])

    parent_views = []
    required = {(view["commit"], view["parent"]): set(view["paths"])
                for view in manifest.get("required_merge_views", [])}
    for merge in manifest["merge_commits"]:
        for view in merge["parent_views"]:
            parent_views.append({"commit": merge["sha"], "parent": view["sha"],
                                 "position": view["position"], "changes": view["changes"]})
            # Older contexts do not have this policy and retain their original reads.
            selected = required.get((merge["sha"], view["sha"]))
            if "required_merge_views" in manifest and selected is None:
                continue
            for change in view["changes"]:
                if selected is not None and not selected.intersection((change.get("path"), change.get("old_path"))):
                    continue
                if not change["status"].startswith("A"):
                    add(change, ("merge-parent", view["sha"]), change.get("old_path") or change["path"], old=True)

    metadata_paths = {item["path"] for item in metadata}
    coverage = [{"path": path, "status": "not-reviewed", "reason": "尚未完成語意審查。",
                 "evidence": [] if path in metadata_paths else [
                     {"repo": "entry", "source": source, "ref": ref, "path": path}
                     for source, ref in sorted(pairs)]}
                for path, pairs in expected_coverage(manifest).items()]
    worklist = {"schema": "ReleaseReviewWorklist/v1", "requests": requests,
                "metadata_only": metadata, "required_coverage": coverage,
                "merge_parent_views": parent_views, "diff_roots": manifest.get("diff_roots", [])}
    categories = resource_rules.dependency_categories(manifest)
    draft = {"schema": "ReleaseReviewDraft/v3", "report_layout": "engineering-review/v2", "summary": DEFAULT_SUMMARY,
             **({"risk_causality_policy": manifest["risk_causality_policy"]} if manifest.get("risk_causality_policy") else {}),
             **({"risk_baseline_policy": manifest["risk_baseline_policy"]} if manifest.get("risk_baseline_policy") else {}),
             "merge_parent_review": merge_parent_coverage.unfinished(manifest.get("required_merge_views", [])),
             "coverage": coverage, "code_risks": [], "config_changes": [], "db_changes": [],
             "external_changes": [], "functional_chain": [], "chain_gaps": [],
             "supporting_coverage": [
                 {"repo": repo["id"], "status": "not-reviewed", "reason": repo.get("reason") or "尚未追查固定關聯來源。",
                  "searches": [], "evidence": []}
                 for repo in manifest["repositories"] if repo["role"] == "supporting"],
             "dependency_coverage": [
                 {"kind": kind, "status": "not-reviewed", "reason": "尚未核對此類依賴。", "evidence": []}
                 for kind in categories],
             "next_steps": ["完成固定變更、功能鏈與依賴語意審查，再由負責人核對實際環境。"],
             "tests_executed": [], "tests_not_executed": ["本次未執行專案測試、部署或環境連線。"],
             "limitations": []}
    if "api" in categories:
        draft["api_changes"] = []
    if manifest.get("previous_review"):
        worklist["previous_review"] = manifest["previous_review"]
        draft["history_reviews"] = []
    pairs = rollout_review.required(manifest)
    if pairs:
        worklist["rollout_pairs"] = pairs
        draft["rollout_checks"] = [{"id": p["id"], "status": "not-reviewed",
                                    "reason": "尚未核對聯合上版版本。", "evidence": []} for p in pairs]
    if manifest.get("release_candidates"):
        worklist["release_candidates"] = manifest["release_candidates"]
        draft["candidate_reviews"] = []
    return worklist, draft


def write_worklist(context: Path, manifest):
    worklist, draft = prepare(manifest)
    for name, data in (("review-worklist.json", worklist), ("review-result-draft.json", draft)):
        with (context / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    owner_path = context / ".release-reviewer-owned.json"
    if owner_path.is_file():
        try:
            owner = json.loads(owner_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            owner = {}
        identifier = owner.get("request_id") if owner.get("schema") == "release-reviewer-session/v2" else None
        if isinstance(identifier, str) and len(identifier) == 32:
            progress = {"schema": "ReleaseReviewProgress/v1", "request_id": identifier,
                        "revision": 0,
                        "progress": {"read_evidence_ids": [], "unread_cursor": None,
                                     "excluded_questions": [], "next_action": ""},
                        "applied_updates": {}}
            with (context / "review-progress.json").open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(progress, ensure_ascii=False, indent=2) + "\n")
