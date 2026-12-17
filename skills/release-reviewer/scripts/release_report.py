#!/usr/bin/env python3
"""Validate source citations and publish one consistent release review report."""
from __future__ import annotations

import argparse
import base64
import errno
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import evidence as ev
import chain_review
import resource_rules
import release_candidates
import rollout_review
import review_history
import review_session
import review_worklist
import merge_parent_coverage
import coverage_policy
from review_worklist import expected_coverage, risk_prose
from review_redaction import configuration_key, multiline_bearer_lines, redact

PRIORITIES = ("P0", "P1")
from resource_rules import CONFIG_STATUSES
LABELS = {"P0": "立即處理", "P1": "上版前修正"}
ASSESSMENTS = {"blocked": "存在已確認阻擋", "incomplete": "檢查未完成",
               "pending-confirmation": "待核對上版條件", "no-blockers-found": "已檢查範圍未發現阻擋"}
CHECKLIST_START = "<!-- release-checklist:start -->"
CHECKLIST_END = "<!-- release-checklist:end -->"


class DraftValidationError(ValueError):
    """A draft field or citation can be repaired without replacing frozen sources."""

    def __init__(self, message, *, code="full_validation", pointer=""):
        super().__init__(message)
        self.code, self.pointer = code, pointer


class DraftInputError(DraftValidationError):
    """The author-controlled draft file cannot yet be read as UTF-8 JSON."""


class PublicationIOError(OSError):
    """A destination write failed before a report was committed."""

    def __init__(self, error, path, stage):
        super().__init__(str(error))
        self.path, self.stage = str(path), stage


def raise_publication_error(error, path, stage):
    if (isinstance(error, PermissionError)
            or error.errno in {errno.EACCES, errno.EPERM, errno.EBUSY, errno.ETXTBSY}
            or getattr(error, "winerror", None) in {5, 32, 33}):
        raise PublicationIOError(error, path, stage) from error
    raise error


def draft_require(condition, message):
    if not condition:
        raise DraftValidationError(message)


def text(value, label):
    draft_require(isinstance(value, str) and bool(value.strip()), f"{label} 必須是非空白文字。")
    return value.strip()


def strings(value, label):
    draft_require(isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value),
               f"{label} 必須是文字陣列。")
    return value


def validate_citations(items, manifest, context, *, snapshots=None, analyses=None, all_sources=False,
                       require_ranges=False):
    draft_require(isinstance(items, list), "evidence 必須是陣列。")
    snapshots = {} if snapshots is None else snapshots
    analyses = {} if analyses is None else analyses
    cache = ev._cache(manifest, context)
    indexes = cache["path_indexes"] if cache is not None else {}
    catalog = {r["id"]: r for r in manifest["repositories"]}
    cleaned = []
    for item in items:
        draft_require(isinstance(item, dict), "證據必須是物件。")
        source = item.get("source")
        repo = item.get("repo")
        draft_require(isinstance(repo, str) and bool(repo.strip()), "v3 證據必須含非空白 Repo 身分。")
        ref = item.get("ref")
        path = item.get("path")
        draft_require(isinstance(ref, str) and ev.SHA.fullmatch(ref), "證據必須含完整 SHA。")
        draft_require(ev.safe_path(path), "證據路徑必須是安全的 Repo 相對路徑。")
        draft_require(repo in catalog, "證據 Repo 不在固定 catalog。")
        draft_require(isinstance(source, str) and source in {
            "base", "head", "merge-base", "merge-preview", "merge-parent", *rollout_review.SOURCES}, "未知的證據來源。")
        draft_require((repo == "entry") == (source not in rollout_review.SOURCES), "證據來源與 Repo 角色不符。")
        fixed = {"base": manifest["base_sha"], "head": manifest["head_sha"],
                 "merge-base": manifest.get("merge_base")}
        if source == "merge-preview":
            preview = manifest.get("merge_preview") or {}
            draft_require(preview.get("status") == "clean", "沒有可用的乾淨合併預覽。")
            reference = preview.get("tree_sha")
        elif source == "merge-parent":
            parents = {p for merge in manifest["merge_commits"] for p in merge["parents"]}
            draft_require(ref in parents, "merge-parent 版本不在固定紀錄內。")
            reference = ref
        elif source in rollout_review.SOURCES:
            draft_require(catalog[repo]["status"] == "captured", "關聯 Repo 沒有固定版本。")
            reference = rollout_review.peer_ref(catalog[repo], source)
            draft_require(reference is not None, "關聯 Repo 沒有這個指定版本。")
        else:
            reference = fixed[source]
        ev.require(isinstance(reference, str) and ev.SHA.fullmatch(reference), "固定來源版本無效。")
        draft_require(ref == reference, "證據 SHA 與固定來源不符。")
        draft_require(ev.catalog_blob(catalog[repo], ref, path, indexes) is not False,
                      "證據路徑不在指定版本的檔案清單內。")
        # Source resolution and Git failures remain fatal; only the draft checks above
        # are repairable. The evidence cache repeats source/ref/path checks on hits.
        metadata = ev.blob_metadata(manifest, context, source, path, ref, repo)
        content = metadata["content"]
        start, end = item.get("line_start"), item.get("line_end")
        if start is not None or end is not None:
            draft_require(type(start) is int and type(end) is int and 1 <= start <= end,
                       "證據行號必須為有效的正整數區間。")
            draft_require(not metadata["binary"], "二進位證據不能引用文字行號。")
            draft_require(end <= metadata["line_count"], f"證據行號超出固定檔案：{path}")
        if require_ranges and not metadata["binary"] and metadata["line_count"]:
            draft_require(start is not None and end is not None,
                          "新草稿的非空文字問題證據須指定 line_start／line_end。")
        citation = {"repo": repo, "source": source, "ref": ref, "path": path,
                    "content_sha256": metadata["content_sha256"],
                    **({"line_start": start, "line_end": end} if start is not None else {})}
        if (source == "merge-preview" or all_sources) and not metadata["binary"]:
            key = (repo, source, ref, path, start, end)
            if key not in snapshots:
                policy = ev.line_policy(manifest)
                analysis_key = (metadata["content_sha256"], policy, preview_classification(path))
                if analysis_key not in analyses:
                    analyses[analysis_key] = preview_analysis(content, path, policy=policy)
                snapshots[key] = preview_snapshot(content, path, start, end, analysis=analyses[analysis_key], policy=policy)
            citation.update(snapshots[key])
            if all_sources and "excerpt" not in citation and "snapshot_note" not in citation:
                if not metadata["line_count"]:
                    citation["snapshot_note"] = "固定檔案為空檔（0 行），未擷取程式片段。"
                else:
                    draft_require(not require_ranges, "新草稿的非空文字問題證據須指定 line_start／line_end。")
                    citation["snapshot_note"] = "未指定行號範圍，未擷取程式片段。"
        elif all_sources and metadata["binary"]:
            citation["snapshot_note"] = "二進位檔案，僅保留中繼資料及內容 SHA-256。"
        cleaned.append(citation)
    return cleaned



def preview_classification(path):
    suffix = Path(path).suffix.lower()
    if suffix in {".pem", ".key", ".pfx", ".p12"}:
        return "private"
    if suffix == ".json":
        return "json"
    if suffix == ".xml":
        return "xml"
    if suffix in {".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".config", ".env",
                  ".jsonc", ".properties"} or Path(path).name.startswith(".env"):
        return "configuration"
    return "code"


