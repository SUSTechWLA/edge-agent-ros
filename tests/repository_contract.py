"""Regression for local working trees and CI commit-range SDD checks."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_sdd import SECTIONS, check, git
from check_release import verify
from publish_wiki import detect_repo_slug, export_wiki, parse_github_repo_slug


class SpecCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        git("init", "-q", "-b", "main")
        git("config", "user.email", "test@localhost")
        git("config", "user.name", "Contract test")
        self.spec = Path("docs/specs/SDD-007-example.md")
        self.spec.parent.mkdir(parents=True)
        self.spec.write_text("# SDD-007 Example\n" + "\n".join(f"## {s}\nAC-1 baseline\n" for s in SECTIONS), encoding="utf-8")
        Path("src").mkdir()
        Path("src/module.py").write_text("old = True\n")
        self.commit("baseline")

    def commit(self, msg):
        git("add", "-A")
        subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-qm", msg], check=True)

    def test_code_and_prompt_changes_need_new_record(self):
        Path("src/module.py").unlink()
        self.assertTrue(check("HEAD"))
        git("restore", "src/module.py")
        Path("src/new-prompt.md").write_text("return evidence")
        self.assertTrue(check("HEAD"))

    def test_changed_log_and_pr_validate(self):
        Path("src/module.py").write_text("new = True")
        self.spec.write_text(self.spec.read_text(encoding="utf-8") + "verified changed runtime\n", encoding="utf-8")
        self.assertFalse(check("HEAD"))
        self.commit("change")
        self.assertTrue(check("HEAD^", "HEAD", {"title":"broken", "body":"missing reference"}))
        self.assertFalse(check("HEAD^", "HEAD", {"title":"fix(trace): keep cause", "body":"Spec: SDD-007"}))

    def test_public_acceptance_enforces_spec_and_pr_checks(self):
        record = Path("docs/acceptance/SDD-199-diagnostic.md")
        record.parent.mkdir()
        Path("src/module.py").write_text("new = True")
        doc = self.spec.read_text(encoding="utf-8").replace("SDD-007", "SDD-199")
        record.write_text(doc.split("## 变更记录")[0], encoding="utf-8")
        self.assertTrue(check("HEAD"))
        record.write_text(doc, encoding="utf-8")
        self.assertFalse(check("HEAD"))
        self.commit("public acceptance")
        pr = {"title": "feat(sim): register a plan", "body": "Spec: SDD-007"}
        self.assertTrue(check("HEAD^", "HEAD", pr))
        pr["body"] = "Spec: SDD-199"
        self.assertFalse(check("HEAD^", "HEAD", pr))
        Path("docs/specs/SDD-199-repeat.md").write_text(doc, encoding="utf-8")
        self.assertIn("SDD-199: duplicate identifier", check("HEAD"))

    def test_unchanged_log_cannot_cover_code(self):
        Path("src/module.py").write_text("old = False")
        self.spec.write_text(self.spec.read_text(encoding="utf-8").replace("Example","Updated title"), encoding="utf-8")
        self.assertTrue(check("HEAD"))

    def test_docs_only_and_template_placeholders(self):
        Path("README.md").write_text("instructions")
        self.assertFalse(check("HEAD"))
        self.spec.write_text("# SDD-007 Example\n## 背景与价值\n<!-- fill me -->", encoding="utf-8")
        self.assertTrue(check("HEAD"))

    def test_release_requires_matching_package_tag_and_source_main(self):
        Path("src/package.xml").write_text("<package><version>0.1.1</version></package>")
        self.commit("prepare version")
        git("tag", "-a", "v0.1.1", "-m", "patch")
        Path("README.md").write_text("newer source main commit\n")
        self.commit("continue development")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        git("checkout", "-q", "--detach", "v0.1.1")
        verify("v0.1.1")
        git("tag", "v0.1.2")
        with self.assertRaisesRegex(ValueError, "annotated"):
            verify("v0.1.2")
        git("tag", "-a", "v0.1.3", "-m", "mismatched")
        with self.assertRaisesRegex(ValueError, "package version"):
            verify("v0.1.3")
        git("update-ref", "refs/remotes/origin/main", "HEAD^")
        git("update-ref", "refs/remotes/origin/release/0.1", "HEAD")
        with self.assertRaisesRegex(ValueError, "fetched refs/remotes/origin/main"):
            verify("v0.1.1")


class WikiExportContract(unittest.TestCase):
    def test_wiki_refresh_preserves_independent_research_and_navigation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(detect_repo_slug(root), "SUSTechWLA/edge-agent-ros")
            names = ("Home.md", "_Sidebar.md", "_Footer.md", "Paper.md", "Experiments.md")
            for name in names:
                (root / name).write_text("author copy " + name, encoding="utf-8")
            written = export_wiki(root, repo="SUSTechWLA/edge-agent-ros")
            self.assertIn("Architecture-and-DSH-Harness.md", written)
            for name in names:
                self.assertNotIn(name, written)
                self.assertEqual((root / name).read_text(encoding="utf-8"), "author copy " + name)

    def test_publish_wiki_auto_detects_remote_and_bundles_png_assets(self):
        self.assertEqual(
            parse_github_repo_slug("https://github.com/SUSTechWLA/edge-agent-ros.wiki.git"),
            "SUSTechWLA/edge-agent-ros",
        )
        self.assertEqual(
            parse_github_repo_slug("git@github.com:SUSTechWLA/edge-agent-ros.wiki.git"),
            "SUSTechWLA/edge-agent-ros",
        )
        with tempfile.TemporaryDirectory() as tmp:
            wiki_dir = Path(tmp) / "edge-agent-ros.wiki"
            wiki_dir.mkdir()
            subprocess.run(["git", "init", "-q", str(wiki_dir)], check=True)
            subprocess.run(
                ["git", "-C", str(wiki_dir), "remote", "add", "origin", "https://github.com/SUSTechWLA/edge-agent-ros.wiki.git"],
                check=True,
            )
            self.assertEqual(detect_repo_slug(wiki_dir), "SUSTechWLA/edge-agent-ros")
            written = export_wiki(wiki_dir)
            self.assertIn("Home.md", written)
            home = (wiki_dir / "Home.md").read_text(encoding="utf-8")
            self.assertIn("[[/images/core-architecture.png|alt=Edge Agent ROS 核心架构全景]]", home)
            self.assertIn(
                "| [[/images/01-map-occupancy-clearance-probe.png]] | [[/images/02-map-multiview-semantic-landmarks.png]] |",
                home,
            )
            self.assertNotIn("raw.githubusercontent.com", home)
            self.assertIn("https://github.com/SUSTechWLA/edge-agent-ros/blob/main/", home)
            arch = (wiki_dir / "Architecture-and-DSH-Harness.md").read_text(encoding="utf-8")
            self.assertIn("[[/images/wiki-l4-l0-stack.png|alt=Edge Agent ROS 五层具身导航与控制栈（L4 → L0）]]", arch)
            for page in written:
                self.assertNotIn(
                    "```mermaid",
                    (wiki_dir / page).read_text(encoding="utf-8"),
                    f"{page} must use self-contained PNG diagrams instead of viewscreen Mermaid iframes",
                )
            images = sorted((wiki_dir / "images").glob("*"))
            image_names = {img.name for img in images}
            for expected in (
                "core-architecture.png",
                "wiki-l4-l0-stack.png",
                "wiki-three-stage-loop.png",
                "wiki-ros-slam-adapter.png",
                "wiki-cloud-frontier-safety.png",
            ):
                self.assertIn(expected, image_names)
            self.assertGreaterEqual(len(images), 19)
            for img in images:
                self.assertEqual(img.suffix.lower(), ".png", img.name)
                self.assertTrue(img.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), img.name)


if __name__ == "__main__":
    unittest.main()
