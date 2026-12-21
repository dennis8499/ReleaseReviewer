import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from support import ROOT, SKILL, RepoTest, command_env, draft_for, python, save_draft

spec = importlib.util.spec_from_file_location("package_release", ROOT / "scripts/package_release.py")
packaging = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packaging)


class PackageStructureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="release-reviewer-package-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_skill_and_agent_metadata_are_validated(self):
        import shutil

        cases = (
            ("missing-frontmatter", "SKILL.md", "# Missing metadata\n", "frontmatter"),
            ("invalid-frontmatter-yaml", "SKILL.md",
             "---\nname: [unfinished\ndescription: A skill.\n---\n", "YAML"),
            ("missing-description", "SKILL.md", "---\nname: release-reviewer\n---\n# Skill\n", "description"),
            ("wrong-name", "SKILL.md", "---\nname: another-skill\ndescription: A skill.\n---\n", "release-reviewer"),
            ("invalid-agent-yaml", "agents/openai.yaml", "interface: [unterminated\n", "YAML"),
            ("missing-agent-field", "agents/openai.yaml",
             "interface:\n  display_name: Name\n  short_description: Summary\n", "default_prompt"),
            ("invalid-agent-type", "agents/openai.yaml",
             "interface:\n  display_name: 5\n  short_description: Summary\n  default_prompt: Prompt\n", "display_name"),
        )
        for folder, relative, content, message in cases:
            with self.subTest(case=folder):
                copied = self.root / folder
                shutil.copytree(SKILL, copied)
                (copied / relative).write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    packaging.build_release(copied, self.root / f"dist-{folder}")

    def test_check_references_and_all_helper_imports(self):
        import shutil
        copied = self.root / "package-contract"
        shutil.copytree(SKILL, copied)
        for name in ("scripts/review_paging.py", "references/fast-session.md", "references/report-style.md",
                     "references/review-examples.md", "references/runtime-controls.md"):
            with self.subTest(name=name):
                (copied / name).unlink()
                with self.assertRaisesRegex(ValueError, Path(name).stem):
                    packaging.build_release(copied, self.root / "missing")
                shutil.copyfile(SKILL / name, copied / name)
        with (copied / "SKILL.md").open("a", encoding="utf-8") as f:
            f.write("\n[missing](references/missing.md#heading)\n")
        with self.assertRaisesRegex(ValueError, "missing.md"):
            packaging.build_release(copied, self.root / "bad-link")
        archive = packaging.build_release(SKILL, self.root / "import-check")
        with ZipFile(archive) as package:
            package.extractall(self.root / "installed")
        scripts = self.root / "installed/release-reviewer/scripts"
        command = ("import importlib,sys; sys.path.insert(0,sys.argv[1]); "
                   "[importlib.import_module(name) for name in sys.argv[2:]]")
        subprocess.run([sys.executable, "-I", "-B", "-c", command, str(scripts),
                        *sorted(p.stem for p in scripts.glob("*.py"))],
                       cwd=self.root, env=command_env(), check=True)

    def test_package_requires_the_capability_manifest(self):
        import shutil
        copied = self.root / "missing-capability-manifest"
        shutil.copytree(SKILL, copied)
        (copied / "release-capabilities.json").unlink(missing_ok=True)
        with self.assertRaisesRegex(ValueError, "release-capabilities.json"):
            packaging.build_release(copied, self.root / "incomplete-capability-package")

    def test_package_requires_the_read_only_session_module(self):
        import shutil
        copied = self.root / "missing-readonly-skill"
        shutil.copytree(SKILL, copied)
        (copied / "scripts/review_readonly.py").unlink()
        with self.assertRaisesRegex(ValueError, "review_readonly"):
            packaging.build_release(copied, self.root / "incomplete-package")

    def test_crlf_text_payload_is_canonical_and_binary_is_exact(self):
        import shutil
        copied = self.root / "crlf-skill"
        shutil.copytree(SKILL, copied)
        original = (copied / "SKILL.md").read_bytes().replace(b"\r\n", b"\n")
        (copied / "SKILL.md").write_bytes(original.replace(b"\n", b"\r\n"))
        (copied / "fixture.bin").write_bytes(b"\x00\r\n\xff")
        archive = packaging.build_release(copied, self.root / "canonical")
        with ZipFile(archive) as packaged:
            self.assertEqual(original, packaged.read("release-reviewer/SKILL.md"))
            self.assertEqual(b"\x00\r\n\xff", packaged.read("release-reviewer/fixture.bin"))

    def test_deterministic_zip_contains_only_installable_skill(self):
        first = packaging.build_release(SKILL, self.root / "one")
        second = packaging.build_release(SKILL, self.root / "two")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertTrue(first.with_suffix(".zip.sha256").is_file())
        with ZipFile(first) as archive:
            names = archive.namelist()
            self.assertTrue(all(n.startswith("release-reviewer/") for n in names))
            self.assertFalse(any("tests/" in n or "__pycache__" in n for n in names))
            self.assertIn("release-reviewer/scripts/git_support.py", names)

    def test_packaged_capabilities_hash_matches_the_canonical_installed_payload(self):
        archive = packaging.build_release(SKILL, self.root / "capability-dist")
        with ZipFile(archive) as zipped:
            zipped.extractall(self.root / "capability-install")
            declaration = json.loads(zipped.read("release-reviewer/release-capabilities.json"))
            rows = [[name.removeprefix("release-reviewer/"), hashlib.sha256(zipped.read(name)).hexdigest()]
                    for name in sorted(zipped.namelist())]
        expected_sha = hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        script = self.root / "capability-install/release-reviewer/scripts/review_session.py"
        runtime = self.root / "capabilities-runtime"
        result = python(script, "capabilities", "--workspace", self.root, "--runtime-root", runtime,
                        "--expected-payload-sha256", expected_sha)
        self.assertEqual(0, result.returncode, result.stderr)
        capability = json.loads(result.stdout)
        self.assertEqual(declaration, {key: capability[key] for key in declaration})
        self.assertEqual((SKILL / "VERSION").read_text(encoding="utf-8").strip(), capability["skill_version"])
        self.assertEqual(expected_sha, capability["payload_sha256"])
        self.assertEqual(len(rows), capability["payload_files"])
        self.assertEqual(str(runtime), capability["runtime_root"])
        self.assertFalse(runtime.exists())
        self.assertTrue(capability["features"]["read_window"])


