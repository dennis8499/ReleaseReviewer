"""Pin opt-in supporting versions and require evidence for reachable rollout pairs."""
from __future__ import annotations

import re
from pathlib import Path

import git_support as git

SOURCES = ("supporting", "supporting-current")
VERDICTS = {"compatible": "相容", "incompatible": "不相容", "not-reviewed": "待查"}


def _resolve(path, value, head):
    if value is None or value == "HEAD":
        return head
    if not isinstance(value, str) or not value or value.startswith("-"):
        raise ValueError("聯合上版版本須為本機分支或完整 commit SHA。")
    oid = value
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        ref = value if value.startswith("refs/") else "refs/heads/" + value
        if not ref.startswith(("refs/heads/", "refs/remotes/")) or not git.git_ok(path, ["check-ref-format", ref]):
            raise ValueError("聯合上版分支名稱無效。")
        # rev-parse can fall back to a tag even for a fully qualified branch name.
        status, output, _ = git.run_git_capture(path, ["show-ref", "--verify", "--hash", ref])
        oid = output.strip() if status == 0 else None
    if not oid or git.verified_commit(path, oid) != oid:
        raise ValueError(f"找不到指定聯合上版版本 {value}，請先在本機取得該版本。")
    return oid


def pin(record, spec):
    if not isinstance(spec, dict) or set(spec) - {"current", "planned", "deploy_first", "rollback_first"}:
        raise ValueError("rollout 只能包含 current、planned、deploy_first、rollback_first。")
    deploy, rollback = spec.get("deploy_first", "either"), spec.get("rollback_first", "either")
    if deploy not in ("entry", "peer", "either") or rollback not in ("entry", "peer", "either", "none"):
        raise ValueError("部署或回滾順序無效。")
    path, head = Path(record["path"]), record["ref"]
    if any(spec.get(name) is None for name in ("current", "planned") if name in spec):
        raise ValueError("指定版本不可為 null，省略時才使用 HEAD。")
    current = _resolve(path, spec.get("current"), head)
    planned = _resolve(path, spec.get("planned"), head)
    if not current or not planned:
        raise ValueError("聯合上版缺少必要的已提交 HEAD。")
    record.update(status="captured", branch=spec.get("planned", "HEAD"), branch_source="local-rollout",
                  ref=planned, rollout={"current": current, "current_input": spec.get("current", "HEAD"),
                                        "planned": planned, "planned_input": spec.get("planned", "HEAD"),
                                        "deploy_first": deploy, "rollback_first": rollback})
    record.pop("reason", None)


def peer_ref(record, source):
    return record.get("rollout", {}).get("current") if source == "supporting-current" else record.get("ref")


def required(manifest):
    checks = []
    preview = manifest["merge_preview"]
    for peer in manifest["repositories"]:
        plan = peer.get("rollout")
        if not plan:
            continue
        deploy, rollback = plan["deploy_first"], plan["rollback_first"]
        pairs = [("base", "supporting-current")]
        if deploy in ("entry", "either") or rollback in ("peer", "either"):
            pairs.append(("merge-preview", "supporting-current"))
        if deploy in ("peer", "either") or rollback in ("entry", "either"):
            pairs.append(("base", "supporting"))
        pairs.append(("merge-preview", "supporting"))
        for entry, other in pairs:
            target = manifest["base_sha"] if entry == "base" else (
                preview["tree_sha"] if preview["status"] == "clean" else None)
            checks.append({"id": f"V-{len(checks)+1:03}", "repo": peer["id"],
                           "entry_source": entry, "entry_ref": target, "peer_source": other,
                           "peer_ref": peer_ref(peer, other) if peer["status"] == "captured" else None})
    return checks


def validate(manifest, draft, citations, error):
    expected = {row["id"]: row for row in required(manifest)}
    rows = draft.get("rollout_checks", [])
    if not isinstance(rows, list):
        error("rollout", "/rollout_checks", "版本核對必須是陣列。")
        return []
    results = []
    for n, item in enumerate(rows):
        at = f"/rollout_checks/{n}"
        key = item.get("id") if isinstance(item, dict) else None
        if not isinstance(key, str) or key not in expected:
            error("rollout_id", at + "/id", "版本核對編號不符或重複。")
            continue
        pair = expected.pop(key)
        status, reason = item.get("status"), item.get("reason")
        if not isinstance(status, str) or status not in VERDICTS or not isinstance(reason, str) or not reason.strip():
            error("rollout_result", at, "請填寫版本核對狀態及依據。")
            continue
        proof = citations(item.get("evidence", []), at + "/evidence")
        if status != "not-reviewed":
            needed = {("entry", pair["entry_source"], pair["entry_ref"]),
                      (pair["repo"], pair["peer_source"], pair["peer_ref"])}
            if not needed <= {(e["repo"], e["source"], e["ref"]) for e in proof}:
                error("rollout_evidence", at + "/evidence", "須附指定組合兩端的固定版本證據。")
        results.append({**pair, "status": status, "reason": reason.strip(), "evidence": proof})
    if expected:
        error("rollout_missing", "/rollout_checks", "缺少必要部署或回滾版本組合。")
    return results


def gaps(rows):
    return [f"{row['id']} {row['repo']} {VERDICTS[row['status']]}：{row['reason']}"
            for row in rows if row["status"] != "compatible"]


def render(rows, repositories, citations):
    lines = ["### 聯合上版與回滾", "", "版本依本機固定資料核對，須另查正式環境實際版本。", ""]
    for repo in repositories:
        plan = repo.get("rollout")
        if plan:
            lines += [f"- {repo['id']} 目前版本 {plan['current_input']}（{plan['current']}），"
                      f"預計版本 {plan['planned_input']}（{plan['planned']}），"
                      f"部署優先 {plan['deploy_first']}，回滾優先 {plan['rollback_first']}。"]
    for row in rows:
        lines += ["", f"**{row['id']}｜{row['repo']}｜{row['entry_source']} × {row['peer_source']}**",
                  "", f"{VERDICTS[row['status']]}｜{row['reason']}", "", *citations(row["evidence"])]
    return lines
