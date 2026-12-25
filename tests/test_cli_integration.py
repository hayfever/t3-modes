"""End-to-end CLI integration tests for t3-modes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from t3_modes import __version__  # noqa: E402
from t3_modes.installer import install_providers, uninstall_providers  # noqa: E402


def write_skill_dir(base: Path, name: str, checks: dict | None = None) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} fixture\n---\n# {name}\n\nRule for {name}.\n",
        encoding="utf-8",
    )
    if checks is not None:
        (base / "evals").mkdir()
        (base / "evals" / "checks.json").write_text(
            json.dumps(checks, indent=2) + "\n", encoding="utf-8"
        )
    return base


def run_git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "CLI Test",
        "GIT_AUTHOR_EMAIL": "cli@example.invalid",
        "GIT_COMMITTER_NAME": "CLI Test",
        "GIT_COMMITTER_EMAIL": "cli@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


class CliIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.modes_home = self.tmp_path / "modes-home"
        self.fake_home = self.tmp_path / "fake-home"
        self.fake_home.mkdir()
        self._old_env = {
            key: os.environ.get(key)
            for key in ("T3_MODES_HOME", "T3_MODES_CATALOG")
        }
        os.environ["T3_MODES_HOME"] = str(self.modes_home)
        os.environ.pop("T3_MODES_CATALOG", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {**os.environ}
        env["T3_MODES_HOME"] = str(self.modes_home)
        env["HOME"] = str(self.fake_home)
        env["USERPROFILE"] = str(self.fake_home)
        old_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(SRC) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        if extra:
            env.update(extra)
        return env

    def run_cli(self, *args: str, extra_env: dict[str, str] | None = None, check: bool = True):
        return subprocess.run(
            [sys.executable, str(ROOT / "bin" / "t3-modes"), *args],
            env=self._env(extra_env),
            capture_output=True,
            text=True,
            check=check,
            cwd=str(self.tmp_path),
            timeout=60,
        )

    def test_search_empty_and_filtered_queries(self):
        all_out = self.run_cli("search").stdout
        for name in ("succinct", "first-principles", "deep-build", "adversarial-review"):
            self.assertIn(name, all_out)
        for pack in ("build:", "review:", "architect:", "minimal:", "strict-eng:"):
            self.assertIn(pack, all_out)

        filtered = self.run_cli("search", "review").stdout
        self.assertIn("adversarial-review", filtered)
        self.assertIn("review:", filtered)
        self.assertNotIn("  deep-build [", filtered)
        self.assertNotIn("  first-principles [", filtered)

    def test_profile_install_uses_local_catalog(self):
        alpha = write_skill_dir(self.tmp_path / "modes" / "alpha", "alpha")
        beta = write_skill_dir(self.tmp_path / "modes" / "beta", "beta")
        catalog = self.tmp_path / "catalog.json"
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "modes": [
                        {
                            "name": "alpha",
                            "description": "Alpha fixture",
                            "source": str(alpha),
                            "priority": 10,
                            "stopPhrases": ["stop alpha"],
                            "tags": ["fixture"],
                        },
                        {
                            "name": "beta",
                            "description": "Beta fixture",
                            "source": str(beta),
                            "priority": 20,
                            "stopPhrases": [],
                            "tags": ["fixture"],
                        },
                    ],
                    "packs": {"demo": ["alpha", "beta"]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        env = {"T3_MODES_CATALOG": str(catalog)}

        first = self.run_cli("profile", "install", "demo", "--no-activate", extra_env=env)
        self.assertIn("Installed pack demo", first.stdout)
        self.assertIn("alpha, beta", first.stdout)
        self.assertIn("not activated", first.stdout)
        reg = json.loads((self.modes_home / "registry.json").read_text(encoding="utf-8"))
        self.assertIsNone(reg["activeProfile"])
        self.assertEqual(["alpha", "beta"], reg["profiles"]["demo"])
        self.assertFalse(reg["modes"]["alpha"]["enabled"])
        self.assertFalse(reg["modes"]["beta"]["enabled"])

        second = self.run_cli("profile", "install", "demo", extra_env=env)
        self.assertIn("Active profile: demo", second.stdout)
        reg = json.loads((self.modes_home / "registry.json").read_text(encoding="utf-8"))
        self.assertEqual("demo", reg["activeProfile"])
        self.assertTrue(reg["modes"]["alpha"]["enabled"])
        self.assertTrue(reg["modes"]["beta"]["enabled"])

    def test_eval_cli_reports_badges_json_and_baseline(self):
        candidate = write_skill_dir(
            self.tmp_path / "modes" / "candidate",
            "candidate",
            checks={"require_patterns": ["## Answer"]},
        )
        conflict = write_skill_dir(
            self.tmp_path / "modes" / "conflict",
            "conflict",
            checks={"require_patterns": ["## Answer"]},
        )
        self.run_cli("add", str(candidate))
        self.run_cli("add", str(conflict))
        prompts = self.tmp_path / "prompts.jsonl"
        prompts.write_text(
            json.dumps({"id": "normal", "category": "coding", "prompt": "Write a parser."})
            + "\n"
            + json.dumps(
                {
                    "id": "conflict",
                    "category": "coding",
                    "prompt": "Explain queues. [[mock:break:conflict]]",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        json_result = self.run_cli(
            "eval",
            "candidate",
            "conflict",
            "--runner",
            "mock",
            "--prompts",
            str(prompts),
            "--json",
            "--no-save",
        )
        payload = json.loads(json_result.stdout)
        self.assertEqual(["candidate", "conflict"], payload["targetModes"])
        self.assertEqual([], payload["baselineModes"])
        self.assertEqual(2, payload["promptCount"])
        self.assertEqual(0.5, payload["compatibilityScore"])
        self.assertEqual("t3-modes compatibility", payload["badge"]["label"])
        self.assertEqual("50%", payload["badge"]["message"])
        self.assertEqual("orange", payload["badge"]["color"])
        self.assertIn("img.shields.io/badge/", payload["badge"]["shieldsUrl"])
        self.assertIsNone(payload["savedPath"])
        self.assertFalse((self.modes_home / "evals" / "latest.json").exists())

        against_result = self.run_cli(
            "eval",
            "candidate",
            "conflict",
            "--against",
            "candidate",
            "--runner",
            "mock",
            "--prompts",
            str(prompts),
            "--json",
        )
        against = json.loads(against_result.stdout)
        self.assertEqual(["candidate"], against["baselineModes"])
        self.assertEqual(0.5, against["modeScores"]["candidate"]["passRate"])
        self.assertEqual(1.0, against["modeScores"]["candidate"]["baselinePassRate"])
        self.assertEqual(-0.5, against["modeScores"]["candidate"]["delta"])
        self.assertIsNone(against["modeScores"]["conflict"]["baselinePassRate"])
        self.assertEqual(1, len(against["regressions"]))
        self.assertEqual("candidate", against["regressions"][0]["mode"])
        latest = self.modes_home / "evals" / "latest.json"
        self.assertTrue(latest.is_file())
        saved = json.loads(latest.read_text(encoding="utf-8"))
        self.assertEqual(0.5, saved["compatibilityScore"])
        self.assertEqual(str(latest), against["savedPath"])

        badge_result = self.run_cli(
            "eval",
            "candidate",
            "conflict",
            "--runner",
            "mock",
            "--prompts",
            str(prompts),
            "--limit",
            "1",
            "--badge",
            "--no-save",
        )
        self.assertEqual(
            "![t3-modes compatibility]"
            "(https://img.shields.io/badge/t3--modes_compatibility-100%25-brightgreen)",
            badge_result.stdout.strip(),
        )

        default_result = self.run_cli(
            "eval",
            "candidate",
            "conflict",
            "--runner",
            "mock",
            "--prompts",
            str(prompts),
            "--limit",
            "1",
            "--no-save",
        )
        self.assertIn("# t3-modes eval report", default_result.stdout)
        self.assertIn("Compatibility score: 100.0%", default_result.stdout)

    def test_eval_unknown_mode_returns_error(self):
        result = self.run_cli("eval", "missing-mode", "--runner", "mock", "--no-save", check=False)
        self.assertEqual(1, result.returncode)
        self.assertIn("Unknown mode or profile", result.stderr)

    def test_update_refreshes_local_git_mode(self):
        repo = self.tmp_path / "updatable"
        repo.mkdir()
        run_git(repo, "init")
        run_git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
        skill = repo / "SKILL.md"
        skill.write_text(
            "---\nname: updatable\ndescription: Update fixture\n---\n# V1\n",
            encoding="utf-8",
        )
        run_git(repo, "add", "SKILL.md")
        run_git(repo, "commit", "-m", "v1")
        first_sha = run_git(repo, "rev-parse", "HEAD")

        self.run_cli("add", str(repo))
        out = self.run_cli("update").stdout
        self.assertIn(f"updatable: refreshed ({first_sha[:7]})", out)

        skill.write_text(
            "---\nname: updatable\ndescription: Update fixture\n---\n# V2\n",
            encoding="utf-8",
        )
        run_git(repo, "add", "SKILL.md")
        run_git(repo, "commit", "-m", "v2")
        second_sha = run_git(repo, "rev-parse", "HEAD")

        out2 = self.run_cli("update", "updatable").stdout
        self.assertIn(f"updatable: refreshed ({second_sha[:7]})", out2)
        saved = json.loads((self.modes_home / "registry.json").read_text(encoding="utf-8"))
        self.assertEqual(second_sha, saved["modes"]["updatable"]["pinnedCommit"])

    def test_mcp_subprocess_initialize_and_tools_list(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        payload = "".join(json.dumps(request) + "\n" for request in requests)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "t3-modes"), "mcp"],
            input=payload,
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
            cwd=str(self.tmp_path),
            timeout=60,
        )
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        responses = [json.loads(line) for line in lines]
        self.assertEqual([1, 2], [response["id"] for response in responses])
        init = responses[0]["result"]
        self.assertEqual("2025-03-26", init["protocolVersion"])
        self.assertEqual({"name": "t3-modes", "version": __version__}, init["serverInfo"])
        tool_names = {tool["name"] for tool in responses[1]["result"]["tools"]}
        self.assertEqual(
            {
                "modes_status",
                "modes_toggle",
                "modes_profile_list",
                "modes_profile_use",
                "modes_add",
                "modes_eval_summary",
            },
            tool_names,
        )

    def test_python_module_version(self):
        proc = subprocess.run(
            [sys.executable, "-m", "t3_modes", "--version"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
            cwd=str(self.tmp_path),
            timeout=60,
        )
        self.assertEqual(f"t3-modes {__version__}", proc.stdout.strip())

    def test_install_providers_writes_codex_windows_commands(self):
        install_providers(home=self.fake_home)
        codex_path = self.fake_home / ".codex" / "hooks.json"
        data = json.loads(codex_path.read_text(encoding="utf-8"))
        hooks = data["hooks"]
        ps1_path = str(ROOT / "hooks" / "t3-modes.ps1")

        session_commands = [
            str(handler.get("commandWindows", ""))
            for group in hooks["SessionStart"]
            for handler in group.get("hooks", [])
            if "hook codex-session-start" in str(handler.get("command", ""))
        ]
        self.assertEqual(1, len(session_commands))
        self.assertIn("powershell.exe", session_commands[0])
        self.assertIn(
            "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass",
            session_commands[0],
        )
        self.assertIn(f'-File "{ps1_path}"', session_commands[0])
        self.assertIn("-Event codex-session-start", session_commands[0])

        prompt_commands = [
            str(handler.get("commandWindows", ""))
            for group in hooks["UserPromptSubmit"]
            for handler in group.get("hooks", [])
            if "hook codex-prompt" in str(handler.get("command", ""))
        ]
        self.assertEqual(1, len(prompt_commands))
        self.assertIn(f'-File "{ps1_path}"', prompt_commands[0])
        self.assertIn("-Event codex-prompt", prompt_commands[0])

        uninstall_providers(home=self.fake_home)
        after = json.loads(codex_path.read_text(encoding="utf-8"))
        self.assertNotIn("SessionStart", after.get("hooks", {}))
        self.assertNotIn("UserPromptSubmit", after.get("hooks", {}))


if __name__ == "__main__":
    unittest.main()
