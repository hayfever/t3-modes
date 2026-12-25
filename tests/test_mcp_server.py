import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from t3_modes import __version__  # noqa: E402
from t3_modes.mcp_server import run_mcp_server  # noqa: E402
from t3_modes.registry import load_registry, save_profile  # noqa: E402

EXPECTED_TOOLS = {
    "modes_status",
    "modes_toggle",
    "modes_profile_list",
    "modes_profile_use",
    "modes_add",
    "modes_eval_summary",
}


def rpc_message(req_id, method, params=None):
    message = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def rpc_line(req_id, method, params=None):
    return json.dumps(rpc_message(req_id, method, params)).encode("utf-8") + b"\n"


def rpc_frame(req_id, method, params=None):
    body = json.dumps(rpc_message(req_id, method, params)).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def parse_newline_output(raw):
    return [
        json.loads(line)
        for line in raw.decode("utf-8").splitlines()
        if line.strip()
    ]


def parse_framed_output(raw):
    """Parse a stream of mixed newline and Content-Length responses."""
    results = []
    pos = 0
    while pos < len(raw):
        if raw[pos : pos + 1] == b"\n":
            pos += 1
            continue
        if raw[pos:].lower().startswith(b"content-length:"):
            header_end = raw.index(b"\r\n\r\n", pos)
            header = raw[pos:header_end].decode("ascii")
            length = int(header.split(":", 1)[1].strip())
            body_start = header_end + 4
            body = raw[body_start : body_start + length]
            results.append(("content-length", json.loads(body.decode("utf-8"))))
            pos = body_start + length
        else:
            line_end = raw.index(b"\n", pos)
            line = raw[pos:line_end]
            if line.strip():
                results.append(("newline", json.loads(line.decode("utf-8"))))
            pos = line_end + 1
    return results


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.modes_home = self.tmp_path / "modes-home"
        self.fake_home = self.tmp_path / "fake-home"
        self.fake_home.mkdir()

        self._old_env = {
            key: os.environ.get(key)
            for key in (
                "T3_MODES_HOME",
                "HOME",
                "USERPROFILE",
                "HOMEDRIVE",
                "HOMEPATH",
            )
        }
        os.environ["T3_MODES_HOME"] = str(self.modes_home)
        os.environ["HOME"] = str(self.fake_home)
        os.environ["USERPROFILE"] = str(self.fake_home)
        os.environ.pop("HOMEDRIVE", None)
        os.environ.pop("HOMEPATH", None)
        self.addCleanup(self._restore_env)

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
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def run_bytes(self, raw):
        out = io.BytesIO()
        rc = run_mcp_server(stdin=io.BytesIO(raw), stdout=out)
        self.assertEqual(0, rc)
        return out.getvalue()

    def call_tool(self, tool_name, arguments=None, req_id=1):
        raw = rpc_line(
            req_id,
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
        )
        responses = parse_newline_output(self.run_bytes(raw))
        self.assertEqual(1, len(responses))
        response = responses[0]
        self.assertNotIn("error", response)
        return response["result"]

    def tool_payload(self, tool_name, arguments=None, req_id=1):
        result = self.call_tool(tool_name, arguments, req_id=req_id)
        self.assertFalse(result.get("isError", False), result)
        return json.loads(result["content"][0]["text"])

    def assert_tool_error(self, result, fragment=None):
        self.assertTrue(result.get("isError"), result)
        payload = json.loads(result["content"][0]["text"])
        self.assertIn("error", payload)
        if fragment is not None:
            self.assertIn(fragment, payload["error"])

    def test_initialize_notification_ping_and_tools_list(self):
        raw = (
            rpc_line(1, "initialize", {"protocolVersion": "2025-03-26"})
            + json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            ).encode("utf-8")
            + b"\n"
            + rpc_line(2, "ping")
            + rpc_line(3, "initialize", {"protocolVersion": "1999-01-01"})
            + rpc_line(4, "tools/list")
        )
        responses = parse_newline_output(self.run_bytes(raw))
        self.assertEqual([1, 2, 3, 4], [r["id"] for r in responses])

        init = responses[0]["result"]
        self.assertEqual("2025-03-26", init["protocolVersion"])
        self.assertEqual({"tools": {}}, init["capabilities"])
        self.assertEqual(
            {"name": "t3-modes", "version": __version__},
            init["serverInfo"],
        )

        self.assertEqual({}, responses[1]["result"])

        fallback = responses[2]["result"]
        self.assertEqual("2024-11-05", fallback["protocolVersion"])

        tools = responses[3]["result"]["tools"]
        self.assertEqual(EXPECTED_TOOLS, {tool["name"] for tool in tools})
        for tool in tools:
            self.assertEqual("object", tool["inputSchema"]["type"])
            self.assertTrue(tool["description"])

    def test_parse_error_does_not_stop_server_loop(self):
        raw = b"{not valid json}\n" + rpc_line(2, "ping")
        responses = parse_newline_output(self.run_bytes(raw))
        self.assertEqual(2, len(responses))
        self.assertEqual(-32700, responses[0]["error"]["code"])
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(2, responses[1]["id"])
        self.assertEqual({}, responses[1]["result"])

    def test_content_length_framing_roundtrip(self):
        raw = rpc_frame(1, "initialize", {"protocolVersion": "2024-11-05"}) + rpc_frame(
            2, "ping"
        )
        output = self.run_bytes(raw)
        parsed = parse_framed_output(output)
        self.assertEqual(2, len(parsed))
        self.assertEqual(["content-length", "content-length"], [p[0] for p in parsed])
        self.assertEqual(1, parsed[0][1]["id"])
        self.assertEqual("2024-11-05", parsed[0][1]["result"]["protocolVersion"])
        self.assertEqual(2, parsed[1][1]["id"])
        self.assertEqual({}, parsed[1][1]["result"])

        bad_body = b"{broken"
        bad = f"Content-Length: {len(bad_body)}\r\n\r\n".encode() + bad_body
        responses = parse_framed_output(self.run_bytes(bad + rpc_frame(3, "ping")))
        self.assertEqual(2, len(responses))
        self.assertEqual(-32700, responses[0][1]["error"]["code"])
        self.assertEqual(3, responses[1][1]["id"])

    def test_mixed_framing_matches_incoming_framing(self):
        raw = rpc_line(1, "ping") + rpc_frame(2, "ping") + rpc_line(3, "ping")
        parsed = parse_framed_output(self.run_bytes(raw))
        self.assertEqual(
            ["newline", "content-length", "newline"], [p[0] for p in parsed]
        )
        self.assertEqual([1, 2, 3], [p[1]["id"] for p in parsed])

    def test_unknown_method_returns_method_not_found(self):
        raw = rpc_line(7, "resources/list") + rpc_line(8, "ping")
        responses = parse_newline_output(self.run_bytes(raw))
        self.assertEqual(-32601, responses[0]["error"]["code"])
        self.assertEqual(7, responses[0]["id"])
        self.assertEqual({}, responses[1]["result"])

    def test_text_stream_roundtrip(self):
        out = io.StringIO()
        rc = run_mcp_server(
            stdin=io.StringIO(json.dumps(rpc_message(5, "ping")) + "\n"),
            stdout=out,
        )
        self.assertEqual(0, rc)
        responses = parse_newline_output(out.getvalue().encode("utf-8"))
        self.assertEqual(1, len(responses))
        self.assertEqual(5, responses[0]["id"])
        self.assertEqual({}, responses[0]["result"])

    def test_modes_add_and_status_with_project_override(self):
        added = self.tool_payload(
            "modes_add",
            {
                "source": str(self.skill_a_dir),
                "priority": 10,
                "stopPhrases": ["halt alpha"],
            },
        )
        self.assertTrue(added["symlinksSynced"])
        mode = added["mode"]
        self.assertEqual("alpha", mode["name"])
        self.assertTrue(mode["enabled"])
        self.assertEqual(10, mode["priority"])
        self.assertEqual(["halt alpha"], mode["stopPhrases"])
        self.assertTrue((self.modes_home / "registry.json").is_file())

        link = self.fake_home / ".claude" / "skills" / "alpha"
        self.assertTrue(link.is_symlink())
        self.assertEqual(
            (self.skill_a_dir / "skills" / "alpha").resolve(),
            link.resolve(),
        )

        beta = self.tool_payload(
            "modes_add", {"source": str(self.skill_b_dir), "enabled": False}
        )
        self.assertEqual("beta", beta["mode"]["name"])
        self.assertFalse(beta["mode"]["enabled"])

        status = self.tool_payload("modes_status")
        self.assertIsNone(status["activeProfile"])
        self.assertIsNone(status["projectOverride"])
        by_name = {entry["name"]: entry for entry in status["modes"]}
        self.assertTrue(by_name["alpha"]["enabled"])
        self.assertFalse(by_name["alpha"]["overridden"])
        self.assertFalse(by_name["beta"]["enabled"])
        self.assertFalse(by_name["beta"]["overridden"])

        project_dir = self.tmp_path / "project"
        nested_dir = project_dir / "nested"
        nested_dir.mkdir(parents=True)
        config_path = project_dir / ".t3-modes.json"
        config_path.write_text(
            json.dumps({"disable": ["alpha"], "enable": ["beta"]}),
            encoding="utf-8",
        )
        overridden = self.tool_payload(
            "modes_status", {"cwd": str(nested_dir)}
        )
        self.assertEqual(str(config_path.resolve()), overridden["projectOverride"])
        by_name = {entry["name"]: entry for entry in overridden["modes"]}
        self.assertFalse(by_name["alpha"]["enabled"])
        self.assertTrue(by_name["alpha"]["globalEnabled"])
        self.assertTrue(by_name["alpha"]["overridden"])
        self.assertTrue(by_name["beta"]["enabled"])
        self.assertFalse(by_name["beta"]["globalEnabled"])
        self.assertTrue(by_name["beta"]["overridden"])

    def test_modes_add_pins_git_commit(self):
        if shutil.which("git") is None:
            self.skipTest("git binary not found")

        repo_dir = self.tmp_path / "pinned-mode"
        repo_dir.mkdir()
        (repo_dir / "SKILL.md").write_text(
            "---\nname: pinned\ndescription: Pinned rules\n---\n# Pinned\nRule P.\n",
            encoding="utf-8",
        )
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(
            ["git", "-C", str(repo_dir), "init", "-q"],
            check=True,
            capture_output=True,
            env=env,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "add", "SKILL.md"],
            check=True,
            capture_output=True,
            env=env,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-q", "-m", "init"],
            check=True,
            capture_output=True,
            env=env,
        )
        head = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        added = self.tool_payload("modes_add", {"source": str(repo_dir)})
        self.assertEqual("pinned", added["mode"]["name"])
        self.assertEqual(head, added["mode"].get("pinnedCommit"))
        stored = load_registry()["modes"]["pinned"]
        self.assertEqual(head, stored.get("pinnedCommit"))

    def test_modes_toggle_and_validation_errors(self):
        self.tool_payload("modes_add", {"source": str(self.skill_a_dir)})
        self.tool_payload("modes_add", {"source": str(self.skill_b_dir), "enabled": False})

        toggled = self.tool_payload("modes_toggle", {"name": "alpha"})
        self.assertEqual({"name": "alpha", "enabled": False}, toggled)
        self.assertFalse(load_registry()["modes"]["alpha"]["enabled"])

        explicit = self.tool_payload(
            "modes_toggle", {"name": "alpha", "enabled": True}
        )
        self.assertEqual("alpha", explicit["name"])
        self.assertTrue(explicit["enabled"])
        self.assertEqual(["alpha"], explicit["changed"])

        all_off = self.tool_payload(
            "modes_toggle", {"name": "all", "enabled": False}
        )
        self.assertEqual(["alpha", "beta"], all_off["changed"])
        reg = load_registry()
        self.assertFalse(reg["modes"]["alpha"]["enabled"])
        self.assertFalse(reg["modes"]["beta"]["enabled"])

        self.assert_tool_error(
            self.call_tool("modes_toggle", {"name": "all"}), "enabled"
        )
        self.assert_tool_error(
            self.call_tool("modes_toggle", {"name": "ghost"}), "Unknown mode"
        )
        self.assert_tool_error(self.call_tool("modes_toggle", {}), "name")
        self.assert_tool_error(
            self.call_tool("modes_toggle", {"name": "alpha", "enabled": "yes"}),
            "boolean",
        )
        self.assert_tool_error(
            self.call_tool("modes_toggle", {"name": "alpha", "extra": 1}),
            "Unknown argument",
        )

    def test_tool_errors_do_not_crash_server_loop(self):
        raw = rpc_line(
            1,
            "tools/call",
            {"name": "modes_toggle", "arguments": {"name": "ghost"}},
        ) + rpc_line(2, "ping")
        responses = parse_newline_output(self.run_bytes(raw))
        self.assertEqual(2, len(responses))
        self.assertTrue(responses[0]["result"]["isError"])
        self.assertEqual(2, responses[1]["id"])
        self.assertEqual({}, responses[1]["result"])

    def test_unknown_tool_and_bad_arguments(self):
        self.assert_tool_error(self.call_tool("no_such_tool"), "Unknown tool")
        self.assert_tool_error(
            self.call_tool("modes_add", {"source": str(self.tmp_path / "missing")})
        )
        self.assert_tool_error(
            self.call_tool("modes_add", {"source": str(self.skill_a_dir), "priority": "high"}),
            "priority",
        )

    def test_profile_list_and_use(self):
        self.tool_payload("modes_add", {"source": str(self.skill_a_dir)})
        self.tool_payload("modes_add", {"source": str(self.skill_b_dir), "enabled": False})
        save_profile("focus", ["alpha"])

        listed = self.tool_payload("modes_profile_list")
        self.assertIsNone(listed["activeProfile"])
        self.assertEqual(1, len(listed["profiles"]))
        self.assertEqual("focus", listed["profiles"][0]["name"])
        self.assertEqual(["alpha"], listed["profiles"][0]["modes"])
        self.assertFalse(listed["profiles"][0]["active"])

        used = self.tool_payload("modes_profile_use", {"name": "focus"})
        self.assertEqual("focus", used["profile"])
        self.assertEqual("focus", used["activeProfile"])
        self.assertEqual(["alpha"], used["enabled"])
        self.assertEqual(["beta"], used["disabled"])
        reg = load_registry()
        self.assertEqual("focus", reg["activeProfile"])
        self.assertTrue(reg["modes"]["alpha"]["enabled"])
        self.assertFalse(reg["modes"]["beta"]["enabled"])

        listed_after = self.tool_payload("modes_profile_list")
        self.assertEqual("focus", listed_after["activeProfile"])
        self.assertTrue(listed_after["profiles"][0]["active"])

        self.assert_tool_error(
            self.call_tool("modes_profile_use", {"name": "missing"}),
            "Unknown profile",
        )

    def test_eval_summary_missing_present_and_invalid(self):
        missing = self.tool_payload("modes_eval_summary")
        self.assertFalse(missing["available"])
        self.assertIn("message", missing)
        self.assertEqual(
            str(self.modes_home / "evals" / "latest.json"), missing["path"]
        )

        eval_dir = self.modes_home / "evals"
        eval_dir.mkdir(parents=True)
        latest = eval_dir / "latest.json"
        latest.write_text(
            json.dumps({"runId": "r1", "passed": 3, "failed": 0, "cases": []}),
            encoding="utf-8",
        )
        present = self.tool_payload("modes_eval_summary")
        self.assertTrue(present["available"])
        self.assertEqual("r1", present["runId"])
        self.assertEqual(3, present["passed"])
        self.assertEqual(str(latest), present["path"])

        latest.write_text("{not json", encoding="utf-8")
        self.assert_tool_error(self.call_tool("modes_eval_summary"), "Could not read")

    def test_real_subprocess_with_isolated_home(self):
        init = rpc_line(1, "initialize", {"protocolVersion": "2024-11-05"})
        initialized = (
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            .encode("utf-8")
            + b"\n"
        )
        add = rpc_frame(
            2,
            "tools/call",
            {
                "name": "modes_add",
                "arguments": {"source": str(self.skill_a_dir), "priority": 5},
            },
        )
        status = rpc_line(
            3,
            "tools/call",
            {"name": "modes_status", "arguments": {}},
        )
        env = {
            **os.environ,
            "T3_MODES_HOME": str(self.modes_home),
            "HOME": str(self.fake_home),
            "USERPROFILE": str(self.fake_home),
        }
        env.pop("HOMEDRIVE", None)
        env.pop("HOMEPATH", None)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; sys.path.insert(0, 'src'); "
                    "from t3_modes.mcp_server import run_mcp_server; "
                    "raise SystemExit(run_mcp_server())"
                ),
            ],
            input=init + initialized + add + status,
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", "replace"))
        self.assertEqual(b"", proc.stderr)
        parsed = parse_framed_output(proc.stdout)
        self.assertEqual(
            ["newline", "content-length", "newline"], [p[0] for p in parsed]
        )
        self.assertEqual([1, 2, 3], [p[1]["id"] for p in parsed])
        self.assertEqual(
            "2024-11-05", parsed[0][1]["result"]["protocolVersion"]
        )

        add_result = parsed[1][1]["result"]
        self.assertFalse(add_result.get("isError", False), add_result)
        add_payload = json.loads(add_result["content"][0]["text"])
        self.assertEqual("alpha", add_payload["mode"]["name"])

        status_result = parsed[2][1]["result"]
        self.assertFalse(status_result.get("isError", False), status_result)
        status_payload = json.loads(status_result["content"][0]["text"])
        by_name = {entry["name"]: entry for entry in status_payload["modes"]}
        self.assertTrue(by_name["alpha"]["enabled"])

        self.assertTrue((self.modes_home / "registry.json").is_file())
        self.assertTrue((self.fake_home / ".claude" / "skills" / "alpha").is_symlink())


if __name__ == "__main__":
    unittest.main()