def preview_analysis(content, path, *, policy=ev.GIT_LINES):
    """Classify the full file once, before selecting any citation range."""
    decoded = content.decode("utf-8", errors="replace")
    classification = preview_classification(path)
    if re.search(r"(?i)BEGIN[^\r\n]{0,96}PRIVATE[^\r\n]{0,24}KEY", decoded) or classification == "private":
        return {"kind": "private"}
    if classification == "xml" and re.search(
            r"(?i)<(?:[\w.-]+:)?(?:configuration|appSettings|connectionStrings|properties|settings|beans|datasource)\b"
            r"|<(?:add|property|entry)\b[^>]*\b(?:key|name)\s*=", decoded):
        classification = "configuration"
    if classification in {"json", "configuration"}:
        keys = set()
        def collect(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    keys.add(key)
                    collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)
        if classification == "json":
            try:
                collect(json.loads(decoded))
            except ValueError:
                pass
        return {"kind": "configuration", "configuration_keys": sorted(keys)}
    return {"kind": "code", "bearer_lines": multiline_bearer_lines(decoded, legacy=policy != ev.GIT_LINES)}


def preview_snapshot(content, path, start, end, *, analysis=None, policy=ev.GIT_LINES):
    """Keep cited code after owned objects are cleaned; omit configuration values."""
    analysis = preview_analysis(content, path, policy=policy) if analysis is None else analysis
    if analysis["kind"] == "private":
        return {"snapshot_note": "認證／私鑰內容已省略，保留原始內容 SHA-256。"}
    if analysis["kind"] == "configuration":
        return {"configuration_keys": list(analysis["configuration_keys"]),
                "snapshot_note": "設定值已省略；僅保留可解析的鍵名及原始內容 SHA-256。"}
    if start is None:
        return {}
    sensitive = re.compile(r"(?i)password|passwd|pwd|token|secret|api.?key|access.?key|private.?key|"
                           r"credential|authorization|connection.?string|data\s*source|initial\s*catalog|"
                           r"server\s*=|host\s*=")
    excerpt = []
    for row in ev.text_lines(content, start, end, policy=policy, line_cache=analysis):
        number, line = row["line"], row["text"]
        hidden = number in analysis["bearer_lines"] or sensitive.search(line)
        safe = "[含認證或連線設定的行已省略]" if hidden else redact(line)
        excerpt.append(f"{number}: " + safe.replace("\r", r"\r"))
    return {"excerpt": excerpt}


def final_version(manifest):
    preview = manifest.get("merge_preview") or {}
    if preview.get("status") == "clean":
        return "merge-preview", preview["tree_sha"]
    return "head", manifest["head_sha"]


def draft_citation_requests(draft, manifest):
    """Select only citation locations the v3 validator itself can consume."""
    if not isinstance(draft, dict):
        return []
    requests = []
    fields = ("coverage", "merge_parent_review", "code_risks", "config_changes", "db_changes",
              "external_changes", "supporting_coverage", "functional_chain", "dependency_coverage",
              "rollout_checks", "history_reviews")
    if "api" in resource_rules.dependency_categories(manifest):
        fields += ("api_changes",)
    for field in fields:
        items = draft.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            for citation_field in ("evidence", "definition_evidence"):
                citations = item.get(citation_field)
                if not isinstance(citations, list):
                    continue
                for citation in citations:
                    if (isinstance(citation, dict)
                            and all(key in citation for key in ("repo", "source", "ref", "path"))):
                        requests.append({"action": "read", "repo": citation["repo"],
                                         "source": citation["source"], "ref": citation["ref"],
                                         "path": citation["path"]})
    return requests


def validate_result(draft, manifest, context, *, on_metrics=None):
    """Validate once with caches scoped to this frozen-source operation."""
    coverage_policy.validate(manifest, context)
    began = time.perf_counter()
    with ev.operation_cache(manifest, context) as operation:
        try:
            recorded = ev.validate_recorded_searches(context, manifest)
            ev._prefetch_reads(manifest, context, draft_citation_requests(draft, manifest))
            return _validate_result(draft, manifest, context, recorded)
        finally:
            operation["metrics"].update(
                validation_seconds=time.perf_counter() - began,
                searches_executed=operation["search_runs"],
                search_cache_hits=operation["search_hits"],
                unique_blobs=len(operation["blobs"]),
                unique_citation_files=len(operation["metadata"]),
            )
            if on_metrics is not None:
                on_metrics(operation["metrics"].copy())


