"""Windows launcher smoke tests. Never install into the user's actual skill directory."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / ".agents/skills/cull-bursts/scripts/cull.ps1"
INSTALLER = REPO / "tools/install_cull_bursts.ps1"
PWSH = shutil.which("pwsh")


@unittest.skipUnless(os.name == "nt" and PWSH and (REPO / ".venv/Scripts/python.exe").is_file(),
                     "requires local Windows project environment and PowerShell 7")
class GlobalSkillTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="外部 项目 ")
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)

    def invoke(self, script, *args):
        return subprocess.run(
            [PWSH, "-NoProfile", "-NonInteractive", "-File", script, *args],
            cwd=self.cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=30,
        )

    def test_external_working_directory_does_not_shadow_project(self):
        (self.cwd / "tools.py").write_text("raise RuntimeError('wrong tools')", encoding="utf-8")
        result = self.invoke(RUNNER, "workflow", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("finalize", result.stdout)
        # The tool must read caller-relative paths without entering the repository.
        (self.cwd / "photos").mkdir()
        (self.cwd / "photos/test.JPG").touch()
        (self.cwd / "list.txt").write_text("test.JPG\n", encoding="utf-8")
        result = self.invoke(RUNNER, "burst_list", "check", "photos", "--list", "list.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("test.JPG", result.stdout)
        self.assertEqual({p.name for p in self.cwd.iterdir()}, {"tools.py", "photos", "list.txt"})

    def test_installer_refuses_same_name_and_existing_directory(self):
        skills = self.cwd / ".agents/skills"
        other = skills / "another"
        other.mkdir(parents=True)
        md = other / "SKILL.md"
        md.write_text("---\nname: cull-bursts\ndescription: conflict\n---\n", encoding="utf-8")
        link = skills / "cull-bursts"
        result = self.invoke(INSTALLER, "-SkillsDirectory", skills)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another skill", result.stderr)
        self.assertFalse(link.exists())
        md.unlink()
        link.mkdir()
        sentinel = link / "user.txt"
        sentinel.write_text("keep", encoding="utf-8")
        result = self.invoke(INSTALLER, "-SkillsDirectory", skills)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to replace", result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
