#!/usr/bin/env python3
"""Validate a tagged Skill package and publish its exact ZIP/checksum assets."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile

VERSION_PATH = Path("skills/release-reviewer/VERSION")
NUMERIC = r"(?:0|[1-9][0-9]*)"
SCHEMA = "release-reviewer-ci-proof/v1"
WORKFLOW = ".github/workflows/ci.yml"
CANONICAL = "windows-py3.14"
MATRIX = {
    "windows-py3.10": ["Windows", "3.10"],
    "windows-py3.14": ["Windows", "3.14"],
}
MAX_RUN_AGE = dt.timedelta(days=14)


class ReleaseError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def version(root):
    value = (root / VERSION_PATH).read_text(encoding="utf-8").strip()
    require(bool(re.fullmatch(rf"{NUMERIC}\.{NUMERIC}\.{NUMERIC}", value)),
            "VERSION must be a stable X.Y.Z value")
    return value


def asset_names(value):
    return [f"release-reviewer-{value}.zip", f"release-reviewer-{value}.zip.sha256"]


def git(root, *arguments):
    result = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True,
                            timeout=60, check=False)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ReleaseError("Git command failed: " + (detail or " ".join(arguments)))
    return result.stdout.decode("utf-8", errors="replace").strip()


def validate_tag_target(root, tag):
    selected_version = version(root)
    require(tag == "v" + selected_version, "Tag/version mismatch")
    head = git(root, "rev-parse", "HEAD")
    event_sha = os.environ.get("GITHUB_SHA")
    if event_sha:
        require(head == event_sha, "Checkout differs from the workflow event commit")
    tagged = git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}")
    require(tagged == head, "Release tag does not point to the checked out commit")
    main = git(root, "rev-parse", "refs/remotes/origin/main")
    result = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", head, main],
                            capture_output=True, timeout=60, check=False)
    require(result.returncode == 0, "Release commit is not contained in current main")
    return head


def _validate_checksums(files, selected_version, digests=None):
    expected = set(asset_names(selected_version))
    require(set(files) == expected, "Release asset inventory differs")
    archive_name, checksum_name = asset_names(selected_version)
    try:
        lines = files[checksum_name].decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ReleaseError("Checksum file is not UTF-8") from exc
    require(len(lines) == 1, "Checksum file must contain exactly one entry")
    match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9_.+-]*)", lines[0])
    require(match is not None and match[2] == archive_name, "Malformed checksum entry")
    archive_digest = digests.get(archive_name) if digests is not None else digest(files[archive_name])
    require(archive_digest == match[1], "ZIP checksum differs")


def validate_checksums(files, selected_version):
    _validate_checksums(files, selected_version)


def _load_assets(directory, selected_version):
    expected = set(asset_names(selected_version))
    require(directory.is_dir() and not directory.is_symlink(), "Artifact directory is missing or linked")
    entries = list(directory.iterdir())
    require({path.name for path in entries} == expected and
            all(path.is_file() and not path.is_symlink() for path in entries),
            "Artifact directory must contain only the expected ZIP and checksum")
    files = {path.name: path.read_bytes() for path in entries}
    asset_digests = {name: digest(data) for name, data in files.items()}
    _validate_checksums(files, selected_version, asset_digests)
    return files, asset_digests


def load_assets(directory, selected_version):
    files, _ = _load_assets(directory, selected_version)
    return files


def release_identity(root, repository):
    require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)),
            "Invalid GitHub repository")
    sha = git(root, "rev-parse", "HEAD")
    require(bool(re.fullmatch(r"[0-9a-f]{40}", sha)), "Invalid source SHA")
    return {"repository": repository, "sha": sha, "workflow": WORKFLOW,
            "version": version(root), "matrix": MATRIX, "canonical": CANONICAL}


def record(root, repository, directory):
    source = release_identity(root, repository)
    actual = [platform.system(), f"{sys.version_info.major}.{sys.version_info.minor}"]
    require(actual == MATRIX[CANONICAL], "Canonical release artifact requires Windows/Python 3.14")
    require(os.environ.get("GITHUB_ACTIONS") == "true", "Only GitHub Actions may record proof")
    require(os.environ.get("GITHUB_SHA") == source["sha"], "Checkout is not the workflow SHA")
    require(not (directory / "release-proof.json").exists(), "Release proof already exists")
    files, file_digests = _load_assets(directory, source["version"])
    proof = {"schema": SCHEMA, "identity": source, "cell": CANONICAL, "environment": actual,
             "run_id": int(os.environ["GITHUB_RUN_ID"]),
             "run_attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
             "event": os.environ["GITHUB_EVENT_NAME"], "ref": os.environ["GITHUB_REF"],
             "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
             "files": {name: {"sha256": file_digests[name], "bytes": len(data)}
                       for name, data in files.items()}}
    if os.environ.get("RELEASE_OBSERVED_CHECK") == "review.release-inventory/v1":
        proof["checks"] = {"review.release-inventory/v1": "passed"}
    (directory / "release-proof.json").write_text(
        json.dumps(proof, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return proof


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        require(urllib.parse.urlparse(new_url).scheme == "https", "Refusing non-HTTPS redirect")
        redirected = super().redirect_request(request, fp, code, message, headers, new_url)
        if urllib.parse.urlparse(new_url).netloc != urllib.parse.urlparse(request.full_url).netloc:
            redirected.remove_header("Authorization")
        return redirected


class GitHub:
    def __init__(self, repository, token):
        require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)),
                "Invalid GitHub repository")
        self.repository = repository
        self.token = token
        self.opener = urllib.request.build_opener(SafeRedirect())

    def request(self, path, method="GET", data=None, raw=False, content_type=None):
        url = path if path.startswith("https://") else f"https://api.github.com/repos/{self.repository}/{path}"
        parsed = urllib.parse.urlparse(url)
        require(parsed.hostname in {"api.github.com", "uploads.github.com"}, "Unexpected GitHub API host")
        release_asset = re.fullmatch(r"/repos/[^/]+/[^/]+/releases/assets/\d+", parsed.path)
        accept = "application/octet-stream" if raw and method == "GET" and release_asset else "application/vnd.github+json"
        headers = {"Accept": accept, "User-Agent": "release-reviewer-release", "X-GitHub-Api-Version": "2022-11-28",
                   "Authorization": "Bearer " + self.token}
        if data is not None and not isinstance(data, bytes):
            data = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=120) as response:
                result = response.read()
            return result if raw else json.loads(result) if result else None
        except urllib.error.HTTPError as error:
            if error.code == 404 and method == "GET":
                return None
            raise ReleaseError(f"GitHub {method} failed with HTTP {error.code}") from None

    def pages(self, path, key):
        rows, page = [], 1
        while True:
            separator = "&" if "?" in path else "?"
            result = self.request(f"{path}{separator}per_page=100&page={page}")
            if (key == "releases" and path == "releases") or (
                    key == "assets" and re.fullmatch(r"releases/\d+/assets", path)):
                require(isinstance(result, list), "Incomplete GitHub release list response")
                batch = result
            else:
                require(isinstance(result, dict) and isinstance(result.get(key), list),
                        "Incomplete GitHub list response")
                batch = result[key]
            rows.extend(batch)
            if len(batch) < 100:
                return rows
            page += 1
            require(page <= 1000, "GitHub pagination limit exceeded")


def timestamp(value):
    require(isinstance(value, str), "CI timestamp is missing or invalid")
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(parsed.tzinfo is not None, "CI timestamps must include timezone")
    return parsed.astimezone(dt.timezone.utc)


def validate_run(run, source, *, fallback=False, current_run=None, tag=None, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    require(run and run.get("head_sha") == source["sha"], "Run SHA differs")
    require((run.get("head_repository") or {}).get("full_name") == source["repository"],
            "Run source repository differs")
    require(run.get("path", "").split("@", 1)[0] == source["workflow"], "Run workflow differs")
    age = now - timestamp(run["created_at"])
    require(dt.timedelta(minutes=-5) <= age <= MAX_RUN_AGE, "CI proof is expired or future-dated")
    if fallback:
        require(current_run and str(run["id"]) == str(current_run),
                "Fallback must use the current release run")
        require(run["event"] == "push" and run["head_branch"] == tag,
                "Fallback must be the matching pushed tag")
        require(run["status"] in {"in_progress", "completed"}, "Fallback run is not active/completed")
        require(run.get("conclusion") in {None, "success"}, "Fallback run failed")
    else:
        require(run["event"] in {"push", "workflow_dispatch"} and run["head_branch"] == "main",
                "Only main CI proof is trusted")
        require(run["status"] == "completed" and run.get("conclusion") == "success",
                "Main CI run did not succeed")


def matrix_jobs(jobs, cells):
    result = {}
    for cell in cells:
        candidates = [job for job in jobs if job["name"].endswith("[" + cell + "]")]
        require(candidates, "Missing matrix cell: " + cell)
        latest = max(int(job.get("run_attempt", 1)) for job in candidates)
        candidates = [job for job in candidates if int(job.get("run_attempt", 1)) == latest]
        require(len(candidates) == 1, "Duplicate matrix cell: " + cell)
        job = candidates[0]
        require(job["status"] == "completed" and job["conclusion"] == "success",
                "Matrix cell did not succeed: " + cell)
        result[cell] = job
    return result


def unpack_artifact(raw):
    result = {}
    require(len(raw) <= 512 * 1024 * 1024, "Artifact archive too large")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        require(len(archive.infolist()) <= 20, "Unexpected artifact member count")
        total = 0
        for info in archive.infolist():
            name = info.filename
            require(not info.is_dir() and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", name),
                    "Unsafe artifact member")
            require(name not in result and (info.external_attr >> 16) & 0o170000 != 0o120000,
                    "Duplicate or linked artifact member")
            total += info.file_size
            require(total <= 512 * 1024 * 1024, "Expanded artifact too large")
            result[name] = archive.read(info)
    return result


def verify_artifact(api, run, source, job, *, fallback=False, tag=None):
    attempt = int(job.get("run_attempt", 1))
    name = f"release-package-{source['sha']}-{attempt}"
    artifacts = api.pages(f"actions/runs/{run['id']}/artifacts", "artifacts")
    matches = [artifact for artifact in artifacts if artifact.get("name") == name]
    require(len(matches) == 1 and not matches[0].get("expired"),
            "Missing/expired/duplicate canonical release artifact")
    artifact = matches[0]
    expires_at = artifact.get("expires_at")
    require(expires_at and timestamp(expires_at) > dt.datetime.now(dt.timezone.utc),
            "Release proof artifact has expired")
    provenance = artifact.get("workflow_run") or {}
    require(provenance.get("id") == run["id"] and provenance.get("head_sha") == source["sha"],
            "Artifact run provenance differs")
    raw = api.request(f"actions/artifacts/{artifact['id']}/zip", raw=True)
    require(isinstance(raw, bytes), "Artifact unavailable")
    require(artifact.get("digest") == "sha256:" + digest(raw), "Artifact archive digest differs/missing")
    files = unpack_artifact(raw)
    require("release-proof.json" in files, "Artifact has no release proof")
    proof = json.loads(files.pop("release-proof.json"))
    require(proof.get("schema") == SCHEMA and proof.get("identity") == source,
            "Proof source/workflow/matrix differs")
    require(proof.get("run_id") == run["id"] and proof.get("run_attempt") == attempt and
            proof.get("cell") == CANONICAL, "Proof run/cell differs")
    require(proof.get("environment") == MATRIX[CANONICAL], "Proof environment differs")
    expected_ref = "refs/tags/" + tag if fallback else "refs/heads/main"
    if fallback:
        require(proof.get("event") == "push" and run["event"] == "push" and run["head_branch"] == tag,
                "Fallback proof event/ref differs")
    else:
        require(proof.get("event") == run["event"] and run["event"] in {"push", "workflow_dispatch"} and
                run["head_branch"] == "main", "Main proof event/ref differs")
    require(proof.get("ref") == expected_ref, "Proof event/ref differs")
    require(timestamp(run["created_at"]) - dt.timedelta(minutes=5) <= timestamp(proof["created_at"]) <=
            dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5), "Invalid proof timestamp")
    expected = set(asset_names(source["version"]))
    require(set(files) == expected == set(proof.get("files", {})), "Artifact file inventory differs")
    file_digests = {}
    for filename, data in files.items():
        file_digest = digest(data)
        file_digests[filename] = file_digest
        require(proof["files"][filename] == {"sha256": file_digest, "bytes": len(data)},
                "Release asset digest differs: " + filename)
    _validate_checksums(files, source["version"], file_digests)
    return files


def verified_run(api, run_id, source, *, fallback=False, current_run=None, tag=None):
    run = api.request(f"actions/runs/{run_id}")
    validate_run(run, source, fallback=fallback, current_run=current_run, tag=tag)
    attempts = int(run.get("run_attempt", 1))
    require(1 <= attempts <= 100, "Unexpected workflow attempt count")
    history = []
    for attempt in range(1, attempts + 1):
        for job in api.pages(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs"):
            history.append(dict(job, run_attempt=attempt))
    jobs = matrix_jobs(history, MATRIX)
    files = verify_artifact(api, run, source, jobs[CANONICAL], fallback=fallback, tag=tag)
    return run, files


def select(api, source):
    path = (f"actions/workflows/{Path(source['workflow']).name}/runs?"
            f"head_sha={source['sha']}&branch=main&status=success")
    for run in api.pages(path, "workflow_runs"):
        try:
            verified_run(api, run["id"], source)
            return str(run["id"])
        except (ReleaseError, KeyError, ValueError, TypeError, zipfile.BadZipFile):
            continue
    return ""


def find_release(api, tag):
    release = api.request("releases/tags/" + urllib.parse.quote(tag, safe=""))
    if release is None or release.get("draft"):
        matches = [item for item in api.pages("releases", "releases") if item.get("tag_name") == tag]
        require(len(matches) <= 1, "Ambiguous releases for this tag")
        if release is not None:
            require(matches and matches[0].get("id") == release.get("id"),
                    "Draft identity changed during lookup")
        release = matches[0] if matches else None
    if release is not None:
        require(release.get("tag_name") == tag, "Existing release tag differs")
    return release


def verify_assets(api, release, files, *, complete):
    assets = api.pages(f"releases/{release['id']}/assets", "assets")
    names = [asset.get("name") for asset in assets]
    require(len(set(names)) == len(names), "Duplicate release assets")
    require(set(names) <= set(files), "Existing release has unexpected assets")
    if complete:
        require(set(names) == set(files), "Release has missing assets")
    for asset in assets:
        data = api.request(f"releases/assets/{asset['id']}", raw=True)
        require(isinstance(data, bytes) and data == files[asset["name"]],
                "Release asset conflicts: " + asset["name"])
    return set(names)


def publish_assets(api, root, tag, files, *, proof_run_id=None):
    selected_version = version(root)
    asset_digests = {name: digest(data) for name, data in files.items()}
    _validate_checksums(files, selected_version, asset_digests)
    source_sha = validate_tag_target(root, tag)
    release = find_release(api, tag)
    if release is None:
        notes = api.request("releases/generate-notes", "POST",
                            {"tag_name": tag, "target_commitish": source_sha})
        verification = ("\n\n## Verification\n\n"
                        f"- Source commit: `{source_sha}`\n"
                        "- ZIP checksum: verified before publication.\n")
        if proof_run_id:
            verification += (f"- Complete configured CI matrix: "
                             f"https://github.com/{api.repository}/actions/runs/{proof_run_id}\n")
        release = api.request("releases", "POST", {
            "tag_name": tag, "target_commitish": source_sha, "name": tag,
            "body": notes["body"] + verification, "draft": True, "prerelease": False})
        require(release.get("draft") and release.get("tag_name") == tag and
                release.get("target_commitish") == source_sha,
                "Created draft does not match the validated source")
    if release.get("draft"):
        require(release.get("target_commitish") == source_sha, "Draft release source differs")
        existing = verify_assets(api, release, files, complete=False)
        upload_base = release["upload_url"].split("{", 1)[0]
        for name in sorted(set(files) - existing):
            upload_url = upload_base + "?name=" + urllib.parse.quote(name, safe="")
            api.request(upload_url, "POST", files[name], content_type="application/octet-stream")
        verify_assets(api, release, files, complete=True)
        validate_tag_target(root, tag)
        release = api.request(f"releases/{release['id']}", "PATCH", {"draft": False})
        require(not release.get("draft") and release.get("tag_name") == tag,
                "Release was not published as requested")
    verify_assets(api, release, files, complete=True)
    return {"tag": tag, "sha": source_sha, "url": release["html_url"],
            "assets": {name: {"sha256": asset_digests[name], "bytes": len(data)}
                       for name, data in sorted(files.items())}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check-tag", "verify", "record", "select", "publish", "describe"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--artifact-dir", type=Path)
    parser.add_argument("--tag", default=os.environ.get("GITHUB_REF_NAME", ""))
    parser.add_argument("--run-id")
    parser.add_argument("--fallback-current-run", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    artifact_dir = (args.artifact_dir or root / "dist").resolve()
    try:
        if args.command == "describe":
            require(args.repository, "GITHUB_REPOSITORY is required")
            source = release_identity(root, args.repository)
            result = {"repository": source["repository"], "sha": source["sha"],
                      "workflow": Path(source["workflow"]).name, "version": source["version"],
                      "cells": source["matrix"], "canonical": source["canonical"]}
        elif args.command == "check-tag":
            result = {"tag": args.tag, "sha": validate_tag_target(root, args.tag)}
        elif args.command == "verify":
            files, asset_digests = _load_assets(artifact_dir, version(root))
            result = {"assets": {name: {"sha256": asset_digests[name], "bytes": len(data)}
                                 for name, data in sorted(files.items())}}
        elif args.command == "record":
            require(args.repository, "GITHUB_REPOSITORY is required")
            result = record(root, args.repository, artifact_dir)
        elif args.command == "select":
            require(args.repository, "GITHUB_REPOSITORY is required")
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
            require(token, "GitHub token missing")
            source = release_identity(root, args.repository)
            selected = select(GitHub(args.repository, token), source)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                with args.output.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write("reuse_run_id=" + selected + "\n")
            result = {"reuse_run_id": selected}
        else:
            require(args.repository, "GITHUB_REPOSITORY is required")
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
            require(token, "GitHub token missing")
            source = release_identity(root, args.repository)
            require(args.tag == "v" + source["version"], "Tag/version mismatch")
            api = GitHub(args.repository, token)
            current_run = os.environ.get("GITHUB_RUN_ID")
            reuse_run_id = args.run_id or os.environ.get("REUSE_RUN_ID")
            run_id = reuse_run_id or current_run
            fallback = not reuse_run_id and args.fallback_current_run
            require(run_id and (reuse_run_id or fallback),
                    "Proof run ID or current-run fallback is required")
            run, files = verified_run(api, run_id, source, fallback=fallback,
                                      current_run=current_run, tag=args.tag)
            result = publish_assets(api, root, args.tag, files, proof_run_id=run["id"])
        encoded = json.dumps(result, sort_keys=True, indent=2) + "\n"
        if args.output and args.command != "select":
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded, encoding="utf-8")
        print(encoded, end="")
        return 0
    except (ReleaseError, KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError,
            zipfile.BadZipFile) as error:
        print("release-ci: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