def _validate_result(draft, manifest, context, recorded):
    snapshots = {}
    analyses = {}
    index = review_worklist.ValidationIndex(manifest)

    def cached_citations(items, manifest, context, *, all_sources=False, require_ranges=False):
        return validate_citations(items, manifest, context, snapshots=snapshots, analyses=analyses,
                                  all_sources=all_sources, require_ranges=require_ranges)

    draft_require(isinstance(draft, dict) and draft.get("schema") == "ReleaseReviewDraft/v3",
               "結果須使用 ReleaseReviewDraft/v3。")
    draft_require(not draft.get("checklist"), "初始 Checklist 由 helper 產生，不能預填已確認。")
    layout = draft.get("report_layout")
    draft_require(layout in review_worklist.LAYOUTS, "不支援的 report_layout。")
    result = {"schema": "ReleaseReviewReport/v3", "summary": text(draft.get("summary"), "summary")}
    policy = manifest.get("risk_causality_policy")
    if policy is not None:
        ev.require(policy == review_worklist.RISK_POLICY, "unsupported risk causality policy")
        draft_require(draft.get("risk_causality_policy", policy) == policy, "草稿與固定風險因果政策不符。")
        result["risk_causality_policy"] = policy
    baseline_policy = manifest.get("risk_baseline_policy")
    if baseline_policy is not None:
        ev.require(baseline_policy == review_worklist.BASELINE_POLICY, "unsupported risk baseline policy")
        draft_require(draft.get("risk_baseline_policy", baseline_policy) == baseline_policy,
                      "草稿與固定入口 base 核對政策不符。")
        result["risk_baseline_policy"] = baseline_policy
    if layout is not None:
        result["report_layout"] = layout
    required_categories = set(resource_rules.dependency_categories(manifest))
    dependency_groups = [("config_changes", "C"), ("db_changes", "D"), ("external_changes", "E")]
    if "api" in required_categories:
        dependency_groups.append(("api_changes", "A"))
    dependency_fields = tuple(field for field, _ in dependency_groups)
    for field in ("coverage", "code_risks", *dependency_fields, "dependency_coverage"):
        draft_require(isinstance(draft.get(field), list), f"{field} 必須是陣列。")
    noop = coverage_policy.ancestor_noop(manifest)
    if noop:
        for field in ("code_risks", *dependency_fields, "functional_chain"):
            draft_require(not draft.get(field), "祖先無差異範圍不能新增風險、部署依賴或功能鏈。")
    for field in ("next_steps", "tests_executed", "tests_not_executed", "limitations"):
        result[field] = strings(draft.get(field), field)
    expected = expected_coverage(manifest)
    all_changes = (manifest["changed_files"] + manifest["release_changes"]
                   + (manifest.get("merge_preview") or {}).get("changed_files", []))
    metadata_paths = {p for c in all_changes
                      if c.get("binary") or "160000" in (c.get("old_mode"), c.get("new_mode"))
                      for p in (c.get("path"), c.get("old_path")) if p}
    covered = {}
    for item in draft["coverage"]:
        draft_require(isinstance(item, dict), "coverage 項目須為物件。")
        path = item.get("path")
        draft_require(isinstance(path, str) and path in expected and path not in covered,
                      f"覆蓋路徑重複或不在變更範圍：{path}")
        status = item.get("status")
        draft_require(isinstance(status, str) and status in {"reviewed", "metadata-only", "not-reviewed"}, "覆蓋狀態無效。")
        citations = cached_citations(item.get("evidence", []), manifest, context)
        draft_require(all(e["repo"] == "entry" and e["path"] == path for e in citations), "覆蓋證據必須指向入口 Repo 該路徑。")
        entry = {"path": path, "status": status, "evidence": citations}
        if status == "reviewed":
            draft_require(path not in metadata_paths, "二進位或 submodule 路徑須保留內容檢查限制。")
            actual = {(e["source"], e["ref"]) for e in citations}
            draft_require(expected[path] <= actual, f"缺少此路徑在各比較範圍的固定證據：{path}")
        else:
            entry["reason"] = text(item.get("reason"), "未完整覆蓋原因")
        covered[path] = entry
    draft_require(set(covered) == set(expected), "coverage 未列出所有變更路徑及改名前的路徑。")
    result["coverage"] = list(covered.values())
    parents_complete = True
    if manifest.get("merge_parent_policy") is not None:
        ev.require(manifest["merge_parent_policy"] == merge_parent_coverage.POLICY, "unsupported merge-parent policy")
        views = merge_parent_coverage.required(manifest["release_changes"] if manifest["merge_preview"]["status"] == "clean"
                                              else manifest["changed_files"], manifest["merge_commits"],
            {entry["path"] for entry in manifest["repositories"][0]["snapshot"]["sources"][final_version(manifest)[1]]["entries"] if entry["kind"] == "blob"})
        ev.require(manifest.get("required_merge_views") == views, "necessary merge-parent views differ")
        parents_complete = merge_parent_coverage.validate(views, draft.get("merge_parent_review", []),
            lambda items: cached_citations(items, manifest, context), final_ref=final_version(manifest)[1],
            parent_repo="entry", require=draft_require)
    result["merge_parent_review"] = draft.get("merge_parent_review", [])
    reviewed = {p for p, item in covered.items() if item["status"] == "reviewed"}
    previous_priority = -1
    final_pair = final_version(manifest)
    risks = []
    for number, item in enumerate(draft["code_risks"], 1):
        draft_require(isinstance(item, dict) and item.get("id") == f"R-{number:03}", "程式風險編號須連續。")
        priority = item.get("priority")
        draft_require(priority in PRIORITIES, "只接受直接阻止上版的 P0／P1 程式風險。")
        order = PRIORITIES.index(priority)
        draft_require(order >= previous_priority, "程式風險須依 P0、P1 排序。")
        previous_priority = order
        risk = {k: text(item.get(k), k) for k in
                ("id", "priority", "title", "blocking_reason", "trigger", "impact", "recommendation", "scenario_source")}
        risk["scenario"] = text(item.get("scenario", "未提供"), "scenario")
        technical = item.get("technical_details", {})
        draft_require(isinstance(technical, dict), "technical_details 必須為物件。")
        risk["technical_details"] = {key: text(technical.get(key, "未提供"), f"technical_details.{key}")
                                     for key in review_worklist.TECHNICAL_FIELDS}
        for key in ("expected", "actual"):
            risk[key] = text(item.get(key, "未提供"), key)
        if layout:
            draft_require("scenario" in item and risk["scenario"] != "未提供" and
                          all(key in technical and value != "未提供" for key, value in risk["technical_details"].items()),
                          "新草稿須完整填 scenario 與 technical_details.explanation／impact_scope／engineering_fix；未提供僅供舊草稿相容。")
        if layout == "engineering-review/v2":
            draft_require(all(key in item and risk[key] != "未提供" for key in review_worklist.risk_layout_fields(layout)),
                          "新草稿須完整填 expected／actual；未提供僅供舊草稿相容。")
            prose = [risk[key] for key in review_worklist.RISK_PROSE_FIELDS]
            draft_require(all(risk_prose(value) for value in prose + list(risk["technical_details"].values())),
                          "新草稿的問題說明須含實質內容，不能只有未重現標記。")
        draft_require(risk["scenario_source"] in {"code-derived", "reproduced"}, "情境來源無效。")
        draft_require(risk["scenario_source"] != "reproduced" or bool(result["tests_executed"]),
                   "標示已重現時須記錄實際執行的檢查。")
        risk["evidence"] = cached_citations(item.get("evidence", []), manifest, context, all_sources=True,
                                            require_ranges=layout == "engineering-review/v2")
        if manifest.get("risk_causality_policy") is not None:
            risk["diff_roots"], risk["final_absence"] = review_worklist.validate_risk_links(
                item, manifest, risk["evidence"], require=draft_require, index=index)
            risk["diff_reason"] = item["diff_reason"]
        baseline_reason = review_worklist.validate_risk_baseline(item, manifest, risk["evidence"], require=draft_require, index=index)
        if baseline_reason is not None:
            risk["baseline_reason"] = baseline_reason
        draft_require(any(e["repo"] == "entry" and e["path"] in reviewed for e in risk["evidence"]),
                   "程式風險至少須引用一個已審查的變更路徑。")
        draft_require(bool(risk.get("final_absence")) or any(e["repo"] == "entry" and (e["source"], e["ref"]) == final_pair for e in risk["evidence"]),
                   "程式風險須附最終受審版本的行為證據。")
        risks.append(risk)
    result["code_risks"] = risks
    searches = {}
    for field, prefix in dependency_groups:
        changes = []
        identities = set()
        for number, item in enumerate(draft[field], 1):
            draft_require(isinstance(item, dict) and item.get("id") == f"{prefix}-{number:03}",
                       f"{field} 編號須連續。")
            change = {k: text(item.get(k), k) for k in
                      ("id", "kind", "name", "description", "baseline_reason", "recommendation")}
            for key, message in resource_rules.field_errors(field, item):
                raise DraftValidationError(message, pointer=f"/{field}/{number-1}/{key}")
            change["introduction"] = item.get("introduction", "resource-definition" if field == "api_changes" else "first-use")
            if "api" in required_categories and resource_rules.new_definition_needs_preview(field, change):
                draft_require(final_pair[0] == "merge-preview", "新增 API、設定檔或資料表定義須有乾淨合併預覽。")
            change["evidence"] = cached_citations(item.get("evidence", []), manifest, context)
            change["diff_roots"] = review_worklist.validate_diff_roots(item, manifest, change["evidence"], require=draft_require, index=index)
            change["diff_reason"] = item.get("diff_reason", "未提供")
            draft_require(any(e["repo"] == "entry" and (e["source"], e["ref"]) == final_pair for e in change["evidence"]),
                       "新增依賴須引用最終受審版本中的使用、目標或部署定義位置。")
            identifiers = item.get("baseline_searches")
            draft_require(isinstance(identifiers, list) and bool(identifiers),
                       "新增使用須附基礎版本整個 Repo 的搜尋紀錄。")
            for identifier in identifiers:
                draft_require(isinstance(identifier, str) and re.fullmatch(r"[a-f0-9]{64}", identifier),
                              "基礎搜尋紀錄 ID 無效。")
                if identifier not in searches:
                    searches[identifier] = ev.linked_search(recorded, identifier, "entry", "base",
                                                             require=draft_require)
            change["baseline_searches"] = identifiers
            if field == "config_changes":
                status = item.get("definition_status")
                change["definition_status"] = status
                change["definition_evidence"] = cached_citations(
                    item.get("definition_evidence", []), manifest, context)
                if status == "defined":
                    draft_require(any(e["repo"] == "entry" and (e["source"], e["ref"]) == final_pair
                                   for e in change["definition_evidence"]),
                               "已有定義須附最終版本中的設定定義證據。")
            elif field != "api_changes":
                change["connection"] = text(item.get("connection"), "connection")
                change["resolution"] = item["resolution"]
                if "deployment_scope" in item:
                    change["deployment_scope"] = item["deployment_scope"]
            identity = resource_rules.identity(field, change)
            if identity in identities:
                raise DraftValidationError("同一新增使用項目不應重複列出。", code="duplicate_dependency",
                                           pointer=f"/{field}/{number-1}/name")
            identities.add(identity)
            changes.append(change)
        result[field] = changes
    result["baseline_searches"] = [{"id": identifier, "query": record["query"],
                                   "repo": record["repo"], "ref": record["ref"],
                                   "ignore_case": record["ignore_case"],
                                   "match_count": record["match_count"]}
                                  for identifier, record in searches.items()]
    result.update(chain_review.validate(draft, manifest, context, cached_citations,
                                        recorded=recorded, require=draft_require))
    unrelated = {c["repo"] for c in result["supporting_coverage"] if c["status"] == "unrelated"}
    draft_require(not any(e["repo"] in unrelated for risk in risks for e in risk["evidence"]), "風險不能引用已判定無關的 Repo。")
    categories, resource_complete = {}, True
    for item in draft["dependency_coverage"]:
        draft_require(isinstance(item, dict), "依賴覆蓋項目須為物件。")
        kind = item.get("kind")
        draft_require(isinstance(kind, str) and kind in required_categories and kind not in categories,
                      "依賴覆蓋類型重複或無效。")
        status = item.get("status")
        draft_require(isinstance(status, str) and status in {"reviewed", "not-reviewed", "not-applicable"}, "依賴覆蓋狀態無效。")
        citations = cached_citations(item.get("evidence", []), manifest, context)
        if status == "not-applicable":
            draft_require(noop and not citations and not item.get("searches") and not item.get("baseline_searches"),
                          "本次不適用須有已驗證的祖先無差異範圍且不能附搜尋或內容證據。")
        if status == "reviewed" and expected:
            draft_require(any(e["repo"] == "entry" and (e["source"], e["ref"]) == final_pair for e in citations),
                       "依賴覆蓋須有最終受審版本證據。")
        if kind == "api" and status == "reviewed":
            draft_require(final_pair[0] == "merge-preview", "API 覆蓋須有乾淨合併預覽。")
        categories[kind] = {"kind": kind, "status": status, "reason": text(item.get("reason"), "依賴覆蓋說明"), "evidence": citations}
        resource_complete = resource_complete and status in {"reviewed", "not-applicable"}
    missing_categories = required_categories - categories.keys()
    draft_require(not (missing_categories - {"api"}), "缺少設定、DB 或外部資源類型覆蓋。")
    draft_require(not missing_categories, "缺少 API 覆蓋。")
    result["dependency_coverage"] = list(categories.values())
    resource_rules.attach_checklist(result)
    result["environment_status"] = "待人工核對" if result["checklist"] else "未驗證實際環境"
    # Complete means the documented static scope is covered, never that production is ready.
    unresolved = any(c["definition_status"] == "unknown" for c in result["config_changes"])
    unresolved |= any(d["resolution"] == "unknown" for d in result["db_changes"])
    unresolved |= any(d["resolution"] == "unknown" for d in result["external_changes"])
    complete = manifest["context_complete"] and all(v["status"] == "reviewed" for v in covered.values())
    complete = complete and not unresolved and result["chain_complete"] and resource_complete and parents_complete
    def field_error(code, pointer, message):
        raise DraftValidationError(message, code=code, pointer=pointer)

    result["risk_index"], result["history"] = review_history.compare(
        manifest, draft, draft["code_risks"], lambda items, at: cached_citations(items, manifest, context),
        field_error, validation_index=index)
    if manifest.get("previous_review"):
        result["previous_review"] = {k: v for k, v in manifest["previous_review"].items() if k != "risks"}
    result["candidate_reviews"] = release_candidates.review(draft, manifest, field_error)
    candidate_gaps = release_candidates.gaps(result["candidate_reviews"])
    pairs = rollout_review.validate(manifest, draft,
        lambda items, at: cached_citations(items, manifest, context), field_error)
    result["rollout_checks"] = pairs
    rollout_gaps = rollout_review.gaps(pairs)
    complete = complete and not candidate_gaps and not rollout_gaps
    result["review_complete"] = complete
    if complete and review_worklist.default_summary(result["summary"]):
        raise DraftValidationError("完整審查須更新預設摘要，說明本次固定版本的結論。",
                                   code="summary.placeholder", pointer="/summary")
    result["status"] = "靜態檢查完成" if complete else "檢查未完成"
    if complete and not expected and not pairs:
        result["status"] = "沒有差異"
    result["identity"] = {key: manifest.get(key) for key in
                          ("project", "repo", "base_input", "head_input", "base_resolved_ref", "head_resolved_ref", "base_sha", "head_sha",
                           "merge_base", "diff_base", "mode", "generated_at", "working_tree_unchanged", "report_root")}
    result["identity"].update({"final_source": final_pair[0], "final_ref": final_pair[1]})
    catalog = [{key: value for key, value in record.items() if key not in ("snapshot", "validation_receipt")}
               for record in manifest["repositories"]]
    for projected, record in zip(catalog, manifest["repositories"]):
        if record.get("snapshot"):
            projected["snapshot"] = {key: value for key, value in record["snapshot"].items() if key != "sources"}
    result["identity"].update({"scope": manifest["scope"], "entry_repo": "entry", "repositories": catalog})
    result["identity"].update({key: manifest.get(key) for key in
                               ("snapshot_policy", "capture_completed_at", "workspace_instructions", "diff_roots")})
    if "coverage_policy" in manifest:
        result["identity"]["coverage_policy"] = manifest["coverage_policy"]
    result["context_gaps"] = list(manifest["context_gaps"]) + candidate_gaps + rollout_gaps
    if not parents_complete:
        result["context_gaps"].append("必要 merge-parent 尚未對照最終版本。")
    result["merge_status"] = (manifest.get("merge_preview") or {}).get("status")
    result["merge_detail"] = (manifest.get("merge_preview") or {}).get("detail", "")
    result["review_gaps"] = review_gaps(result)
    result["blocker_count"] = len(risks) + int(result["merge_status"] == "conflicts")
    result["pending_count"] = len(result["checklist"])
    result["gap_count"] = len(result["review_gaps"])
    result["release_assessment"] = ("blocked" if result["blocker_count"] else
                                    "incomplete" if not complete else
                                    "pending-confirmation" if result["pending_count"] else
                                    "no-blockers-found")
    return result


