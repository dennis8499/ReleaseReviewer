"""Offline tests for tag validation, checksums, and idempotent release publishing."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
import urllib.parse
import urllib.request
import zipfile

SCRIPT = Path(__file__).resolve().with_name("release_ci.py")
SPEC = importlib.util.spec_from_file_location("release_ci", SCRIPT)
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)


class ReleaseHelpersTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="release-ci-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        version = self.root / ci.VERSION_PATH
        version.parent.mkdir(parents=True)
        version.write_text("1.2.3\n", encoding="utf-8")

    def test_describe_emits_release_manager_ci_contract(self):
        source = {
            "repository": "owner/ReleaseReviewer",
            "sha": "a" * 40,
            "workflow": ci.WORKFLOW,
            "version": "1.2.3",
            "matrix": ci.MATRIX,
            "canonical": ci.CANONICAL,
        }
        with mock.patch.object(ci, "release_identity", return_value=source), \
                mock.patch("builtins.print") as output:
            self.assertEqual(ci.main(["describe", "--repository", source["repository"]]), 0)
        contract = json.loads(output.call_args.args[0])
        self.assertEqual(contract["repository"], source["repository"])
        self.assertEqual(contract["sha"], source["sha"])
        self.assertEqual(contract["workflow"], Path(source["workflow"]).name)
        self.assertEqual(contract["version"], source["version"])
        self.assertEqual(contract["cells"], source["matrix"])
        self.assertEqual(contract["canonical"], source["canonical"])

    @mock.patch.dict(os.environ, {"GITHUB_SHA": ""})
    def test_tag_must_match_version_point_at_head_and_be_in_main(self):
        sha = "a" * 40
        with mock.patch.object(ci, "git", side_effect=[sha, sha, "b" * 40]), \
                mock.patch.object(ci.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(ci.validate_tag_target(self.root, "v1.2.3"), sha)
            self.assertIn("--is-ancestor", run.call_args.args[0])

        with mock.patch.dict(os.environ, {"GITHUB_SHA": "b" * 40}), \
                mock.patch.object(ci, "git", return_value=sha), \
                self.assertRaisesRegex(ci.ReleaseError, "workflow event commit"):
            ci.validate_tag_target(self.root, "v1.2.3")

        with self.assertRaisesRegex(ci.ReleaseError, "Tag/version"):
            ci.validate_tag_target(self.root, "v1.2.4")
        with mock.patch.object(ci, "git", side_effect=[sha, "b" * 40]), \
                self.assertRaisesRegex(ci.ReleaseError, "does not point"):
            ci.validate_tag_target(self.root, "v1.2.3")
        with mock.patch.object(ci, "git", side_effect=[sha, sha, "b" * 40]), \
                mock.patch.object(ci.subprocess, "run", return_value=SimpleNamespace(returncode=1)), \
                self.assertRaisesRegex(ci.ReleaseError, "not contained"):
            ci.validate_tag_target(self.root, "v1.2.3")

    def test_checksum_requires_exact_asset_inventory_and_bytes(self):
        archive_name, checksum_name = ci.asset_names("1.2.3")
        archive = b"standalone skill"
        files = {archive_name: archive,
                 checksum_name: f"{hashlib.sha256(archive).hexdigest()}  {archive_name}\n".encode()}
        ci.validate_checksums(files, "1.2.3")
        for invalid in (
                {**files, archive_name: b"changed"},
                {**files, "extra.zip": b"extra"},
                {**files, checksum_name: files[checksum_name] + files[checksum_name]},
                {**files, checksum_name: b"0" * 64 + b"  other.zip\n"}):
            with self.subTest(files=invalid), self.assertRaises(ci.ReleaseError):
                ci.validate_checksums(invalid, "1.2.3")

    def test_artifact_directory_rejects_extra_files(self):
        directory = self.root / "dist"
        directory.mkdir()
        names = ci.asset_names("1.2.3")
        archive = b"standalone skill"
        (directory / names[0]).write_bytes(archive)
        (directory / names[1]).write_text(
            f"{hashlib.sha256(archive).hexdigest()}  {names[0]}\n", encoding="utf-8")
        self.assertEqual(set(names), set(ci.load_assets(directory, "1.2.3")))
        (directory / "extra.txt").write_text("extra", encoding="utf-8")
        with self.assertRaisesRegex(ci.ReleaseError, "only the expected"):
            ci.load_assets(directory, "1.2.3")

    def test_artifact_loading_reuses_digests_for_checksum_validation(self):
        directory = self.root / "dist"
        directory.mkdir()
        names = ci.asset_names("1.2.3")
        archive = b"standalone skill"
        checksum = f"{hashlib.sha256(archive).hexdigest()}  {names[0]}\n"
        (directory / names[0]).write_bytes(archive)
        (directory / names[1]).write_text(checksum, encoding="utf-8")
        with mock.patch.object(ci, "digest", wraps=ci.digest) as hash_asset:
            files = ci.load_assets(directory, "1.2.3")
        self.assertEqual(hash_asset.call_count, len(files))

    def test_verify_result_reuses_digests_from_asset_loading(self):
        directory = self.root / "dist"
        directory.mkdir()
        names = ci.asset_names("1.2.3")
        archive = b"standalone skill"
        checksum = f"{hashlib.sha256(archive).hexdigest()}  {names[0]}\n"
        (directory / names[0]).write_bytes(archive)
        (directory / names[1]).write_text(checksum, encoding="utf-8")
        with mock.patch.object(ci, "digest", wraps=ci.digest) as hash_asset, \
                mock.patch("builtins.print"):
            self.assertEqual(ci.main(["verify", "--root", str(self.root), "--artifact-dir", str(directory)]), 0)
        self.assertEqual(hash_asset.call_count, len(names))

    def test_record_requires_a_valid_package_before_writing_proof(self):
        directory = self.root / "dist"
        directory.mkdir()
        archive_name, checksum_name = ci.asset_names("1.2.3")
        archive = b"standalone skill"
        archive_path = directory / archive_name
        archive_path.write_bytes(b"changed")
        (directory / checksum_name).write_text(
            f"{hashlib.sha256(archive).hexdigest()}  {archive_name}\n", encoding="utf-8")
        sha = "a" * 40
        environment = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_SHA": sha,
            "GITHUB_RUN_ID": "10",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": "refs/heads/main",
        }
        actual = [ci.platform.system(), f"{ci.sys.version_info.major}.{ci.sys.version_info.minor}"]
        with mock.patch.dict(os.environ, environment), \
                mock.patch.dict(ci.MATRIX, {ci.CANONICAL: actual}), \
                mock.patch.object(ci, "git", return_value=sha):
            with self.assertRaisesRegex(ci.ReleaseError, "ZIP checksum differs"):
                ci.record(self.root, "owner/ReleaseReviewer", directory)
            proof_path = directory / "release-proof.json"
            self.assertFalse(proof_path.exists())
            archive_path.write_bytes(archive)
            ci.record(self.root, "owner/ReleaseReviewer", directory)

        proof = json.loads(proof_path.read_text(encoding="utf-8"))
        self.assertEqual(proof["files"][archive_name],
                         {"sha256": hashlib.sha256(archive).hexdigest(), "bytes": len(archive)})


class FakeGitHub:
    def __init__(self, files, release=None, assets=None):
        self.files = files
        self.release = release
        self.assets = list(assets or [])
        self.downloads = {}
        self.calls = []
        self.next_asset_id = 1

    def pages(self, path, key):
        if key == "releases":
            return [self.release] if self.release else []
        if key == "assets":
            return list(self.assets)
        raise AssertionError((path, key))

    def request(self, path, method="GET", data=None, raw=False, content_type=None):
        self.calls.append((path, method, data))
        if path.startswith("releases/tags/"):
            return self.release if self.release and not self.release["draft"] else None
        if path == "releases/generate-notes":
            return {"body": "Generated changes"}
        if path == "releases" and method == "POST":
            self.release = {"id": 1, "draft": True, "prerelease": False,
                            "html_url": "https://github.com/owner/ReleaseReviewer/releases/tag/v1.2.3",
                            "upload_url": "https://uploads.github.com/repos/owner/ReleaseReviewer/releases/1/assets{?name}",
                            **data}
            return self.release
        if path.startswith("https://uploads.github.com/") and method == "POST":
            name = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)["name"][0]
            asset = {"id": self.next_asset_id, "name": name}
            self.next_asset_id += 1
            self.assets.append(asset)
            self.downloads[asset["id"]] = data
            return asset
        if path.startswith("releases/assets/"):
            asset_id = int(path.rsplit("/", 1)[1])
            if raw:
                return self.downloads[asset_id]
        if path.startswith("releases/") and method == "PATCH":
            self.release.update(data)
            return self.release
        raise AssertionError((path, method))


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="release-publish-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        version = self.root / ci.VERSION_PATH
        version.parent.mkdir(parents=True)
        version.write_text("1.2.3\n", encoding="utf-8")
        archive_name, checksum_name = ci.asset_names("1.2.3")
        archive = b"exact validated release"
        self.files = {archive_name: archive,
                      checksum_name: f"{hashlib.sha256(archive).hexdigest()}  {archive_name}\n".encode()}
        self.source_sha = "a" * 40
        self.release = {"id": 1, "draft": False, "prerelease": False,
                        "html_url": "https://github.com/owner/ReleaseReviewer/releases/tag/v1.2.3",
                        "upload_url": "https://uploads.github.com/repos/owner/ReleaseReviewer/releases/1/assets{?name}",
                        "tag_name": "v1.2.3", "target_commitish": self.source_sha}

    def publish(self, api):
        with mock.patch.object(ci, "validate_tag_target", return_value=self.source_sha):
            return ci.publish_assets(api, self.root, "v1.2.3", self.files)

    def existing_api(self, *, draft=False, assets=None):
        selected_assets = list(assets if assets is not None else [
            {"id": asset_id, "name": name}
            for asset_id, name in enumerate(self.files, start=1)])
        api = FakeGitHub(self.files, {**self.release, "draft": draft}, selected_assets)
        api.downloads = {row["id"]: self.files[row["name"]] for row in selected_assets}
        api.next_asset_id = max((row["id"] for row in selected_assets), default=0) + 1
        return api

    def test_identical_formal_release_is_accepted_without_mutation(self):
        api = self.existing_api()
        result = self.publish(api)
        self.assertEqual(result["sha"], self.source_sha)
        self.assertFalse(any(method in {"POST", "PATCH"} for _, method, _ in api.calls))

    def test_publish_reuses_asset_digests_for_validation_and_result(self):
        with mock.patch.object(ci, "digest", wraps=ci.digest) as hash_asset:
            result = self.publish(self.existing_api())
        self.assertEqual(hash_asset.call_count, len(self.files))
        self.assertEqual(result["assets"], {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in sorted(self.files.items())})

    def test_conflicting_or_missing_formal_assets_are_refused(self):
        api = self.existing_api()
        changed = dict(self.files)
        archive_name, checksum_name = ci.asset_names("1.2.3")
        changed[archive_name] = b"changed bytes"
        changed[checksum_name] = f"{hashlib.sha256(changed[archive_name]).hexdigest()}  {archive_name}\n".encode()
        with mock.patch.object(ci, "validate_tag_target", return_value=self.source_sha), \
                self.assertRaisesRegex(ci.ReleaseError, "conflicts"):
            ci.publish_assets(api, self.root, "v1.2.3", changed)

        api = self.existing_api(assets=[])
        with self.assertRaisesRegex(ci.ReleaseError, "missing assets"):
            self.publish(api)

    def test_draft_resumes_missing_assets_and_finalizes(self):
        archive_name = ci.asset_names("1.2.3")[0]
        api = self.existing_api(draft=True, assets=[{"id": 1, "name": archive_name}])
        api.downloads = {1: self.files[archive_name]}
        self.publish(api)
        self.assertFalse(api.release["draft"])
        self.assertEqual({row["name"] for row in api.assets}, set(self.files))
        self.assertTrue(any(method == "PATCH" for _, method, _ in api.calls))

    def test_corrupt_draft_upload_is_rejected_without_publishing(self):
        api = self.existing_api(draft=True, assets=[])
        original_request = api.request

        def corrupt_upload(path, method="GET", data=None, raw=False, content_type=None):
            result = original_request(path, method, data, raw, content_type)
            if path.startswith("https://uploads.github.com/"):
                asset_id = result["id"]
                api.downloads[asset_id] = b"corrupt upload"
            return result

        api.request = corrupt_upload
        with self.assertRaisesRegex(ci.ReleaseError, "conflicts"):
            self.publish(api)
        self.assertTrue(api.release["draft"])
        self.assertFalse(any(method == "PATCH" for _, method, _ in api.calls))

    def test_new_release_contains_source_and_checksum_confirmation(self):
        api = FakeGitHub(self.files)
        with mock.patch.object(ci, "validate_tag_target", return_value=self.source_sha):
            result = ci.publish_assets(api, self.root, "v1.2.3", self.files)
        self.assertEqual(result["sha"], self.source_sha)
        release_body = next(data["body"] for path, method, data in api.calls
                            if path == "releases" and method == "POST")
        self.assertIn(self.source_sha, release_body)
        self.assertIn("checksum: verified", release_body)
        self.assertFalse(api.release["draft"])

    def test_cross_host_redirect_strips_token_and_refuses_http(self):
        request = urllib.request.Request("https://api.github.com/example",
                                         headers={"Authorization": "Bearer secret"})
        redirected = ci.SafeRedirect().redirect_request(
            request, None, 302, "", {}, "https://storage.example.com/file")
        self.assertFalse(redirected.has_header("Authorization"))
        with self.assertRaises(ci.ReleaseError):
            ci.SafeRedirect().redirect_request(
                request, None, 302, "", {}, "http://storage.example.com/file")

    def test_api_uses_octet_stream_only_for_release_asset_downloads(self):
        api = ci.GitHub("owner/ReleaseReviewer", "never-sent")
        for path, accept in (("releases/assets/30", "application/octet-stream"),
                             ("actions/artifacts/30/zip", "application/vnd.github+json")):
            with mock.patch.object(api.opener, "open", return_value=io.BytesIO(b"asset")) as opened:
                self.assertEqual(api.request(path, raw=True), b"asset")
                self.assertEqual(opened.call_args.args[0].get_header("Accept"), accept)


class WorkflowContractTests(unittest.TestCase):
    def test_workflow_reuses_main_proof_and_falls_back_to_full_tag_matrix(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        cells = re.findall(r"^\s+- cell: (\S+)$", text, flags=re.M)
        self.assertEqual(set(cells), {"windows-py3.10", "windows-py3.14"})
        for required in ("pull_request:",
                         "python -m pip install --disable-pip-version-check -r requirements-dev.txt",
                         "scripts/release_ci.py check-tag", "scripts/release_ci.py select",
                         "scripts/release_ci.py record",
                         "scripts/release_ci.py publish", "actions/upload-artifact@",
                         "needs: [select, tag_check, validate]", "--fallback-current-run",
                         "retention-days: 14"):
            self.assertIn(required, text)
        self.assertIn("release-package-${{ github.sha }}-${{ github.run_attempt }}", text)
        self.assertIn("reuse_run_id", text)
        self.assertIn("release-proof.json", text)
        self.assertNotIn("scripts/release_ci.py verify", text)
        self.assertNotIn("actions/download-artifact@", text)
        self.assertNotIn("--clobber", text)
        before_publish, publish = text.split("\n  publish:\n", 1)
        self.assertNotIn("contents: write", before_publish)
        self.assertIn("contents: write", publish)


class ReusableCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("verified_tests", Path(__file__).with_name("verified_tests.py"))
        cls.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runner)

    def test_only_success_for_the_named_case_is_recorded(self):
        result = self.runner.ObservedResult(io.StringIO(), True, 0)
        case = mock.Mock()
        case.id.return_value = self.runner.CASE
        result.addSkip(case, "not run")
        result.addSuccess(mock.Mock())
        self.assertFalse(result.observed)
        result.addSuccess(case)
        self.assertTrue(result.observed)

    def test_preview_accepts_different_zip_metadata_but_requires_identical_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            built = Path(tmp) / "skill.zip"
            supplied = Path(tmp) / "download" / built.name
            supplied.parent.mkdir()
            with zipfile.ZipFile(built, "w") as archive:
                archive.writestr("skill/VERSION", "1.0.0")
            with zipfile.ZipFile(supplied, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("skill/VERSION", "1.0.0")
            self.assertNotEqual(built.read_bytes(), supplied.read_bytes())
            self.runner.verify_payload(built, supplied)
            for filename in ("skill/VERSION", "extra"):
                with zipfile.ZipFile(supplied, "w") as archive:
                    archive.writestr(filename, "1.0.1")
                with self.assertRaises(ValueError):
                    self.runner.verify_payload(built, supplied)


if __name__ == "__main__":
    unittest.main()
