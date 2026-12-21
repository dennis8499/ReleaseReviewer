#!/usr/bin/env python3
"""Validate a tagged Skill package and publish its exact ZIP/checksum assets."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

VERSION_PATH = Path("skills/release-reviewer/VERSION")
NUMERIC = r"(?:0|[1-9][0-9]*)"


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


def publish_assets(api, root, tag, files):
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
    parser.add_argument("command", choices=("check-tag", "verify", "publish"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--artifact-dir", type=Path)
    parser.add_argument("--tag", default=os.environ.get("GITHUB_REF_NAME", ""))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    artifact_dir = (args.artifact_dir or root / "dist").resolve()
    try:
        if args.command == "check-tag":
            result = {"tag": args.tag, "sha": validate_tag_target(root, args.tag)}
        elif args.command == "verify":
            files, asset_digests = _load_assets(artifact_dir, version(root))
            result = {"assets": {name: {"sha256": asset_digests[name], "bytes": len(data)}
                                 for name, data in sorted(files.items())}}
        else:
            require(args.repository, "GITHUB_REPOSITORY is required")
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
            require(token, "GitHub token missing")
            files = load_assets(artifact_dir, version(root))
            api = GitHub(args.repository, token)
            result = publish_assets(api, root, args.tag, files)
        encoded = json.dumps(result, sort_keys=True, indent=2) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded, encoding="utf-8")
        print(encoded, end="")
        return 0
    except (ReleaseError, KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        print("release-ci: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