def cell(value):
    return str(value).replace("|", r"\|").replace("\r", " ").replace("\n", " ")


def code_span(value):
    value = str(value).replace("\r", " ").replace("\n", " ")
    longest = max((len(match.group()) for match in re.finditer(r"`+", value)), default=0)
    fence = "`" * (longest + 1)
    padding = " " if value.startswith("`") or value.endswith("`") else ""
    return fence + padding + value + padding + fence


def paragraphs(*values):
    lines, seen = [], set()
    for item in values:
        label, value = item if isinstance(item, tuple) else (None, item)
        for paragraph in re.split(r"\n\s*\n", risk_prose(value)):
            paragraph = paragraph.strip()
            if paragraph and paragraph not in seen:
                seen.add(paragraph)
                lines += [f"{label}：{paragraph}" if label else paragraph, ""]
    return lines


def citations(items, repo_names=None):
    lines = []
    for item in items:
        location = (repo_names or {}).get(item["repo"], item["repo"]) + "/" + item["path"]
        if "line_start" in item:
            location += f":{item['line_start']}-{item['line_end']}"
        lines += [f"{code_span(location)}（來源：{code_span(item['source'])}；固定版本：{code_span(item['ref'])}）", ""]
        if item.get("content_sha256"):
            lines += [f"內容 SHA-256：{code_span(item['content_sha256'])}", ""]
        if item.get("excerpt"):
            longest = max((len(m.group()) for line in item["excerpt"] for m in re.finditer(r"~+", line)), default=0)
            fence = "~" * max(3, longest + 1)
            lines += [fence + "text", *item["excerpt"], fence, ""]
        if "configuration_keys" in item:
            lines += ["設定鍵：" + ("、".join(item["configuration_keys"]) or "未取得可解析鍵名"), ""]
        if item.get("snapshot_note"):
            lines += [item["snapshot_note"], ""]
    return lines


