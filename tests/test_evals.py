import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from t3_modes.evals import (  # noqa: E402
    RunnerError,
    build_mode_prompt,
    check_response,
    format_compatibility_badge,
    format_eval_report,
    load_prompts,
    run_eval,
    run_prompt,
)
from t3_modes.registry import add_mode  # noqa: E402


def _coding_case(**extra):
    case = {"id": "case-1", "category": "coding", "prompt": "Write a parser."}
    case.update(extra)
    return case


class EvalHarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.modes_home = self.tmp_path / "modes-home"
        self._old_home = os.environ.get("T3_MODES_HOME")
        os.environ["T3_MODES_HOME"] = str(self.modes_home)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._old_home is None:
            os.environ.pop("T3_MODES_HOME", None)
        else:
            os.environ["T3_MODES_HOME"] = self._old_home

    def _make_mode(self, name, body="Rule text.", checks=None, priority=50):
        source = self.tmp_path / f"mode-{name}"
        source.mkdir()
        (source / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: test mode\n---\n# {name}\n{body}\n",
            encoding="utf-8",
        )
        if checks is not None:
            (source / "evals").mkdir()
            (source / "evals" / "checks.json").write_text(
                json.dumps(checks), encoding="utf-8"
            )
        return add_mode(str(source), enabled=True, priority=priority)

    def _write_prompts(self, cases, name="prompts.jsonl"):
        path = self.tmp_path / name
        path.write_text(
            "\n".join(json.dumps(case) for case in cases) + "\n", encoding="utf-8"
        )
        return path

    # -- prompt loading ----------------------------------------------------

    def test_load_prompts_default_dataset(self):
        cases = load_prompts()
        self.assertEqual(10, len(cases))
        ids = {case["id"] for case in cases}
        self.assertEqual(10, len(ids))
        categories = {case["category"] for case in cases}
        for expected in ("coding", "architecture", "debugging", "writing", "strategy"):
            self.assertIn(expected, categories)
        self.assertTrue(any(case.get("trivial") is True for case in cases))
        self.assertTrue(any(case.get("contract") == "strict" for case in cases))
        for case in cases:
            self.assertTrue(case["prompt"].strip())

    def test_load_prompts_custom_file_and_errors(self):
        path = self.tmp_path / "custom.jsonl"
        path.write_text(
            "# comment line is ignored\n"
            '{"id": "a", "prompt": "Hello there"}\n'
            "\n"
            '{"id": "b", "category": "coding", "prompt": "Write code"}\n',
            encoding="utf-8",
        )
        cases = load_prompts(path)
        self.assertEqual(["a", "b"], [case["id"] for case in cases])
        self.assertEqual("general", cases[0]["category"])

        bad_json = self.tmp_path / "bad.jsonl"
        bad_json.write_text('{"id": "x", "prompt": "ok"}\n{not json}\n', encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            load_prompts(bad_json)
        self.assertIn("bad.jsonl:2", str(ctx.exception))

        missing_prompt = self.tmp_path / "missing.jsonl"
        missing_prompt.write_text('{"id": "x"}\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            load_prompts(missing_prompt)

        duplicate = self.tmp_path / "dup.jsonl"
        duplicate.write_text(
            '{"id": "x", "prompt": "one"}\n{"id": "x", "prompt": "two"}\n',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            load_prompts(duplicate)

        with self.assertRaises(FileNotFoundError):
            load_prompts(self.tmp_path / "does-not-exist.jsonl")

    # -- prompt composition ------------------------------------------------

    def test_build_mode_prompt_priority_and_stripped_body(self):
        second = self._make_mode("second", body="Rule SECOND.", priority=20)
        first = self._make_mode("first", body="Rule FIRST.", priority=10)

        composed = build_mode_prompt([second, first], "Do the task.")
        self.assertLess(
            composed.index("T3 MODE ACTIVE: first"),
            composed.index("T3 MODE ACTIVE: second"),
        )
        self.assertIn("Rule FIRST.", composed)
        self.assertIn("Rule SECOND.", composed)
        self.assertNotIn("name: first", composed)
        self.assertTrue(composed.endswith("Do the task."))

        ghost = {"name": "ghost", "skillPath": str(self.tmp_path / "missing" / "SKILL.md")}
        self.assertEqual("Only prompt.", build_mode_prompt([ghost], "Only prompt."))

    # -- succinct checks ---------------------------------------------------

    def test_succinct_passes_clean_response_and_ignores_code(self):
        response = (
            "The parser keeps one rule: reject empty input.\n\n"
            "```python\n"
            'value = "a - b"  # em dash \u2014 and semicolon;\n'
            "# Hope this helps\n"
            "```\n\n"
            "Use `a - b` inline.\n\n"
            "- One.\n"
            "- Two.\n\n"
            "Next action: add a unit test.\n"
        )
        result = check_response("succinct", response, _coding_case())
        self.assertTrue(result["passed"], result["failures"])
        self.assertEqual(1.0, result["score"])
        self.assertEqual([], result["failures"])
        self.assertEqual("succinct", result["mode"])

    def test_succinct_detects_each_failure(self):
        cases = {
            "em dash": ("This is fine \u2014 really.", "dash"),
            "en dash": ("Range 1\u20135 is wide.", "dash"),
            "spaced hyphen": ("This - that.", "dash"),
            "spaced double hyphen": ("This -- that.", "dash"),
            "closer": ("Done.\nHope this helps.", "closer"),
            "semicolon": ("One thing; another thing.", "semicolon"),
            "preamble-certainly": ("Certainly! Here is the answer.", "preamble"),
            "preamble-great": ("Great question. Here is the answer.", "preamble"),
            "preamble-sure": ("Sure, here is the answer.", "preamble"),
            "list": ("- a\n- b\n- c\n- d\n- e\n- f\n", "list has 6"),
        }
        for name, (response, token) in cases.items():
            with self.subTest(case=name):
                result = check_response("succinct", response, _coding_case())
                self.assertFalse(result["passed"])
                self.assertLess(result["score"], 1.0)
                joined = " ".join(result["failures"]).lower()
                self.assertIn(token, joined)

        five_items = check_response("succinct", "- a\n- b\n- c\n- d\n- e\n", _coding_case())
        self.assertTrue(five_items["passed"])

    # -- think-big checks --------------------------------------------------

    def test_think_big_passes_and_fails(self):
        passing = (
            "## Answer\n\nShort answer.\n\n"
            "### Think big\n\n"
            "- **Where this plays small:** The plan treats one local case as the whole problem.\n"
            "- **Next leverage jump:** Reuse one shared path so every caller gains the same fix.\n"
        )
        result = check_response("think-big", passing, _coding_case())
        self.assertTrue(result["passed"], result["failures"])

        missing = check_response("think-big", "## Answer\n\nShort answer.", _coding_case())
        self.assertFalse(missing["passed"])
        self.assertIn("Think big", " ".join(missing["failures"]))

        one_point = (
            "### Think big\n\n"
            "- **Where this plays small:** One point only that is long enough to count.\n"
        )
        weak = check_response("think-big", one_point, _coding_case())
        self.assertFalse(weak["passed"])
        self.assertIn("at least 2", " ".join(weak["failures"]))

    def test_think_big_skips_contract_and_trivial(self):
        strict_case = _coding_case(contract="strict", category="contract")
        trivial_case = _coding_case(trivial=True, category="lookup")
        for case in (strict_case, trivial_case):
            result = check_response("think-big", "{}", case)
            self.assertTrue(result["passed"])
            self.assertEqual(1.0, result["score"])
            self.assertEqual([], result["failures"])

    # -- first-principles and adversarial-review ---------------------------

    def test_first_principles_checks(self):
        passing = (
            "Assumption: the input list is sorted.\n"
            "Constraint: memory use must stay small."
        )
        result = check_response("first-principles", passing, _coding_case())
        self.assertTrue(result["passed"], result["failures"])

        failing = check_response("first-principles", "Just run the command.", _coding_case())
        self.assertFalse(failing["passed"])
        self.assertIn("signal groups", " ".join(failing["failures"]))

        strict_case = _coding_case(contract="strict")
        skipped = check_response("first-principles", "{}", strict_case)
        self.assertTrue(skipped["passed"])

    def test_adversarial_review_checks(self):
        passing = (
            "Edge case: empty input is not handled.\n"
            "Failure mode: retry loops after a timeout."
        )
        result = check_response("adversarial-review", passing, _coding_case())
        self.assertTrue(result["passed"], result["failures"])

        failing = check_response("adversarial-review", "Looks good to me.", _coding_case())
        self.assertFalse(failing["passed"])
        self.assertIn("failure modes", " ".join(failing["failures"]))

        writing_case = {
            "id": "w1",
            "category": "writing",
            "prompt": "Rewrite this sentence in plain English.",
        }
        skipped = check_response("adversarial-review", "Looks good.", writing_case)
        self.assertTrue(skipped["passed"])

        trivial_case = _coding_case(trivial=True)
        self.assertTrue(check_response("adversarial-review", "Fine.", trivial_case)["passed"])

    # -- custom checks.json and generic fallback ---------------------------

    def test_custom_checks_json_rules(self):
        checks = {
            "forbid_patterns": ["TODO", {"pattern": "\u2014", "reason": "no em dash"}],
            "require_patterns": ["## Answer", {"pattern": "next action", "flags": "i"}],
            "max_list_items": 2,
            "command": [
                sys.executable,
                "-c",
                "import sys; data = sys.stdin.read(); sys.exit(0 if 'OK' in data else 1)",
            ],
        }
        entry = self._make_mode("custom", checks=checks)

        good = (
            "## Answer\n\n"
            "- One item with OK.\n"
            "- Two items.\n\n"
            "Next action: verify.\n"
        )
        result = check_response("custom", good, _coding_case(), mode_entry=entry)
        self.assertTrue(result["passed"], result["failures"])
        self.assertEqual(1.0, result["score"])

        failures_to_check = {
            "forbid-pattern": (
                "## Answer\n\nTODO\nOK\nNext action: verify.\n",
                "TODO",
            ),
            "forbid-reason": (
                "## Answer\n\nBad \u2014 OK\nNext action: verify.\n",
                "no em dash",
            ),
            "missing-require": (
                "OK\nNext action: verify.\n",
                "## Answer",
            ),
            "too-many-items": (
                "## Answer\n\n- a\n- b\n- c\n\nOK\nNext action: verify.\n",
                "list has 3",
            ),
            "command-fail": (
                "## Answer\n\nNo token here\nNext action: verify.\n",
                "command exited 1",
            ),
        }
        for name, (response, token) in failures_to_check.items():
            with self.subTest(case=name):
                bad = check_response("custom", response, _coding_case(), mode_entry=entry)
                self.assertFalse(bad["passed"])
                self.assertIn(token, " ".join(bad["failures"]))

        # checks.json takes precedence over built-in rules.
        override = self._make_mode("succinct", checks={"require_patterns": ["CUSTOM_OK"]})
        result = check_response(
            "succinct",
            "CUSTOM_OK \u2014 semicolon;",
            _coding_case(),
            mode_entry=override,
        )
        self.assertTrue(result["passed"], result["failures"])

    def test_invalid_checks_json_fails(self):
        entry = self._make_mode("broken", checks={"require_patterns": ["x"]})
        checks_path = Path(entry["source"]) / "evals" / "checks.json"
        checks_path.write_text("{not valid json", encoding="utf-8")
        result = check_response("broken", "x", _coding_case(), mode_entry=entry)
        self.assertFalse(result["passed"])
        self.assertEqual(0.0, result["score"])
        self.assertIn("invalid checks file", " ".join(result["failures"]))

    def test_generic_fallback_checks_non_empty_and_case_rules(self):
        result = check_response("mystery", "Some answer.", _coding_case())
        self.assertTrue(result["passed"])

        empty = check_response("mystery", "   ", _coding_case())
        self.assertFalse(empty["passed"])
        self.assertIn("empty response", empty["failures"])

        case = _coding_case(require_patterns=["MUST"], forbid_patterns=["BANNED"])
        self.assertTrue(check_response("mystery", "MUST be here", case)["passed"])
        banned = check_response("mystery", "MUST be BANNED", case)
        self.assertFalse(banned["passed"])
        self.assertIn("BANNED", " ".join(banned["failures"]))

    # -- runner adapters ---------------------------------------------------

    def test_run_prompt_mock_drives_checks_by_mode_markers(self):
        composed = (
            "T3 MODE ACTIVE: succinct (persistent global mode). Rules.\n\n"
            "T3 MODE ACTIVE: think-big (persistent global mode). Rules.\n\n"
            "T3 MODE ACTIVE: first-principles (persistent global mode). Rules.\n\n"
            "T3 MODE ACTIVE: adversarial-review (persistent global mode). Rules.\n\n"
            "Explain the cache design."
        )
        response = run_prompt("mock", composed)
        for mode_name in ("succinct", "think-big", "first-principles", "adversarial-review"):
            with self.subTest(mode=mode_name):
                result = check_response(mode_name, response, _coding_case())
                self.assertTrue(result["passed"], result["failures"])

        strict_prompt = composed + "\n\nReturn only a JSON object."
        strict_response = run_prompt("mock", strict_prompt)
        self.assertEqual(
            {"language": "Python", "version": "3.12"}, json.loads(strict_response)
        )

        broken_prompt = composed + "\n\n[[mock:break:succinct]]"
        broken = run_prompt("mock", broken_prompt)
        self.assertFalse(check_response("succinct", broken, _coding_case())["passed"])

        inactive_prompt = "T3 MODE ACTIVE: succinct. Rules.\n\n[[mock:break:beta]]"
        clean = run_prompt("mock", inactive_prompt)
        self.assertTrue(check_response("succinct", clean, _coding_case())["passed"])

    def test_mock_strict_detection_ignores_mode_bodies(self):
        composed = (
            "T3 MODE ACTIVE: succinct (persistent global mode). Rules.\n\n"
            'Output contract ("return only X", a word limit, an exact format) wins.\n\n'
            "T3 MODE ACTIVE: think-big (persistent global mode). Rules.\n\n"
            "Write a parser."
        )
        response = run_prompt("mock", composed)
        self.assertNotIn('"language"', response)
        for mode_name in ("succinct", "think-big"):
            with self.subTest(mode=mode_name):
                result = check_response(mode_name, response, _coding_case())
                self.assertTrue(result["passed"], result["failures"])

        strict_response = run_prompt(
            "mock", composed.rsplit("\n\n", 1)[0] + "\n\nReturn only a JSON object."
        )
        self.assertEqual(
            {"language": "Python", "version": "3.12"}, json.loads(strict_response)
        )

    def test_run_eval_with_strict_phrase_in_mode_body(self):
        self._make_mode(
            "succinct",
            body='Output contract ("return only X", a word limit, an exact format) wins.',
        )
        self._make_mode("think-big", body="Add a Think big block.")
        prompts_path = self._write_prompts(
            [
                {"id": "coding", "category": "coding", "prompt": "Write a parser."},
                {
                    "id": "strict",
                    "category": "contract",
                    "prompt": "Return only a JSON object with keys \"language\" and \"version\".",
                    "contract": "strict",
                },
            ]
        )
        report = run_eval(
            ["succinct", "think-big"],
            runner="mock",
            prompts_path=prompts_path,
        )
        self.assertEqual(1.0, report["compatibilityScore"])
        for name in ("succinct", "think-big"):
            with self.subTest(mode=name):
                info = report["modeScores"][name]
                self.assertEqual(1.0, info["passRate"])
                self.assertEqual(2, info["passed"])

    def test_run_prompt_adapter_argv_and_errors(self):
        with mock.patch("t3_modes.evals.shutil.which", return_value="/fake/bin/tool"):
            with mock.patch("t3_modes.evals.subprocess.run") as run_mock:
                run_mock.return_value = subprocess.CompletedProcess(
                    [], 0, stdout="ok\n", stderr=""
                )

                output = run_prompt("omp", "hello prompt", model="m1")
                self.assertEqual("ok", output)
                self.assertEqual(
                    [
                        "omp",
                        "--no-session",
                        "--no-tools",
                        "--no-rules",
                        "--no-skills",
                        "--no-extensions",
                        "--no-context-files",
                        "--model",
                        "m1",
                        "-p",
                        "hello prompt",
                    ],
                    run_mock.call_args.args[0],
                )

                run_prompt("claude", "hi", model="cm")
                self.assertEqual(
                    [
                        "claude",
                        "--no-session-persistence",
                        "--disable-slash-commands",
                        "--setting-sources",
                        "",
                        "--tools",
                        "",
                        "--model",
                        "cm",
                        "-p",
                        "hi",
                    ],
                    run_mock.call_args.args[0],
                )

                run_prompt("pi", "hi", model="pm")
                self.assertEqual(
                    [
                        "pi",
                        "--no-session",
                        "--no-tools",
                        "--no-extensions",
                        "--no-skills",
                        "--no-mcp",
                        "--model",
                        "pm",
                        "-p",
                        "hi",
                    ],
                    run_mock.call_args.args[0],
                )

                run_mock.return_value = subprocess.CompletedProcess(
                    [], 3, stdout="", stderr="boom\n"
                )
                with self.assertRaises(RunnerError) as ctx:
                    run_prompt("claude", "hello")
                self.assertIn("exit", str(ctx.exception))
                self.assertIn("boom", str(ctx.exception))

        with mock.patch("t3_modes.evals.shutil.which", return_value=None):
            with self.assertRaises(RunnerError) as ctx:
                run_prompt("omp", "hello")
        self.assertIn("PATH", str(ctx.exception))
        self.assertIn("omp", str(ctx.exception))

        with self.assertRaises(ValueError):
            run_prompt("not-a-runner", "hello")

    # -- run_eval ----------------------------------------------------------

    def test_run_eval_mock_saves_latest_report(self):
        self._make_mode("succinct", body="Keep prose tight.")
        self._make_mode("think-big", body="Add a Think big block.")
        self._make_mode("first-principles", body="Analyze assumptions.")
        prompts_path = self._write_prompts(
            [
                {"id": "p1", "category": "coding", "prompt": "Write a parser."},
                {"id": "p2", "category": "writing", "prompt": "Rewrite this line."},
                {
                    "id": "p3",
                    "category": "lookup",
                    "prompt": "What does 404 mean?",
                    "trivial": True,
                },
                {
                    "id": "p4",
                    "category": "contract",
                    "prompt": "Return only JSON.",
                    "contract": "strict",
                },
            ]
        )

        report = run_eval(
            ["succinct", "think-big", "first-principles"],
            runner="mock",
            prompts_path=prompts_path,
        )
        self.assertEqual(4, report["promptCount"])
        self.assertEqual(
            ["succinct", "think-big", "first-principles"], report["targetModes"]
        )
        self.assertEqual([], report["baselineModes"])
        self.assertEqual("mock", report["runner"])
        self.assertEqual([], report["regressions"])
        self.assertEqual([], report["samples"])
        self.assertEqual(1.0, report["compatibilityScore"])
        for name in report["targetModes"]:
            info = report["modeScores"][name]
            self.assertEqual(1.0, info["passRate"])
            self.assertEqual(4, info["passed"])
            self.assertEqual(4, info["total"])
            self.assertIsNone(info["baselinePassRate"])
            self.assertIsNone(info["delta"])

        latest = self.modes_home / "evals" / "latest.json"
        self.assertTrue(latest.is_file())
        self.assertEqual(str(latest), report["savedPath"])
        self.assertEqual(report, json.loads(latest.read_text(encoding="utf-8")))

    def test_run_eval_baseline_comparison_and_regressions(self):
        alpha_checks = {
            "require_patterns": ["## Answer"],
            "forbid_patterns": ["BROKEN_CONFLICT"],
        }
        beta_checks = {"require_patterns": ["## Answer"]}
        self._make_mode("alpha", checks=alpha_checks)
        self._make_mode("beta", checks=beta_checks)

        prompts_path = self._write_prompts(
            [
                {"id": "normal-case", "category": "coding", "prompt": "Explain a cache."},
                {
                    "id": "break-case",
                    "category": "coding",
                    "prompt": "Explain a queue. [[mock:break:beta]]",
                },
            ]
        )

        report = run_eval(
            ["alpha", "beta"],
            against=["alpha"],
            runner="mock",
            prompts_path=prompts_path,
            save_latest=False,
        )
        self.assertEqual(["alpha"], report["baselineModes"])
        self.assertEqual(0.5, report["modeScores"]["alpha"]["passRate"])
        self.assertEqual(1.0, report["modeScores"]["alpha"]["baselinePassRate"])
        self.assertEqual(-0.5, report["modeScores"]["alpha"]["delta"])
        self.assertIsNone(report["modeScores"]["beta"]["baselinePassRate"])
        self.assertEqual(0.5, report["compatibilityScore"])
        self.assertEqual(1, len(report["regressions"]))
        regression = report["regressions"][0]
        self.assertEqual("alpha", regression["mode"])
        self.assertEqual(1.0, regression["baseline"])
        self.assertEqual(0.5, regression["target"])
        self.assertEqual(-0.5, regression["delta"])
        self.assertEqual(["break-case"], regression["prompts"])
        self.assertTrue(report["samples"])
        self.assertEqual("break-case", report["samples"][0]["id"])
        self.assertEqual("alpha", report["samples"][0]["mode"])
        self.assertFalse((self.modes_home / "evals" / "latest.json").exists())

        clean_path = self._write_prompts(
            [{"id": "normal-case", "category": "coding", "prompt": "Explain a cache."}],
            name="clean.jsonl",
        )
        clean_report = run_eval(
            ["alpha", "beta"],
            against=["alpha"],
            runner="mock",
            prompts_path=clean_path,
            save_latest=False,
        )
        self.assertEqual([], clean_report["regressions"])
        self.assertEqual(0.0, clean_report["modeScores"]["alpha"]["delta"])
        self.assertEqual(1.0, clean_report["compatibilityScore"])

    # -- formatting --------------------------------------------------------

    def test_format_eval_report_and_badge(self):
        report = {
            "timestamp": "2026-12-25T00:00:00+00:00",
            "runner": "mock",
            "model": "test-model",
            "targetModes": ["succinct", "alpha"],
            "baselineModes": ["succinct"],
            "promptCount": 2,
            "modeScores": {
                "succinct": {
                    "passRate": 1.0,
                    "passed": 2,
                    "total": 2,
                    "baselinePassRate": 1.0,
                    "delta": 0.0,
                },
                "alpha": {
                    "passRate": 0.5,
                    "passed": 1,
                    "total": 2,
                    "baselinePassRate": 1.0,
                    "delta": -0.5,
                },
            },
            "regressions": [
                {
                    "mode": "alpha",
                    "baseline": 1.0,
                    "target": 0.5,
                    "delta": -0.5,
                    "prompts": ["break-case"],
                }
            ],
            "compatibilityScore": 0.75,
            "samples": [
                {
                    "id": "break-case",
                    "category": "coding",
                    "mode": "alpha",
                    "score": 0.5,
                    "failures": ["missing required pattern: /## Answer/"],
                    "excerpt": "Broken response text.",
                }
            ],
        }

        markdown = format_eval_report(report)
        self.assertTrue(markdown.startswith("# t3-modes eval report"))
        self.assertIn("| Mode | Pass rate | Passed | Baseline | Delta |", markdown)
        self.assertIn("| `succinct` | 100.0% | 2/2 | 100.0% | +0.0 pts |", markdown)
        self.assertIn("| `alpha` | 50.0% | 1/2 | 100.0% | -50.0 pts |", markdown)
        self.assertIn("## Regressions", markdown)
        self.assertIn("`alpha`: baseline 100.0% to target 50.0% (-50.0 pts)", markdown)
        self.assertIn("## Failing excerpts", markdown)
        self.assertIn("missing required pattern: /## Answer/", markdown)
        self.assertIn("Broken response text.", markdown)
        self.assertNotIn("\u2014", markdown)

        empty_report = dict(report, samples=[], regressions=[])
        empty_markdown = format_eval_report(empty_report)
        self.assertIn("No failing checks.", empty_markdown)
        self.assertIn("No regressions detected against the baseline.", empty_markdown)

        badge = format_compatibility_badge(report)
        self.assertEqual(
            {"label", "message", "color", "shieldsUrl"}, set(badge.keys())
        )
        self.assertEqual("t3-modes compatibility", badge["label"])
        self.assertEqual("75%", badge["message"])
        self.assertEqual("yellow", badge["color"])
        self.assertEqual(
            "https://img.shields.io/badge/t3--modes_compatibility-75%25-yellow",
            badge["shieldsUrl"],
        )

        thresholds = [
            (0.95, "brightgreen"),
            (0.80, "yellow"),
            (0.60, "orange"),
            (0.20, "red"),
        ]
        for score, color in thresholds:
            with self.subTest(score=score):
                result = format_compatibility_badge({"compatibilityScore": score})
                self.assertEqual(color, result["color"])
                self.assertTrue(result["shieldsUrl"].endswith(f"-{color}"))


if __name__ == "__main__":
    unittest.main()
