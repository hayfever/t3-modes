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

from t3_modes.installer import install_providers, run_doctor, uninstall_providers  # noqa: E402
from t3_modes.registry import add_mode, load_registry, remove_mode, set_mode_enabled  # noqa: E402


class T3ModesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.modes_home = self.tmp_path / "modes-home"
        self.fake_home = self.tmp_path / "fake-home"
        self.fake_home.mkdir()
        self._old_env = os.environ.get("T3_MODES_HOME")
        os.environ["T3_MODES_HOME"] = str(self.modes_home)
        self.addCleanup(self._restore_env)

        # Create two fixture SKILL.md repos
        self.skill_a_dir = self.tmp_path / "mode-a"
        (self.skill_a_dir / "skills" / "alpha").mkdir(parents=True)
        (self.skill_a_dir / "skills" / "alpha" / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: Alpha rules\n---\n# Alpha\nRule A.\n",
            encoding="utf-8",
        )
        self.skill_b_dir = self.tmp_path / "mode-b"
        self.skill_b_dir.mkdir()
        (self.skill_b_dir / "SKILL.md").write_text(
            "---\nname: beta\ndescription: Beta rules\n---\n# Beta\nRule B.\n",
            encoding="utf-8",
        )

    def _restore_env(self):
        if self._old_env is None:
            os.environ.pop("T3_MODES_HOME", None)
        else:
            os.environ["T3_MODES_HOME"] = self._old_env

    def run_cli(self, *args, stdin_payload=None):
        env = {**os.environ, "T3_MODES_HOME": str(self.modes_home)}
        return subprocess.run(
            [sys.executable, str(ROOT / "bin" / "t3-modes"), *args],
            input=None if stdin_payload is None else json.dumps(stdin_payload),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_registry_lifecycle(self):
        a = add_mode(str(self.skill_a_dir), enabled=True, priority=10)
        b = add_mode(str(self.skill_b_dir), enabled=False, priority=20, stop_phrases=["halt beta"])
        self.assertEqual("alpha", a["name"])
        self.assertEqual("beta", b["name"])
        self.assertEqual(["halt beta"], b["stopPhrases"])

        set_mode_enabled("all", True)
        reg = load_registry()
        self.assertTrue(reg["modes"]["alpha"]["enabled"])
        self.assertTrue(reg["modes"]["beta"]["enabled"])

        self.assertTrue(remove_mode("beta"))
        self.assertNotIn("beta", load_registry()["modes"])

    def test_multi_mode_hook_priority_and_delta_sync(self):
        add_mode(str(self.skill_b_dir), enabled=True, priority=20)
        add_mode(str(self.skill_a_dir), enabled=True, priority=10, stop_phrases=["stop alpha"])

        # SessionStart loads alpha before beta (priority 10 < 20)
        out = self.run_cli("hook", "claude-session-start", stdin_payload={"session_id": "s1"})
        self.assertIn("T3 MODE ACTIVE: alpha", out)
        self.assertIn("T3 MODE ACTIVE: beta", out)
        self.assertLess(out.index("T3 MODE ACTIVE: alpha"), out.index("T3 MODE ACTIVE: beta"))

        # Normal prompt emits nothing (zero duplicate injection)
        self.assertEqual(
            "",
            self.run_cli(
                "hook",
                "claude-prompt",
                stdin_payload={"session_id": "s1", "prompt": "Write a parser"},
            ),
        )

        # Turn off beta externally -> next turn injects ONLY beta OFF notice
        self.run_cli("off", "beta")
        delta = self.run_cli(
            "hook",
            "claude-prompt",
            stdin_payload={"session_id": "s1", "prompt": "Continue"},
        )
        self.assertIn("T3 MODE OFF: beta", delta)
        self.assertNotIn("alpha", delta)

        # Stop phrase pauses alpha for this session without changing global state
        pause = self.run_cli(
            "hook",
            "claude-prompt",
            stdin_payload={"session_id": "s1", "prompt": "stop alpha"},
        )
        self.assertIn("T3 MODE OFF: alpha", pause)
        self.assertTrue(load_registry()["modes"]["alpha"]["enabled"])

    def test_t3_wrapped_commands_and_antigravity_contract(self):
        add_mode(str(self.skill_a_dir), enabled=False, priority=10)
        add_mode(str(self.skill_b_dir), enabled=False, priority=20)

        # T3-wrapped `/modes on all`
        wrapped_all_on = (
            "<t3_code_instructions>meta</t3_code_instructions>\n\n"
            "<user_request>\n/modes on all\n</user_request>"
        )
        res = json.loads(
            self.run_cli(
                "hook",
                "agy-pre-invocation",
                stdin_payload={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "initialNumSteps": 4,
                    "lastUserInput": wrapped_all_on,
                },
            )
        )
        msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("T3 MODE ACTIVE: alpha", msg)
        self.assertIn("T3 MODE ACTIVE: beta", msg)
        self.assertTrue(load_registry()["modes"]["alpha"]["enabled"])
        self.assertTrue(load_registry()["modes"]["beta"]["enabled"])

        # Follow-up invocation (invocationNum > 0) returns {}
        self.assertEqual(
            {},
            json.loads(
                self.run_cli(
                    "hook",
                    "agy-pre-invocation",
                    stdin_payload={
                        "conversationId": "c1",
                        "invocationNum": 1,
                        "initialNumSteps": 5,
                        "lastUserInput": "/alpha off",
                    },
                )
            ),
        )
        self.assertTrue(load_registry()["modes"]["alpha"]["enabled"])

        # Compaction (initialNumSteps drops) re-injects both active modes
        compacted = json.loads(
            self.run_cli(
                "hook",
                "agy-pre-invocation",
                stdin_payload={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "initialNumSteps": 1,
                    "lastUserInput": "Keep working",
                },
            )
        )
        cmsg = compacted["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("T3 MODE ACTIVE: alpha", cmsg)
        self.assertIn("T3 MODE ACTIVE: beta", cmsg)

        # Direct per-mode toggle `/alpha off`
        wrapped_alpha_off = (
            "<t3_code_instructions>meta</t3_code_instructions>\n"
            "<user_request>\n/alpha off\n</user_request>"
        )
        off_res = json.loads(
            self.run_cli(
                "hook",
                "agy-pre-invocation",
                stdin_payload={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "initialNumSteps": 3,
                    "lastUserInput": wrapped_alpha_off,
                },
            )
        )
        omsg = off_res["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("T3 MODE OFF: alpha", omsg)
        self.assertFalse(load_registry()["modes"]["alpha"]["enabled"])
        self.assertTrue(load_registry()["modes"]["beta"]["enabled"])

    def test_installer_legacy_migration_doctor_and_uninstall(self):
        # Seed pre-existing hooks including impeccable and legacy think-big
        claude_cfg = self.fake_home / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {"hooks": [{"type": "command", "command": "impeccable hook"}]},
                            {"hooks": [{"type": "command", "command": "python3 ~/.t3/hooks/think-big/hooks/hook.py claude-session-start"}]},
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        t3_agy_cfg = (
            self.fake_home / ".t3" / "userdata" / "providers" / "antigravity" / "inst1" / "config" / "hooks.json"
        )
        t3_agy_cfg.parent.mkdir(parents=True)
        t3_agy_cfg.write_text(json.dumps({"think-big": {}, "other": {}}), encoding="utf-8")

        add_mode(str(self.skill_a_dir), enabled=True, priority=10)
        install_providers(home=self.fake_home, replace_legacy=True)

        # Impeccable and other hooks preserved; legacy think-big replaced by t3-modes
        claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
        cmds = [h["command"] for g in claude_data["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertTrue(any("impeccable hook" in c for c in cmds))
        self.assertTrue(any("t3-modes" in c and "hook claude-session-start" in c for c in cmds))
        self.assertFalse(any("think-big/hooks/hook.py" in c for c in cmds))

        agy_data = json.loads(t3_agy_cfg.read_text(encoding="utf-8"))
        self.assertIn("t3-modes", agy_data)
        self.assertIn("other", agy_data)
        self.assertNotIn("think-big", agy_data)

        ok, lines = run_doctor(home=self.fake_home)
        self.assertTrue(ok, "\n".join(lines))

        uninstall_providers(home=self.fake_home)
        claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
        cmds_after = [h["command"] for g in claude_after["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertEqual(["impeccable hook"], cmds_after)

    def test_profiles_and_chat_switching(self):
        add_mode(str(self.skill_a_dir), enabled=True, priority=10)
        add_mode(str(self.skill_b_dir), enabled=True, priority=20)

        self.run_cli("profile", "save", "strategy", "alpha", "beta")
        self.run_cli("profile", "save", "build", "alpha")
        self.run_cli("profile", "save", "clean", "--empty")

        # Activate build profile via CLI
        out = self.run_cli("profile", "use", "build")
        self.assertIn("build", out)
        reg = load_registry()
        self.assertEqual("build", reg["activeProfile"])
        self.assertTrue(reg["modes"]["alpha"]["enabled"])
        self.assertFalse(reg["modes"]["beta"]["enabled"])

        # Start session in build profile (only alpha injected)
        start = self.run_cli("hook", "claude-session-start", stdin_payload={"session_id": "p1"})
        self.assertIn("T3 MODE ACTIVE: alpha", start)
        self.assertNotIn("T3 MODE ACTIVE: beta", start)

        # Switch to strategy profile via T3-wrapped `/profile strategy` -> delta injects only beta
        wrapped = (
            "<t3_code_instructions>meta</t3_code_instructions>\n"
            "<user_request>\n/profile strategy\n</user_request>"
        )
        switched = self.run_cli(
            "hook",
            "claude-prompt",
            stdin_payload={"session_id": "p1", "prompt": wrapped},
        )
        self.assertIn("T3 MODE ACTIVE: beta", switched)
        self.assertNotIn("T3 MODE ACTIVE: alpha", switched)
        self.assertEqual("strategy", load_registry()["activeProfile"])

        # Switch to clean profile via `/modes use clean` -> turns off both alpha and beta
        clean_res = self.run_cli(
            "hook",
            "claude-prompt",
            stdin_payload={"session_id": "p1", "prompt": "/modes use clean"},
        )
        self.assertIn("T3 MODE OFF: alpha", clean_res)
        self.assertIn("T3 MODE OFF: beta", clean_res)

    def test_project_t3_modes_json_override(self):
        add_mode(str(self.skill_a_dir), enabled=True, priority=10)
        add_mode(str(self.skill_b_dir), enabled=True, priority=20)
        self.run_cli("profile", "save", "build", "alpha")

        repo = self.tmp_path / "sample-repo"
        sub = repo / "src" / "nested"
        sub.mkdir(parents=True)
        (repo / ".git").mkdir()

        # Write project override pinning profile=build (alpha ON, beta OFF)
        self.run_cli("init", "--dir", str(repo), "--profile", "build")
        self.assertTrue((repo / ".t3-modes.json").is_file())

        # Hook running from nested subdir sees project override: alpha ON, beta OFF
        out = self.run_cli(
            "hook",
            "agy-session-start",
            stdin_payload={"conversationId": "proj1", "cwd": str(sub)},
        )
        msg = json.loads(out)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("T3 MODE ACTIVE: alpha", msg)
        self.assertNotIn("T3 MODE ACTIVE: beta", msg)

        # Global registry remained untouched (both still globally ON)
        reg = load_registry()
        self.assertTrue(reg["modes"]["alpha"]["enabled"])
        self.assertTrue(reg["modes"]["beta"]["enabled"])


if __name__ == "__main__":
    unittest.main()
