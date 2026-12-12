"""The selected repository must not inherit a caller's unrelated Git state."""
import os
from unittest import mock

from support import RepoTest, evidence, git, init_repo, write
import git_support


class GitEnvironmentTests(RepoTest):
    def test_capture_and_legacy_evidence_use_selected_repo(self):
        other = init_repo(self.root, "other")
        write(other, "other.py", "other = True\n")
        git(other, "add", ".")
        git(other, "commit", "-m", "other")
        expected = git(self.repo, "rev-parse", "HEAD")
        expected_count = git(self.repo, "rev-list", "--count", "HEAD")
        other_head = git(other, "rev-parse", "HEAD")
        self.assertNotEqual(expected, other_head)
        shallow, graft = self.root / "inherited-shallow", self.root / "inherited-grafts"
        shallow.write_text(expected + "\n", encoding="ascii")
        graft.write_text(expected + "\n", encoding="ascii")
        git_dir = other / ".git"
        inherited = {
            "GIT_DIR": str(git_dir), "GIT_COMMON_DIR": str(git_dir), "GIT_WORK_TREE": str(other),
            "GIT_INDEX_FILE": str(git_dir / "index"), "GIT_OBJECT_DIRECTORY": str(git_dir / "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(git_dir / "objects"),
            "GIT_SHALLOW_FILE": str(shallow), "GIT_GRAFT_FILE": str(graft),
        }
        with mock.patch.dict(os.environ, inherited):
            self.assertEqual(expected, str(git_support.run_git(self.repo, ["rev-parse", "HEAD"])).strip())
            self.assertEqual("false", str(git_support.run_git(self.repo, ["rev-parse", "--is-shallow-repository"])).strip())
            self.assertEqual(expected_count, str(git_support.run_git(self.repo, ["rev-list", "--count", "HEAD"])).strip())
            code, output, _ = git_support.run_git_capture(self.repo, ["rev-parse", "HEAD"])
            self.assertEqual((0, expected), (code, output.strip()))
            self.assertTrue(git_support.git_ok(self.repo, ["cat-file", "-e", expected + "^{commit}"]))
            context, manifest = self.capture()
            self.assertEqual(expected, manifest["head_sha"])
            _, owned_environment = evidence.source_version(manifest, context, "head")
            self.assertEqual(b"false\n", evidence.command(
                manifest, ["rev-parse", "--is-shallow-repository"], env=owned_environment))
            legacy = {**manifest, "snapshot_policy": None,
                      "repositories": [{**repo, "snapshot": None} for repo in manifest["repositories"]]}
            self.assertIn(b"def average", evidence.read_blob(legacy, context, "head", "src/service.py"))
            self.assertEqual(other_head, str(git_support.run_git(
                self.repo, ["rev-parse", "HEAD"], env={"GIT_DIR": str(git_dir)})).strip())
