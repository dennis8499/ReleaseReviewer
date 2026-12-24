"""Record only an observed passing test, never a skip or a suite-level inference."""
import argparse
import datetime as dt
import json
import os
import platform
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CHECK = 'review.release-inventory/v1'
CASE = 'test_release_inventory.ReleaseInventoryTests.test_new_production_api_config_and_table_publish_pending_checks'


class ObservedResult(unittest.TextTestResult):
    observed = False

    def addSuccess(self, test):
        super().addSuccess(test)
        if test.id() == CASE:
            self.observed = True


def verify_payload(expected, supplied):
    # Compression metadata may differ. Bind the preview to the actual bytes
    # the caller supplies, only after checking every regular file.
    if expected.name != supplied.name:
        raise ValueError("Unexpected preview package name")
    with zipfile.ZipFile(expected) as built, zipfile.ZipFile(supplied) as actual:
        if sorted(built.namelist()) != sorted(actual.namelist()):
            raise ValueError("Preview package inventory differs")
        for item in actual.infolist():
            if ((item.external_attr >> 16) & 0o170000 not in (0, 0o100000)
                    or item.file_size != built.getinfo(item.filename).file_size
                    or actual.read(item) != built.read(item.filename)):
                raise ValueError("Preview package differs: " + item.filename)


def preview_input(supplied):
    from package_release import build_release
    from release_ci import digest, git

    skill = ROOT / "skills/release-reviewer"
    version = (skill / "VERSION").read_text(encoding="utf-8").strip()
    sha = git(ROOT, "rev-parse", "HEAD")
    if git(ROOT, "status", "--porcelain", "--untracked-files=all", "--", "skills/release-reviewer"):
        raise ValueError("Local evidence requires committed Skill content")
    with tempfile.TemporaryDirectory() as folder:
        package = build_release(skill, Path(folder))
        if supplied:
            data = supplied.read_bytes()
            copy = Path(folder) / "input" / supplied.name
            copy.parent.mkdir()
            copy.write_bytes(data)
            verify_payload(package, copy)
        else:
            data = package.read_bytes()
    return {"schema": "review-preview/v1", "repository": "dennis8499/ReleaseReviewer", "sha": sha,
            "version": version, "environment": [platform.system(), f"{sys.version_info.major}.{sys.version_info.minor}"],
            "checks": {CHECK: "passed"}, "files": {package.name: digest(data)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview-dir", type=Path, help="Only run the reusable case and write a local-only preview")
    parser.add_argument("--preview-archive", type=Path, help="Verify and bind a specific official ZIP")
    options = parser.parse_args()
    if options.preview_archive and not options.preview_dir:
        parser.error("--preview-archive requires --preview-dir")
    if options.preview_dir and (os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")):
        parser.error("Preview mode is unavailable in CI")
    if options.preview_dir:
        before = preview_input(options.preview_archive)

    sys.path.insert(0, str(ROOT))
    if options.preview_dir:
        sys.path.insert(0, str(ROOT / "tests"))
        suite = unittest.defaultTestLoader.loadTestsFromName(CASE)
    else:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=2, resultclass=ObservedResult).run(suite)
    if not result.wasSuccessful() or not result.testsRun:
        return 1
    if options.preview_dir:
        if not result.observed or preview_input(options.preview_archive) != before:
            raise ValueError("Missing passing case or package changed during verification")
        before["created_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        options.preview_dir.mkdir(parents=True, exist_ok=True)
        path = options.preview_dir / "ReleaseReviewer.json"
        path.write_text(json.dumps(before, indent=2) + "\n", encoding="utf-8")
        print("Local preview:", path)
    elif result.observed and os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as stream:
            print("RELEASE_OBSERVED_CHECK=" + CHECK, file=stream)
    print("Reusable check:", CHECK if result.observed else "not observed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