class PackageIntegrationTests(RepoTest):
    def test_unpacked_skill_captures_and_publishes_without_merge_reviewer(self):
        archive = packaging.build_release(SKILL, self.root / "dist")
        with ZipFile(archive) as zipped:
            zipped.extractall(self.root / "standalone")
        scripts = self.root / "standalone/release-reviewer/scripts"
        result = python(scripts / "git_review_context.py", "--workspace", self.repo,
                        "--project", self.repo, "--base", "main", "--head", "feature", "--pretty")
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(result.stdout)
        context = Path(manifest["context_dir"])
        self.contexts.append(context)
        result = python(scripts / "release_report.py", "--context-dir", context,
                        "--result", save_draft(context, draft_for(manifest)))
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual({"markdown_report"}, set(output))
        report = Path(output["markdown_report"])
        self.assertTrue(report.is_file())
        self.assertEqual(self.repo / "review-reports", report.parent)
        self.assertEqual([report], list((self.repo / "review-reports").glob("release-review-*.md")))
        self.assertFalse(context.exists())

    def test_unpacked_session_reads_worklist_and_publishes(self):
        archive = packaging.build_release(SKILL, self.root / "session-dist")
        with ZipFile(archive) as zipped:
            zipped.extractall(self.root / "session-standalone")
        script = self.root / "session-standalone/release-reviewer/scripts/review_session.py"
        runtime = self.root / "session-runtime"
        started = python(script, "start", "--workspace", self.root, "--project", self.repo,
                         "--base", "main", "--head", "feature", "--runtime-root", runtime)
        self.assertEqual(0, started.returncode, started.stderr)
        start = json.loads(started.stdout)
        context = Path(start["context_dir"])
        args = ["--runtime-root", runtime, "--request-id", start["request_id"]]
        step = python(script, "step", *args, "--worklist", context / "review-worklist.json", "--response-format", "auto")
        self.assertEqual(0, step.returncode, step.stderr)
        response = json.loads(step.stdout)
        self.assertTrue(response.get("complete", response.get("evidence_complete")))
        manifest = json.loads((context / "manifest.json").read_text(encoding="utf-8"))
        save_draft(context, draft_for(manifest))
        checked = python(script, "check", *args)
        self.assertEqual(0, checked.returncode, checked.stderr)
        finished = python(script, "finish", *args)
        self.assertEqual(0, finished.returncode, finished.stderr)
        published = json.loads(finished.stdout)
        self.assertTrue(Path(published["report_path"]).is_file())
        self.assertFalse(context.exists())
