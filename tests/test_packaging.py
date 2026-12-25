"""Packaging, CI, hook wrapper, RFC, and privacy checks for t3-modes."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import t3_modes  # noqa: E402

PYPROJECT = ROOT / "pyproject.toml"
PS1_HOOK = ROOT / "hooks" / "t3-modes.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "validate.yml"
ACTION = ROOT / ".github" / "actions" / "check-compatibility" / "action.yml"
RFC = ROOT / "docs" / "rfc-t3code-native-modes.md"


def workspace_files() -> list[str]:
    """Return tracked and untracked non-ignored repo files, or a filesystem walk."""
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(ROOT),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            check=True,
            timeout=30,
        )
        entries = [part.decode("utf-8") for part in proc.stdout.split(b"\0") if part]
        if entries:
            return entries
    except (OSError, subprocess.CalledProcessError):
        pass

    skip_parts = {".git", "__pycache__", ".pytest_cache", ".sessions"}
    files: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in skip_parts for part in path.parts):
            continue
        if path.suffix == ".pyc":
            continue
        files.append(str(path.relative_to(ROOT)))
    return files


class PackagingTests(unittest.TestCase):
    def test_pyproject_metadata(self):
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
        build_system = data["build-system"]
        project = data["project"]

        self.assertEqual("setuptools.build_meta", build_system["build-backend"])
        self.assertEqual(["setuptools>=61.0"], build_system["requires"])
        self.assertEqual("t3-modes", project["name"])
        self.assertEqual(t3_modes.__version__, project["version"])
        self.assertEqual(">=3.10", project["requires-python"])
        self.assertEqual([], project.get("dependencies", []))
        self.assertEqual({"text": "MIT"}, project["license"])
        self.assertNotIn("license-files", project)
        self.assertEqual("t3_modes.cli:main", project["scripts"]["t3-modes"])

        urls = project["urls"]
        self.assertIn("https://github.com/hayfever/t3-modes", urls.values())

        find_cfg = data["tool"]["setuptools"]["packages"]["find"]
        self.assertEqual(["src"], find_cfg["where"])

    def test_pyproject_data_files_cover_runtime_assets(self):
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
        data_files = data["tool"]["setuptools"]["data-files"]
        expected = {
            "share/t3-modes": ["registry-index.json"],
            "share/t3-modes/evals": ["evals/prompts.jsonl"],
            "share/t3-modes/extensions": ["extensions/t3-modes.ts"],
            "share/t3-modes/hooks": ["hooks/t3-modes.ps1"],
            "share/t3-modes/modes/first-principles": ["modes/first-principles/SKILL.md"],
            "share/t3-modes/modes/adversarial-review": ["modes/adversarial-review/SKILL.md"],
            "share/t3-modes/modes/deep-build": ["modes/deep-build/SKILL.md"],
        }
        self.assertEqual(expected, data_files)
        for entries in data_files.values():
            for rel in entries:
                self.assertTrue((ROOT / rel).is_file(), f"missing asset {rel}")

    def test_asset_root_resolves_checkout_and_installed_share(self):
        from t3_modes import catalog, evals, installer

        with mock.patch.object(installer, "repo_root", return_value=ROOT):
            self.assertEqual(ROOT, installer.asset_root())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo"
            fake_repo.mkdir()
            fake_prefix = tmp_path / "prefix"
            share = fake_prefix / "share" / "t3-modes"
            share.mkdir(parents=True)
            (share / "registry-index.json").write_text("{}", encoding="utf-8")

            with (
                mock.patch.object(installer, "repo_root", return_value=fake_repo),
                mock.patch.object(installer.sys, "prefix", str(fake_prefix)),
            ):
                self.assertEqual(share, installer.asset_root())
                self.assertEqual(share / "registry-index.json", catalog.bundled_catalog_path())
                self.assertEqual(share / "evals" / "prompts.jsonl", evals.default_prompts_path())

            with (
                mock.patch.object(installer, "repo_root", return_value=fake_repo),
                mock.patch.object(installer.sys, "prefix", str(tmp_path / "empty-prefix")),
            ):
                self.assertEqual(fake_repo, installer.asset_root())

    def test_powershell_hook_wrapper_structure(self):
        self.assertTrue(PS1_HOOK.is_file(), f"missing {PS1_HOOK}")
        text = PS1_HOOK.read_text(encoding="utf-8")
        for token in (
            "$Event",
            "t3_modes.cli",
            '"hook"',
            "PYTHONPATH",
            "Split-Path -Parent $PSScriptRoot",
            '"python"',
            '"python3"',
            '"py"',
            '"-3"',
            "agy-",
            "{}",
            "exit 0",
        ):
            self.assertIn(token, text)

    @unittest.skipUnless(os.name == "nt" or shutil.which("pwsh"), "PowerShell is not available")
    def test_powershell_hook_wrapper_roundtrip(self):
        ps = shutil.which("pwsh") or shutil.which("powershell")
        if not ps:
            self.skipTest("PowerShell binary not found")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            modes_home = tmp_path / "modes-home"
            skill_dir = tmp_path / "alpha"
            skill_dir.mkdir(parents=True)
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text(
                "---\nname: alpha\n---\nALPHA BODY MARKER\n",
                encoding="utf-8",
            )
            modes_home.mkdir(parents=True)
            registry = {
                "version": 1,
                "activeProfile": None,
                "profiles": {},
                "modes": {
                    "alpha": {
                        "name": "alpha",
                        "source": str(skill_dir),
                        "skillPath": str(skill_file),
                        "enabled": True,
                        "priority": 10,
                        "stopPhrases": ["pause alpha"],
                        "addedAt": "2026-01-01T00:00:00+00:00",
                    }
                },
            }
            (modes_home / "registry.json").write_text(
                json.dumps(registry, indent=2) + "\n",
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "T3_MODES_HOME": str(modes_home),
                "HOME": str(tmp_path / "home"),
                "USERPROFILE": str(tmp_path / "home"),
            }

            def run_hook(event: str, payload: str) -> subprocess.CompletedProcess[str]:
                args = [ps, "-NoProfile"]
                if os.name == "nt":
                    args += ["-ExecutionPolicy", "Bypass"]
                args += ["-File", str(PS1_HOOK), "-Event", event]
                return subprocess.run(
                    args,
                    input=payload,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    timeout=60,
                )

            payload = json.dumps(
                {"session_id": "s1", "prompt": "hello", "cwd": str(tmp_path)}
            )
            result = run_hook("claude-prompt", payload)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("T3 MODE ACTIVE: alpha", result.stdout)
            self.assertIn("ALPHA BODY MARKER", result.stdout)

            failed = run_hook("agy-invalid-event", payload)
            self.assertEqual(0, failed.returncode, failed.stderr)
            self.assertEqual("{}", failed.stdout.strip())

    def test_validate_workflow(self):
        self.assertTrue(WORKFLOW.is_file(), f"missing {WORKFLOW}")
        text = WORKFLOW.read_text(encoding="utf-8")
        for os_name in ("ubuntu-latest", "macos-latest", "windows-latest"):
            self.assertIn(os_name, text)
        self.assertIn("python-version", text)
        self.assertIn('"3.12"', text)
        self.assertIn("python -m unittest discover -s tests -v", text)
        self.assertIn("extension-and-package", text)
        self.assertIn("node-version", text)
        self.assertIn('"24"', text)
        self.assertIn("*.json", text)
        self.assertIn("pip install -e .", text)
        self.assertIn("t3-modes --version", text)
        self.assertIn("venv", text)
        self.assertIn("pip install .", text)
        self.assertIn("t3-modes search", text)
        self.assertIn("node --experimental-strip-types tests/test_extension.mjs", text)

    def test_check_compatibility_action(self):
        self.assertTrue(ACTION.is_file(), f"missing {ACTION}")
        text = ACTION.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("name: Check t3-modes compatibility"))
        self.assertIn("using: composite", text)
        self.assertIn("inputs:", text)
        self.assertIn("outputs:", text)
        for token in (
            "skill-path",
            "against",
            "runner",
            "min-score",
            "T3_MODES_HOME",
            "t3-modes eval",
            "score:",
            "badge-url:",
            't3-modes add "$AGAINST"',
            't3-modes add "$SKILL_PATH"',
            "registry.json",
            '--against "$BASELINE_NAME"',
            "--json",
        ):
            self.assertIn(token, text)
        self.assertNotIn("--name candidate", text)
        self.assertNotIn("--name baseline", text)
        self.assertRegex(text, r"min-score:[\s\S]{0,200}default:\s*\"?0\.8\"?")
        self.assertRegex(text, r"skill-path:[\s\S]{0,200}default:\s*SKILL\.md")
        self.assertRegex(text, r"against:[\s\S]{0,200}default:\s*hayfever/succinct")
        self.assertRegex(text, r"runner:[\s\S]{0,200}default:\s*mock")
        self.assertRegex(
            text,
            r"outputs:[\s\S]*?score:[\s\S]*?badge-url:",
        )

    def test_rfc_contains_required_sections_and_references(self):
        self.assertTrue(RFC.is_file(), f"missing {RFC}")
        text = RFC.read_text(encoding="utf-8")
        self.assertIn("# RFC", text)
        for reference in ("#31472", "#33606", "#376"):
            self.assertIn(reference, text)
        for heading in (
            "## Context",
            "## Proposal",
            "## Registry schema",
            "## Precedence rules",
            "## Provider bridge contract",
            "## Minimal implementation footprint",
        ):
            self.assertIn(heading, text)
        self.assertIn("~/.t3/modes/registry.json", text)
        self.assertIn(".t3-modes.json", text)
        self.assertIn("session > project > global", text)
        self.assertIn("plugin SDK", text)
        for field in (
            '"version"',
            '"activeProfile"',
            '"profiles"',
            '"modes"',
            '"skillPath"',
            '"enabled"',
            '"priority"',
            '"stopPhrases"',
        ):
            self.assertIn(field, text)
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)
        self.assertNotIn(" -- ", text)
        self.assertNotIn(" - ", text)

    def test_no_personal_home_paths_in_repo_files(self):
        files = workspace_files()
        self.assertTrue(files, "expected repo files to scan")
        self.assertIn("README.md", files)
        self.assertTrue((ROOT / "README.md").is_file(), "missing README.md")
        forbidden = "/" + "home" + "/" + "hayden"
        needle = forbidden.lower().encode("utf-8")
        leaks: list[str] = []
        for rel in files:
            path = ROOT / rel
            if not path.is_file():
                continue
            if needle in path.read_bytes().lower():
                leaks.append(rel)
        self.assertEqual([], leaks, "personal path leaked into: " + ", ".join(leaks))


if __name__ == "__main__":
    unittest.main()
