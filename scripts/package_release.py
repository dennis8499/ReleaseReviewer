#!/usr/bin/env python3
"""Build a deterministic, standalone Skill ZIP and its SHA-256 checksum."""
from __future__ import annotations

import argparse
import ast
import hashlib
from pathlib import Path
import re
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import yaml

TEXT_SUFFIXES = {".md", ".py", ".yaml", ".yml", ".json", ".txt", ".toml", ".cs", ".ps1"}
PACKAGE_NAME = "release-reviewer"


def load_mapping(text, label):
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{label} YAML 格式錯誤：{exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必須是 YAML mapping。")
    return value


def validate_metadata(skill):
    document = (skill / "SKILL.md").read_text(encoding="utf-8-sig")
    lines = document.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md 缺少 YAML frontmatter 起始標記。")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("SKILL.md 缺少 YAML frontmatter 結尾標記。") from exc
    frontmatter = load_mapping("\n".join(lines[1:end]), "SKILL.md frontmatter")
    for field in ("name", "description"):
        if not isinstance(frontmatter.get(field), str) or not frontmatter[field].strip():
            raise ValueError(f"SKILL.md frontmatter 的 {field} 必須是非空字串。")
    if frontmatter["name"] != PACKAGE_NAME:
        raise ValueError(f"SKILL.md name 必須符合套件目錄名稱 {PACKAGE_NAME}。")

    agent = load_mapping((skill / "agents/openai.yaml").read_text(encoding="utf-8-sig"),
                         "agents/openai.yaml")
    interface = agent.get("interface")
    if not isinstance(interface, dict):
        raise ValueError("agents/openai.yaml 必須包含 interface mapping。")
    for field in ("display_name", "short_description", "default_prompt"):
        if not isinstance(interface.get(field), str) or not interface[field].strip():
            raise ValueError(f"agents/openai.yaml interface.{field} 必須是非空字串。")


def canonical_bytes(path: Path) -> bytes:
    raw = path.read_bytes()
    return raw.replace(b"\r\n", b"\n") if path.name == "VERSION" or path.suffix.lower() in TEXT_SUFFIXES else raw


def validate_links(skill, files):
    """Every relative Markdown reference must resolve inside the shipped payload."""
    included = {path.resolve() for path in files}
    for document in files:
        if document.suffix.lower() != ".md":
            continue
        content = document.read_text(encoding="utf-8-sig")
        for target in re.findall(r"\]\(([^)\s#]+\.md)(?:#[^)]*)?\)", content, flags=re.I):
            if "://" not in target and (document.parent / target).resolve() not in included:
                raise ValueError(f"套件文件連結失效 {document.relative_to(skill)} → {target}")


def build_release(skill: Path, destination: Path) -> Path:
    version = (skill / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", version):
        raise ValueError("VERSION 必須為 X.Y.Z。")
    required = ("SKILL.md", "release-capabilities.json", "agents/openai.yaml", "references/review-rules.md",
                "scripts/git_review_context.py", "scripts/git_support.py",
                "scripts/evidence.py", "scripts/release_report.py", "scripts/review_session.py",
                "scripts/review_flow.py", "scripts/review_coordinator.py", "scripts/review_readonly.py", "scripts/review_sync_refs.py",
                "references/session-workflow.md",
                "references/session-details.md", "references/runtime-controls.md",
                "references/fast-session.md", "references/report-style.md",
                "references/review-examples.md", "scripts/review_paging.py", "scripts/review_redaction.py",
                "scripts/group_context.py", "scripts/chain_review.py", "scripts/resource_rules.py",
                "scripts/review_history.py", "scripts/rollout_review.py", "scripts/release_candidates.py", "scripts/review_worklist.py", "references/evidence-workflow.md",
                "references/review-extensions.md",
                "scripts/frozen_evidence.py",
                "scripts/coverage_policy.py",
                "scripts/git_network_lease.py", "scripts/windows_local_lease.py", "scripts/windows-local-lease.ps1",
                "scripts/windows-local-lease.cs", "scripts/windows-lease-process.cs", "scripts/repair-workflow-lease-native.cs",
                "scripts/review_runtime.py", "scripts/merge_parent_coverage.py",
                "references/group-review.md", "references/resource-checks.md")
    for relative in required:
        if not (skill / relative).is_file():
            raise ValueError(f"套件缺少必要檔案：{relative}")
    validate_metadata(skill)
    files = []
    for path in sorted(skill.rglob("*")):
        if path.is_symlink() or (getattr(path, "is_junction", lambda: False)()):
            raise ValueError(f"套件不能包含連結：{path}")
        if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        files.append(path)
    validate_links(skill, files)
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / f"release-reviewer-{version}.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as stream:
        for path in files:
            item = ZipInfo("release-reviewer/" + path.relative_to(skill).as_posix(), (1980, 1, 1, 0, 0, 0))
            item.compress_type = ZIP_DEFLATED
            item.external_attr = 0o100644 << 16
            stream.writestr(item, canonical_bytes(path))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parents[1]
    parser.add_argument("--skill-dir", type=Path, default=root / "skills/release-reviewer")
    parser.add_argument("--output-dir", type=Path, default=root / "dist")
    args = parser.parse_args()
    print(build_release(args.skill_dir, args.output_dir))


if __name__ == "__main__":
    main()
