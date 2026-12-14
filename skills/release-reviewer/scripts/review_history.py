"""Compare a pinned earlier publication without equating absence with a fix."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import review_worklist
from review_redaction import redact

LABELS = {"fixed": "已確認修正", "persistent": "仍然存在", "new": "本次新增",
          "unconfirmed": "待重新確認", "out-of-scope": "本次範圍未涵蓋"}


def index_digest(index):
    encoded = json.dumps(index, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _receipt(verified_body):
    # The signed-off static body includes the footer, unlike the editable checklist.
    prefix, end = "<!-- release-review-report:", " -->"
    line = verified_body.rstrip().rsplit("\n", 1)[-1]
    if not line.startswith(prefix):
        return {}  # Older reports can predate the footer.
    if not line.endswith(end):
        raise ValueError("前次報告的問題索引收據格式錯誤。")
    try:
        receipt = json.loads(base64.b64decode(line[len(prefix):-len(end)], validate=True))
    except ValueError as exc:
        raise ValueError("前次報告的問題索引收據格式錯誤。") from exc
    if not isinstance(receipt, dict):
        raise ValueError("前次報告的問題索引收據格式錯誤。")
    return receipt


def previous(job, repo, verified_body):
    if job["state"] != "published" or Path(job["inputs"]["project"]) != repo:
        raise ValueError("只能比對同一入口 Repo 已發布的審查。")
    outcome = job.get("review_outcome")
    if outcome is None:
        outcome = {}
    if not isinstance(outcome, dict):
        raise ValueError("前次審查的問題索引格式錯誤。")
    receipt = _receipt(verified_body)
    index = outcome.get("risk_index")
    if "risk_index_sha256" in receipt or index is not None:
        if (not isinstance(index, list) or receipt.get("risk_index_sha256") != index_digest(index)
                or type(receipt.get("review_complete")) is not bool
                or receipt.get("review_complete") is not outcome.get("review_complete")):
            raise ValueError("前次問題索引與已驗證的報告不符。")
    return {"request_id": job["request_id"], "report_static_sha256": job["report_static_sha256"],
            "available": isinstance(index, list), "risks": index or [],
            "complete": outcome.get("review_complete") is True}


def _path_digest(path):
    return hashlib.sha256(path.encode("utf-8")).hexdigest()


def _fix_paths(previous, changes):
    digest = previous.get("path_sha256")
    if "path_sha256" not in previous:
        path = previous.get("tracking", {}).get("path")
        if not path or "[已遮蔽]" in path:
            return set()
        digest = _path_digest(path)
    return {digest} | {_path_digest(c["path"]) for c in changes
                       if c["status"].startswith("R") and c.get("old_path")
                       and _path_digest(c["old_path"]) == digest}


def _tracking_cited(risk, path, validation_index):
    evidence = risk.get("evidence")
    if not isinstance(evidence, list):
        return False
    cited = [c for c in evidence if isinstance(c, dict) and c.get("repo") == "entry" and c.get("path") == path]
    if validation_index is None:
        return bool(cited)
    # Match the path and its version on the same side of the same selected change.
    versions = {(c["source"], c["ref"]) for c in cited
                if isinstance(c.get("source"), str) and isinstance(c.get("ref"), str)}
    for root in validation_index.selected(risk):
        before, after = root["before"], root["after"]
        if (not root["status"].startswith("A") and path == (root.get("old_path") or root["path"])
                and (before["source"], before["ref"]) in versions):
            return True
        if (not root["status"].startswith("D") and path == root["path"]
                and (after["source"], after["ref"]) in versions):
            return True
    return False


def index(manifest, risks, error, *, validation_index=None):
    if manifest.get("risk_causality_policy") == review_worklist.RISK_POLICY:
        validation_index = validation_index or review_worklist.ValidationIndex(manifest)
    else:
        validation_index = None
    result, seen = [], set()
    for n, risk in enumerate(risks):
        if not isinstance(risk, dict):
            continue
        at = f"/code_risks/{n}/tracking"
        item = {"id": risk.get("id"), "title": risk.get("title"), "key": None}
        result.append(item)
        if "tracking" not in risk:
            continue
        fields = ("kind", "path", "symbol")
        tracking = risk["tracking"]
        if (not isinstance(tracking, dict) or set(tracking) != set(fields)
                or not all(isinstance(v, str) and v.strip() and v == v.strip() for v in tracking.values())):
            error("tracking", at, "問題識別須填 kind、path 及 symbol。")
            continue
        if not _tracking_cited(risk, tracking["path"], validation_index):
            error("tracking_path", at + "/path", "追蹤路徑須引用入口 Repo 所選 Diff 起點的變更前或變更後版本。"
                  if validation_index else "問題識別必須連到入口 Repo 根因證據。")
            continue
        identity = [str(Path(manifest["repo"])), *(tracking[k] for k in fields)]
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
        if key in seen:
            error("tracking_duplicate", at, "同一根因識別不可重複。")
        seen.add(key)
        item.update(key=key, path_sha256=_path_digest(tracking["path"]), tracking=redact(tracking))
    return result


def compare(manifest, draft, risks, citations, error, *, validation_index=None):
    current = index(manifest, risks, error, validation_index=validation_index)
    prior = manifest.get("previous_review")
    rows = draft.get("history_reviews", [])
    if not isinstance(rows, list) or (rows and not prior):
        error("history", "/history_reviews", "歷史判斷須有固定前次報告並使用陣列。")
        rows = []
    if not prior:
        return current, []

    decisions = {}
    old = {r["id"]: r for r in prior["risks"]}
    keyed = {r["key"]: r for r in current if r["key"]}
    final = manifest["merge_preview"]
    for i, row in enumerate(rows):
        at = f"/history_reviews/{i}"
        ref = row.get("previous_id") if isinstance(row, dict) else None
        if not isinstance(ref, str) or ref not in old or ref in decisions or old[ref]["key"] in keyed:
            error("history_id", at, "須指向前次未配對且未重複的問題。")
            continue
        status, reason = row.get("status"), row.get("reason")
        if (status not in ("fixed", "unconfirmed", "out-of-scope")
                or not isinstance(reason, str) or not reason.strip()):
            error("history_status", at, "歷史核對狀態或原因無效。")
            continue
        proof = citations(row.get("evidence", []), at + "/evidence")
        if status == "fixed":
            paths = _fix_paths(old[ref], manifest["release_changes"])
            if not paths or final.get("status") != "clean" or not any(
                    c["repo"] == "entry" and c["source"] == "merge-preview"
                    and c["ref"] == final["tree_sha"] and _path_digest(c["path"]) in paths
                    and c.get("line_start") and c.get("line_end") for c in proof):
                error("history_proof", at + "/evidence", "已確認修正須附原根因或改名路徑的最終版本行段證據。")
        decisions[ref] = {"status": status, "reason": reason.strip(), "evidence": proof}

    compared = []
    matched = set()
    for ref, previous_item in old.items():
        row = {"old": ref, "title": previous_item["title"], "status": "unconfirmed"}
        match = keyed.get(previous_item["key"])
        if match:
            row.update(status="persistent", current=match["id"], title=match["title"])
            matched.add(match["key"])
        else:
            row.update(decisions.get(ref, {}))
        compared.append(row)
    exhaustive = prior["available"] and prior["complete"] and all(r["key"] for r in old.values())
    for item in current:
        if item["key"] not in matched:
            compared.append({"current": item["id"], "title": item["title"],
                             "status": "new" if exhaustive and item["key"] else "unconfirmed"})
    return current, compared


def render(prior, rows, citations):
    lines = ["### 歷史問題追蹤", "", f"比對工作 `{prior['request_id']}`，固定正文 SHA-256 `{prior['report_static_sha256']}`。", ""]
    if not prior["available"]:
        lines += ["舊收據缺少問題識別資料，前次問題待重新確認。", ""]
    elif not rows:
        lines += ["本次與前次均無列出的程式風險。", ""]
    for row in rows:
        lines += [f"- {row.get('old', '—')} → {row.get('current', '—')}｜{LABELS[row['status']]}｜{row['title']}"]
        if row.get("reason"):
            lines += ["", row["reason"], "", *citations(row["evidence"])]
    return lines + [""]