def review_gaps(result):
    gaps = list(result["context_gaps"]) + list(result["chain_gaps"])
    gaps += [f"未覆蓋 {c['path']}：{c['reason']}" for c in result["coverage"] if c["status"] != "reviewed"]
    gaps += [f"關聯 Repo {c['repo']}：{c['reason']}" for c in result["supporting_coverage"]
             if c["status"] == "not-reviewed"]
    gaps += [f"功能鏈 {link['id']}：{link['reason']}" for link in result["functional_chain"]
             if link["status"] == "not-reviewed"]
    gaps += [f"依賴類型 {c['kind']}：{c['reason']}" for c in result["dependency_coverage"]
             if c["status"] == "not-reviewed"]
    gaps += [f"{c['id']} {c['name']}：設定來源尚未解析。" for c in result["config_changes"]
             if c["definition_status"] == "unknown"]
    gaps += [f"{c['id']} {c['name']}：資源目標尚未解析。"
             for c in result["db_changes"] + result["external_changes"] if c["resolution"] == "unknown"]
    return list(dict.fromkeys(gaps))


def static_body(body):
    """Hash fixed review text, excluding only the delimited human checklist."""
    ev.require(body.count(CHECKLIST_START) == body.count(CHECKLIST_END) == 1,
               "報告須包含唯一的人工 Checklist 區塊。")
    start, end = body.index(CHECKLIST_START), body.index(CHECKLIST_END)
    ev.require(start < end, "Checklist 邊界順序無效。")
    return body[:start] + body[end + len(CHECKLIST_END):]


def render_checklist(result):
    lines = [CHECKLIST_START, "### 人工核對紀錄", ""]
    rows = {}
    for item in result["checklist"]:
        rows.setdefault(item["dependency_id"], []).append(item)
    for dependency in resource_rules.dependencies(result):
        lines += [f"#### [{dependency['id']}｜{dependency['name']}](#{dependency['id']})", "",
                  "| 編號 | 核對事項 | 狀態 | 核對人 | 日期 | 工單／驗證證據 | 不適用理由 |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for item in rows.get(dependency["id"], []):
            lines.append(f"| <a id=\"{item['id']}\"></a>{item['id']} | {cell(item['question'])} | 待確認 | | | | |")
        lines.append("")
    if not result["checklist"]:
        lines += ["本次沒有新增依賴的自動核對項。", ""]
    lines.append(CHECKLIST_END)
    return "\n".join(lines)


def overview(result):
    def ratio(rows, statuses):
        return f"{sum(row['status'] in statuses for row in rows)} / {len(rows)}" if rows else "無適用項目"

    coverage = result["dependency_coverage"]
    if any(c["kind"] == "api" and c["status"] == "not-reviewed" for c in result.get("candidate_reviews", [])):
        # Several unresolved routes still represent only one incomplete category.
        coverage = [dict(row, status="not-reviewed") if row["kind"] == "api" and row["status"] == "reviewed"
                    else row for row in coverage]
    api_status = next((r["status"] for r in coverage if r["kind"] == "api"), None)
    if api_status is None:
        api_count = "未評估"
    elif api_status == "not-applicable":
        api_count = "不適用"
    else:
        count = len(result["api_changes"])
        api_count = str(count) if api_status == "reviewed" else (f"待查，已列出 {count} 項" if count else "待查")
    unread = result.get("unread_evidence")
    reading = "無進度紀錄" if unread is None else (
        f"{unread['pending_pages']} 筆" + ("，另有未讀游標" if unread["has_cursor"] else ""))
    return ["| 檢查項目 | 產生報告時的結果 |", "| --- | --- |",
            f"| 變更路徑已審查 | {ratio(result['coverage'], {'reviewed'})} |",
            f"| 關聯 Repo 已核對（含無關與不適用） | {ratio(result['supporting_coverage'], {'reviewed', 'unrelated', 'not-applicable'})} |",
            f"| 部署依賴分類已核對（含不適用） | {ratio(coverage, {'reviewed', 'not-applicable'})} |",
            f"| 待讀分頁 | {reading} |",
            f"| 新增 API／設定檔／資料表 | {api_count} / "
            f"{sum(c['kind'] == 'config-file' and c['introduction'] == 'resource-definition' for c in result['config_changes'])} / "
            f"{sum(c['kind'] == 'table' and c['introduction'] == 'resource-definition' for c in result['db_changes'])} |", ""]


def render_markdown(result):
    if result.get("report_layout") != "engineering-review/v2":
        return _render_legacy(result)
    # The v2 layout is rendered from the same validated content. Comparison and
    # next-step prose move as complete sections; the editable checklist stays open.
    sections = _render_legacy(result, sectioned=True)
    identity = result["identity"]
    p0 = sum(risk["priority"] == "P0" for risk in result["code_risks"])
    p1 = len(result["code_risks"]) - p0
    if result["merge_status"] == "conflicts":
        action = "提交分支的開發人員先處理合併衝突，再審查可合併的版本。"
    elif result["code_risks"]:
        first = result["code_risks"][0]
        action = f"負責這項變更的開發人員先處理 [{first['id']}](#{first['id']})，再核對原問題情境的結果。"
    elif result["gap_count"]:
        action = "審查負責人先補查[範圍與限制](#範圍與限制)所列證據。"
    elif result["pending_count"]:
        action = "維運或部署負責人先完成[人工核對紀錄](#人工核對紀錄)，並附上實際驗證結果。"
    else:
        action = result["next_steps"][0] if result["next_steps"] else "本次沒有另外列出的處理事項。"
    intro = [f"# 上版檢查: {identity['project']}", "", "## 審查結論", "",
             f"**上版建議｜{ASSESSMENTS[result['release_assessment']]}**", "",
             f"- 審查完整性｜{result['status']}，必要證據缺口 {result['gap_count']} 項。",
             f"- 部署環境｜{result['environment_status']}（{result['pending_count']} 項）。",
             f"- 已確認阻擋｜共 {result['blocker_count']} 項，含合併衝突 {int(result['merge_status'] == 'conflicts')} 項。"
             f"問題數量：P0 {p0}／P1 {p1}。",
             f"- 下一步｜{action}", "", result["summary"], "",
             f"- 入口 Repo：{code_span(identity['project'])}",
             f"- 合併方向：{code_span(identity['head_input'])}（{code_span(identity['head_sha'][:8])}） → "
             f"{code_span(identity['base_input'])}（{code_span(identity['base_sha'][:8])}）", "",
             *overview(result), "## 問題總攬", "",
             "| 項目 | 等級 | 問題 | 什麼情況下發生 | 會看到的影響 | 確認方式 |",
             "| --- | --- | --- | --- | --- | --- |"]
    if result["merge_status"] == "conflicts":
        intro.append("| [M-001](#M-001) | 阻擋 | 合併衝突 | 整合這兩個固定分支時 | 無法取得可直接上版的版本 | 已執行合併預檢 |")
    for risk in result["code_risks"]:
        confirmed = "依程式推導" if risk["scenario_source"] == "code-derived" else "已實際重現"
        intro.append(f"| [{risk['id']}](#{risk['id']}) | {risk['priority']} | {cell(risk['title'])} | "
                     f"{cell(risk_prose(risk['scenario']))} | {cell(risk_prose(risk['impact']))} | {confirmed} |")
    if not result["blocker_count"]:
        intro.append("| — | — | 已檢查範圍未發現已確認的直接上版阻擋。 | — | — | — |")
    intro += ["", "## 問題詳情（工程師參考）", "", *sections.get("問題", []),
              "## 範圍與限制", "", *sections.get("範圍與限制", []),
              "### 下一步", "", *sections.get("下一步", []),
              "## 技術審查紀錄（工程師參考）", "", "### 比較資訊", "",
              *sections.get("比較資訊", []), *sections.get("技術審查紀錄", [])]
    return "\n".join(line for index, line in enumerate(intro)
                     if line or not index or intro[index - 1]).rstrip() + "\n"


def _render_legacy(result, *, sectioned=False):
    identity = result["identity"]
    repo_names = {repo["id"]: repo["name"] for repo in identity["repositories"]}
    counts = {priority: sum(risk["priority"] == priority for risk in result["code_risks"])
              for priority in PRIORITIES}
    lines = [f"**{ASSESSMENTS[result['release_assessment']]}**｜{result['status']}。{result['summary']}", "",
             f"問題數量：P0 {counts['P0']}／P1 {counts['P1']}（僅列直接阻擋上版的程式風險）。", "",
             f"阻擋 {result['blocker_count']} 項｜合併衝突 {int(result['merge_status'] == 'conflicts')} 項｜待確認 {result['pending_count']} 項｜檢查缺口 {result['gap_count']} 項。",
             "判斷固定於產生時；人工填寫 Checklist 不會自動核准上版。",
             "", "## 比較資訊", "",
             f"- Repo：{code_span(identity['project'])}",
             f"- 本機路徑：{code_span(identity['repo'])}", "",
             "| 角色 | 輸入分支 | 實際 ref | Commit（前 8 碼） |", "| --- | --- | --- | --- |"]
    comparison_at = lines.index("## 比較資訊")
    for role, prefix in (("基礎分支", "base"), ("比較分支", "head")):
        lines.append(f"| {role} | {cell(code_span(identity[prefix + '_input']))} | "
                     f"{cell(code_span(identity.get(prefix + '_resolved_ref') or '未提供'))} | "
                     f"{code_span(identity[prefix + '_sha'][:8])} |")
    diff_base = identity.get("diff_base") or identity.get("merge_base")
    lines += ["", f"- 合併方向：{code_span(identity['head_input'])} → {code_span(identity['base_input'])}",
              f"- 主要差異範圍（共同祖先 → 比較分支）：{code_span(diff_base[:8] if diff_base else '未取得')} → {code_span(identity['head_sha'][:8])}",
              f"- 最終受審版本：{code_span(identity['final_source'])}；{code_span(identity['final_ref'])}",
              f"- 快照擷取：{identity.get('generated_at')} → {identity.get('capture_completed_at')}（UTC）。",
              "- 適用版本：本報告僅適用上述固定 SHA 及本次擷取的相關 Repo；後續分支更新不改變本次結論。", "",
              "## 問題", ""]
    problems_at = len(lines) - 2
    if result["merge_status"] == "conflicts":
        lines += ['<a id="M-001"></a>', "", "### M-001｜合併衝突", "",
                  "**問題描述**", "", "本次分支無法直接整合為乾淨的上版版本。", "",
                  "**重現原因**", "", "對本次固定 base/head 執行 merge-tree 時，Git 要求人工處理衝突。", "",
                  "**預期結果**", "", "指定分支可整合為乾淨、可審查的上版版本。", "",
                  "**實際結果**", "", "Git 回報衝突，無法取得乾淨的最終合併內容。", "",
                  "**證據**", "", "Git 原始結果與固定 SHA 見技術審查紀錄。", "",
                  "**建議改善方式**", "", "逐一解決固定版本紀錄中的衝突，提交後重新擷取與審查。", ""]
    for risk in result["code_risks"]:
        technical = risk["technical_details"]
        lines += [f'<a id="{risk["id"]}"></a>', "", f"### {risk['id']}｜[{risk['priority']}] {risk['title']}", "",
                  "**問題描述**", "", *paragraphs(risk["impact"], ("影響範圍", technical["impact_scope"]),
                                                       ("上版阻擋依據", risk["blocking_reason"])),
                  "**重現原因**", "", *paragraphs(risk["scenario"], ("觸發條件", risk["trigger"])),
                  ("依程式推導，未實際重現。" if risk["scenario_source"] == "code-derived"
                   else "已實際重現，執行紀錄見技術審查紀錄。"), "",
                  "**預期結果**", "", risk_prose(risk["expected"]), "",
                  "**實際結果**", "", risk_prose(risk["actual"]), "",
                  "**證據**", "", *paragraphs(technical["explanation"]), *citations(risk["evidence"], repo_names),
                  *(["Diff 起點：" + "、".join(risk["diff_roots"]) + "；" + risk["diff_reason"], ""] if risk.get("diff_roots") else []),
                  *(["Base → 最終版本：" + risk["baseline_reason"], ""] if risk.get("baseline_reason") else []),
                  *[line for proof in risk.get("final_absence", [])
                    for line in ("最終版本不存在：" + code_span(proof["path"]) + "（" + proof["source"] + " " + proof["ref"][:8] + "）", "")],
                  "**建議改善方式**", "", *paragraphs(risk["recommendation"], technical["engineering_fix"])]
    if not result["blocker_count"]:
        lines += ["已檢查範圍未發現有證據的直接阻擋；待確認條件與缺口見後文。", ""]
    if result.get("previous_review"):
        lines += review_history.render(result["previous_review"], result["history"],
                                        lambda items: citations(items, repo_names))
    scope_at = len(lines)
    lines += ["## 範圍與限制", "",
              "本次審查入口已提交差異。關聯 Repo 依指定上版版本或擷取時 HEAD 佐證，未驗證正式環境版本。",
              "結論只適用本次固定版本；擷取後分支移動不改寫本次結果。", ""]
    lines += [f"- {gap}" for gap in result["review_gaps"]]
    lines += [f"- {limit}" for limit in result["limitations"]]
    if not result["review_gaps"] and not result["limitations"]:
        lines += ["本次沒有另外列出的靜態缺口或限制。"]
    for title, values in (("已執行檢查", result["tests_executed"]),
                          ("未執行檢查", result["tests_not_executed"])):
        lines += ["", f"**{title}**", "", *([f"- {value}" for value in values] or ["- 無紀錄。"])]
    lines += ["", "### 新增部署依賴與人工核對", ""]
    dependencies = resource_rules.dependencies(result)
    for dependency in dependencies:
        kind = dependency["kind"]
        if "definition_status" in dependency:
            status = CONFIG_STATUSES[dependency["definition_status"]]
        elif kind == "api":
            status = "新增 API"
        else:
            status = "待解析目標" if dependency["resolution"] == "unknown" else "已辨識目標"
        scope = dependency.get("deployment_scope")
        scope_lines = ([f"部署目標 {code_span(scope['target'])}，服務身分 {code_span(scope['service_identity'])}。"]
                       if scope else [])
        lines += [f"<a id=\"{dependency['id']}\"></a>", "",
                  f"#### {dependency['id']}｜{dependency['name']}", "",
                  f"{dependency['description']}（{status}）",
                  f"連線／用途：{dependency.get('connection', '入口服務' if kind == 'api' else '入口服務設定')}。",
                  *scope_lines, f"**上版準備**：{dependency['recommendation']}", "",
                  "**核對項**：" + "、".join(f"[{kid}](#{kid})" for kid in dependency["checklist_ids"]), ""]
    if not dependencies:
        lines += ["本次未辨識到新增依賴。", ""]
    lines += ["核對狀態限「待確認／已確認／未通過／不適用」。已確認需核對人、日期及開通／套用後驗證證據；",
              "僅有申請工單仍為待確認，不適用需具體理由。必要項目待確認或未通過時，上版準備未完成。",
              "本段核對紀錄可人工更新；固定正文與產生時判斷保留原始快照。", "",
               render_checklist(result), ""]
    next_at = len(lines)
    lines += ["## 下一步", "",
              *([f"- {step}" for step in result["next_steps"]] or ["本次沒有另外列出的下一步。"]), ""]
    technical_at = len(lines)
    lines += ["## 技術審查紀錄", "", "<details>",
              "<summary>固定版本、搜尋、功能鏈與覆蓋紀錄</summary>", ""]
    for label, key in (("Repo", "repo"), ("報告目錄", "report_root"),
                       ("基礎分支", "base_input"), ("比較分支", "head_input"),
                       ("基礎 SHA", "base_sha"), ("比較 SHA", "head_sha"), ("共同起點", "merge_base"),
                       ("最終來源", "final_source"), ("最終 SHA", "final_ref"),
                       ("擷取開始（UTC）", "generated_at"), ("快照完成（UTC）", "capture_completed_at"),
                       ("快照政策", "snapshot_policy"), ("本機檔案與暫存區維持原狀", "working_tree_unchanged")):
        lines.append(f"- {label}：{identity.get(key)}")
    lines += ["", "版本比對只包含已提交內容。靜態範圍完整不代表目標環境已驗證。", ""]
    if result["merge_status"] != "clean":
        lines += ["**合併預覽紀錄**：", "",
                  *["> " + line for line in result["merge_detail"].splitlines()], ""]
    for item in identity.get("workspace_instructions") or []:
        lines.append(f"- 固定工作區指示：{cell(item['origin'])}；SHA-256 {item['sha256']}")
    for root in identity.get("diff_roots") or []:
        lines.append(f"- Diff 起點 {root['id']}：{cell(root['path'])}；{root['before']['ref']} → {root['after']['ref']}")
    records = {r["id"]: r for r in result["baseline_searches"]}
    for dependency in dependencies:
        lines += [f"### {dependency['id']} 新增判定與證據", "",
                  f"新增類型：{dependency['introduction']}；{dependency['baseline_reason']}", "",
                  f"Diff 起點：{'、'.join(dependency['diff_roots'])}；{dependency['diff_reason']}", "",
                  *citations(dependency["evidence"], repo_names)]
        if dependency.get("definition_evidence"):
            lines += ["設定定義：", "", *citations(dependency["definition_evidence"], repo_names)]
        for identifier in dependency["baseline_searches"]:
            record = records[identifier]
            lines.append(f"- 基礎全 Repo 搜尋：命中 {record['match_count']}；紀錄 {identifier}")
        lines.append("")
    if result.get("rollout_checks"):
        lines += rollout_review.render(result["rollout_checks"], identity["repositories"],
                                        lambda items: citations(items, repo_names))
    if result.get("candidate_reviews"):
        lines += ["### 變更候選核對", "", "候選源自差異掃描，須另以固定版本核對用途及影響。", ""]
        for row in result["candidate_reviews"]:
            location = row["path"] + (f":{row['line']}" if row["line"] else "")
            lines.append(f"- {row['id']} {release_candidates.LABELS[row['rule']]} {code_span(location)}"
                         f"｜{release_candidates.DISPOSITIONS[row['status']]} {row['reason']}")
        lines.append("")
    lines += ["### 關聯 Repo 與功能鏈", "",
              "| Repo | 固定本機分支 | SHA | 狀態 |", "| --- | --- | --- | --- |"]
    for repo in identity["repositories"]:
        lines.append(f"| {cell(repo['id'] + ' / ' + repo['name'])} | {cell(repo.get('branch') or ('detached HEAD' if repo['role'] == 'supporting' else '入口指定分支'))} | {repo.get('ref') or '見入口版本／未取得'} | {repo['status']} |")
    for coverage in result["supporting_coverage"]:
        label = "本次不適用" if coverage["status"] == "not-applicable" else coverage["status"]
        lines += ["", f"**{coverage['repo']}：{label}**；{coverage['reason']}", "",
                  *citations(coverage["evidence"], repo_names)]
    for link in result["functional_chain"]:
        lines += ["", f"**{link['id']}｜{link['from_repo']} → {link['to_repo']}｜{link['kind']}**",
                  f"{link['status']}：{link['description']}",
                  f"Diff 起點：{'、'.join(link['diff_roots'])}；{link['diff_reason']}", "", *citations(link["evidence"], repo_names)]
        if link.get("reason"):
            lines += ["", link["reason"]]
    for record in result["supporting_searches"]:
        lines.append(f"- 關聯搜尋：{record['repo']}；版本 {record['ref']}；命中 {record['match_count']}；紀錄 {record['id']}")
    lines += ["", "### 靜態覆蓋", "", "| 路徑 | 狀態 | 未完成原因 |", "| --- | --- | --- |"]
    for coverage in result["coverage"]:
        lines.append(f"| {cell(coverage['path'])} | {coverage['status']} | {cell(coverage.get('reason', ''))} |")
    if not result["coverage"]:
        lines.append("| — | 沒有變更路徑 | — |")
    if result.get("merge_parent_review"):
        lines += ["", "**必要合併父版本對照**：", "",
                  *[f"- {row['id']}：{row['status']}；{row['reason']}" for row in result["merge_parent_review"]]]
    lines += ["", "**依賴類型覆蓋**：", "",
              *[f"- {c['kind']}：{'本次不適用' if c['status'] == 'not-applicable' else c['status']}；{c['reason']}" for c in result["dependency_coverage"]]]
    lines += ["", "</details>", ""]
    if sectioned:
        return {"比較資訊": lines[comparison_at+1:problems_at],
                "問題": lines[problems_at+1:scope_at], "範圍與限制": lines[scope_at+1:next_at],
                "下一步": lines[next_at+1:technical_at], "技術審查紀錄": lines[technical_at+1:]}
    return "\n".join(line for index, line in enumerate(lines)
                     if line or not index or lines[index - 1])


def redact_result(validated):
    """Derive display text from safe fields before freezing the publication receipt."""
    result = redact(validated)
    for source, change in zip(validated["config_changes"], result["config_changes"]):
        if source["kind"] == "config-key":
            change["name"] = configuration_key(source["name"])
    resource_rules.attach_checklist(result, resource_rules.table_groups(validated))
    result["review_gaps"] = review_gaps(result)
    result["gap_count"] = len(result["review_gaps"])
    return result


def review_outcome(result):
    """Project the authoritative validation result, never infer from a draft."""
    return {"schema": "ReleaseReviewOutcome/v1", "outcome_available": True,
            "risk_index": result.get("risk_index", []),
            "review_complete": result["review_complete"], "review_status": result["status"],
            "gaps": list(result["review_gaps"]), "review_gaps": list(result["review_gaps"]),
            "context_gaps": list(result["context_gaps"]), "chain_gaps": list(result["chain_gaps"]),
            "release_assessment": result["release_assessment"],
            "environment_status": result["environment_status"],
            "blocker_count": result["blocker_count"], "pending_count": result["pending_count"],
            "pending_confirmation_count": result["pending_count"], "gap_count": result["gap_count"],
            "remaining": {
                "changes": [row["path"] for row in result["coverage"] if row["status"] != "reviewed"],
                "parents": [row["id"] for row in result["merge_parent_review"] if row["status"] != "reviewed"],
                "repositories": [row["repo"] for row in result["supporting_coverage"] if row["status"] == "not-reviewed"],
                "dependencies": [row["kind"] for row in result["dependency_coverage"] if row["status"] == "not-reviewed"],
                **({"rollout": [r["id"] for r in result["rollout_checks"] if r["status"] != "compatible"]}
                   if result.get("rollout_checks") else {}),
                **({"candidates": [r["id"] for r in result["candidate_reviews"] if r["status"] == "not-reviewed"]}
                   if result.get("candidate_reviews") else {}),
                "pending_confirmation_count": result["pending_count"]}}


def publish_report(context, draft_path, *, retain_on_validation_error=False,
                   on_stage=None, on_published=None, on_review_outcome=None,
                   on_validation_metrics=None, cleanup_context=True):
    """Public standalone v1 entry. Reject request-owned sessions before any cleanup."""
    return _publish_report(context, draft_path, retain_on_validation_error=retain_on_validation_error,
                           on_stage=on_stage, on_published=on_published, on_review_outcome=on_review_outcome,
                           on_validation_metrics=on_validation_metrics, cleanup_context=cleanup_context,
                           verify_manifest=None)


def _publish_report(context, draft_path, *, retain_on_validation_error, on_stage, on_published,
                   on_review_outcome, on_validation_metrics, cleanup_context, verify_manifest, unread=None):
    context = review_session.validate_session(context, standalone=verify_manifest is None)
    retain_context = False
    try:
        # Author-controlled input errors can be fixed without reading any Git
        # source. Check owned metadata first; owned integrity errors are never
        # reclassified as draft mistakes by the narrow read/parse handler.
        ev.load_manifest(context, full=False)
        draft_path = Path(draft_path).resolve()
        try:
            draft_require(draft_path.is_relative_to(context), "草稿必須位於本次 context 內。")
            try:
                draft = json.loads(draft_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise DraftInputError(f"草稿檔無法讀取為 UTF-8 JSON：{exc}") from exc
        except DraftValidationError:
            retain_context = bool(retain_on_validation_error)
            raise
        manifest = ev.load_manifest(context)
        if verify_manifest is not None:
            verify_manifest(manifest)
        try:
            # The facade's cheap check aggregates field mistakes before this
            # one full, independent source/citation validation.
            result = validate_result(draft, manifest, context, on_metrics=on_validation_metrics)
            if unread is not None:
                result["unread_evidence"] = unread
            if unread and any(unread.values()):
                detail = f"尚有 {unread['pending_pages']} 筆待讀分頁" + ("及未讀游標" if unread["has_cursor"] else "") + "。"
                if unread.get("obstruction"):
                    blocked = unread["obstruction"]
                    detail += f"受阻範圍為 {blocked['scope']}。原因為 {blocked['reason']}。已嘗試 {blocked['attempt']}。"
                    result.update(review_complete=False, status="檢查未完成",
                                  release_assessment="blocked" if result["blocker_count"] else "incomplete")
                elif result["review_complete"]:
                    raise DraftValidationError(detail + "請先讀完並確認，或將未完成的審查項目列明缺口。",
                                               code="evidence.unread", pointer="/progress")
                result["context_gaps"].append(detail)
            result = redact_result(result)
        except DraftValidationError:
            if retain_on_validation_error:
                coverage_policy.validate(manifest, context)
            retain_context = bool(retain_on_validation_error)
            raise
        if on_review_outcome is not None:
            on_review_outcome(review_outcome(result))
        destination = Path(manifest["report_root"])
        ev.require(not destination.is_relative_to(context), "報告不能寫入稍後會清理的 context。")
        if manifest.get("snapshot_policy") is not None:
            ev.require(Path(manifest["repo"]).is_dir(), "受審 Repo 目錄不存在，無法寫入報告。")
            try:
                destination.mkdir(exist_ok=True)
            except OSError as exc:
                raise_publication_error(exc, destination, "create-directory")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        stem = f"release-review-{stamp}-{manifest['base_sha'][:8]}-{manifest['head_sha'][:8]}"
        body = render_markdown(result).replace("\r\n", "\n").replace("\r", r"\r")
        metadata = {"schema": result["schema"], **result["identity"],
                    "review_complete": result["review_complete"],
                    "release_assessment": result["release_assessment"],
                    "blocker_count": result["blocker_count"], "pending_count": result["pending_count"],
                    "gap_count": result["gap_count"],
                    "risk_index_sha256": review_history.index_digest(result["risk_index"]),
                    "context_sha256": hashlib.sha256((context / "manifest.json").read_bytes()).hexdigest(),
                    "static_body_sha256": hashlib.sha256(static_body(body).encode("utf-8")).hexdigest()}
        marker = base64.b64encode(ev.canonical(metadata)).decode("ascii")
        markdown = body + f"\n<!-- release-review-report:{marker} -->\n"
        temporary = destination / (".release-report-" + uuid.uuid4().hex + ".tmp")
        try:
            try:
                temporary.write_text(markdown, encoding="utf-8", newline="\n")
            except OSError as exc:
                raise_publication_error(exc, temporary, "write-temporary")
            for number in range(1000):
                suffix = "" if number == 0 else f"-{number:02}"
                md = destination / f"{stem}{suffix}.md"
                if md.exists():
                    continue
                if on_stage is None and on_published is None:
                    # Preserve the historical CLI's exclusive-write behavior.
                    created = False
                    try:
                        with md.open("x", encoding="utf-8", newline="\n") as stream:
                            created = True
                            stream.write(markdown)
                    except FileExistsError:
                        continue
                    except BaseException:
                        if created:
                            md.unlink(missing_ok=True)
                        raise
                    return md
                if on_stage:
                    on_stage(md, markdown)
                try:
                    os.link(temporary, md)
                except FileExistsError:
                    continue
                except OSError as exc:
                    if os.name != "nt":
                        raise_publication_error(exc, md, "link-report")
                    # Managed Windows volumes can deny hard links. A same-directory
                    # rename keeps report publication atomic and refuses an existing target.
                    try:
                        os.rename(temporary, md)
                    except FileExistsError:
                        continue
                    except OSError as exc:
                        raise_publication_error(exc, md, "rename-report")
                if on_published:
                    on_published(md)
                return md
        finally:
            pending_error = sys.exc_info()[0] is not None
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                if not pending_error:
                    raise
        raise ValueError("找不到可使用的新報告檔名。")
    finally:
        if cleanup_context and not retain_context:
            review_session.cleanup_if_owned(context)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context-dir", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--retain-on-validation-error", action="store_true")
    args = parser.parse_args(argv)
    try:
        md = publish_report(args.context_dir, args.result,
                            retain_on_validation_error=args.retain_on_validation_error)
    except DraftValidationError as exc:
        if args.retain_on_validation_error:
            print(json.dumps({"context_dir": str(Path(args.context_dir).expanduser().absolute()),
                              "context_retained": True, "error": redact(str(exc))}, ensure_ascii=False), file=sys.stderr)
            return 3
        print(f"release-report: 未建立報告：{redact(str(exc))}", file=sys.stderr)
        return 2
    except (ValueError, OSError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f"release-report: 未建立報告：{redact(str(exc))}", file=sys.stderr)
        return 2
    print(json.dumps({"markdown_report": str(md)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
