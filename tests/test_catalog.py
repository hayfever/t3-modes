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

from t3_modes.catalog import (  # noqa: E402
    get_git_head,
    install_pack,
    load_catalog,
    search_catalog,
    update_modes,
)
from t3_modes.registry import add_mode, load_registry, sources_dir  # noqa: E402


def run_git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Catalog Test",
        "GIT_AUTHOR_EMAIL": "catalog@example.invalid",
        "GIT_COMMITTER_NAME": "Catalog Test",
        "GIT_COMMITTER_EMAIL": "catalog@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def init_git_repo(path: Path, *, bare: bool = False) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if bare:
        run_git(path, "init", "--bare")
    else:
        run_git(path, "init")
    run_git(path, "symbolic-ref", "HEAD", "refs/heads/main")


def commit_file(repo: Path, rel_name: str, content: str, message: str) -> str:
    target = repo / rel_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    run_git(repo, "add", rel_name)
    run_git(repo, "commit", "-m", message)
    return run_git(repo, "rev-parse", "HEAD")


def make_skill_dir(base: Path, name: str, description: str = "Fixture mode") -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\nlicense: MIT\n---\n# {name}\n\nUse {name}.\n",
        encoding="utf-8",
    )
    return base


def write_catalog(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.modes_home = self.tmp_path / "modes-home"
        self.fake_home = self.tmp_path / "fake-home"
        self.fake_home.mkdir()
        self._old_home = os.environ.get("T3_MODES_HOME")
        self._old_catalog = os.environ.get("T3_MODES_CATALOG")
        os.environ["T3_MODES_HOME"] = str(self.modes_home)
        os.environ.pop("T3_MODES_CATALOG", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, old in (("T3_MODES_HOME", self._old_home), ("T3_MODES_CATALOG", self._old_catalog)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

    def test_bundled_catalog_is_public_and_modes_exist(self):
        index_path = ROOT / "registry-index.json"
        raw = index_path.read_text(encoding="utf-8")
        for forbidden in ("/home/", "/Users/", "~/", "C:\\Users\\"):
            self.assertNotIn(forbidden, raw)

        catalog = load_catalog(index_path)
        self.assertEqual(catalog, load_catalog())
        self.assertEqual(1, catalog["version"])

        modes = {mode["name"]: mode for mode in catalog["modes"]}
        self.assertEqual(
            {"succinct", "first-principles", "adversarial-review", "deep-build"},
            set(modes),
        )
        public_repos = {"hayfever/succinct"}
        required_keys = {"name", "description", "source", "priority", "stopPhrases", "tags"}

        for name, mode in modes.items():
            self.assertTrue(required_keys.issubset(mode.keys()), name)
            self.assertTrue(mode["description"].strip())
            self.assertTrue(mode["tags"])
            self.assertTrue(mode["stopPhrases"])
            source = mode["source"]
            if source.startswith("modes/"):
                skill_dir = ROOT / source
                skill_file = skill_dir / "SKILL.md"
                self.assertTrue(skill_file.is_file(), source)
                text = skill_file.read_text(encoding="utf-8")
                lines = text.splitlines()
                self.assertGreaterEqual(len(lines), 50, f"{name}: too few lines")
                self.assertLessEqual(len(lines), 90, f"{name}: too many lines")
                self.assertEqual("---", lines[0].strip())
                frontmatter = "\n".join(lines[1 : lines.index("---", 1)])
                self.assertIn(f"name: {name}", frontmatter)
                self.assertIn("description:", frontmatter)
                self.assertIn("disable-model-invocation: true", frontmatter)
                self.assertIn("license: MIT", frontmatter)
                for phrase in mode["stopPhrases"]:
                    self.assertIn(phrase, text)
                for forbidden in ("/home/", "/Users/", "~/", "\u2014", "\u2013"):
                    self.assertNotIn(forbidden, text)
            else:
                self.assertIn(source, public_repos)

        expected_packs = {
            "build": ["succinct", "deep-build"],
            "review": ["succinct", "adversarial-review"],
            "architect": ["succinct", "first-principles"],
            "minimal": ["succinct"],
            "strict-eng": ["succinct", "deep-build", "adversarial-review"],
        }
        self.assertEqual(expected_packs, catalog["packs"])
        for pack_modes in catalog["packs"].values():
            for mode_name in pack_modes:
                self.assertIn(mode_name, modes)

    def test_load_catalog_explicit_env_and_errors(self):
        catalog_a = {
            "version": 1,
            "modes": [{"name": "alpha", "description": "A", "source": "modes/alpha", "priority": 10, "stopPhrases": [], "tags": []}],
            "packs": {"one": ["alpha"]},
        }
        catalog_b = {
            "version": 1,
            "modes": [{"name": "beta", "description": "B", "source": "modes/beta", "priority": 20, "stopPhrases": [], "tags": []}],
            "packs": {"two": ["beta"]},
        }
        path_a = write_catalog(self.tmp_path / "a.json", catalog_a)
        path_b = write_catalog(self.tmp_path / "b.json", catalog_b)

        self.assertEqual("alpha", load_catalog(path_a)["modes"][0]["name"])
        os.environ["T3_MODES_CATALOG"] = str(path_b)
        self.assertEqual("beta", load_catalog()["modes"][0]["name"])
        self.assertEqual("alpha", load_catalog(path_a)["modes"][0]["name"])

        with self.assertRaises(FileNotFoundError):
            load_catalog(self.tmp_path / "missing.json")

        bad = self.tmp_path / "bad.json"
        bad.write_text("[]\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_catalog(bad)

    def test_search_catalog_filters_modes_and_packs(self):
        catalog = {
            "version": 1,
            "modes": [
                {
                    "name": "alpha",
                    "description": "Root cause planning",
                    "source": "modes/alpha",
                    "priority": 10,
                    "stopPhrases": [],
                    "tags": ["Architecture", "design"],
                },
                {
                    "name": "beta",
                    "description": "Security audit",
                    "source": "modes/beta",
                    "priority": 20,
                    "stopPhrases": [],
                    "tags": ["review", "edge-cases"],
                },
                {
                    "name": "gamma",
                    "description": "Formatting helper",
                    "source": "modes/gamma",
                    "priority": 30,
                    "stopPhrases": [],
                    "tags": ["style"],
                },
            ],
            "packs": {
                "build": ["alpha"],
                "review-pack": {
                    "description": "Deep security review",
                    "modes": ["beta"],
                    "tags": ["audit"],
                },
            },
        }
        path = write_catalog(self.tmp_path / "search.json", catalog)

        all_results = search_catalog("", index_path=path)
        self.assertEqual(["alpha", "beta", "gamma"], [m["name"] for m in all_results["modes"]])
        self.assertEqual({"build", "review-pack"}, set(all_results["packs"].keys()))

        security = search_catalog("SECURITY", index_path=path)
        self.assertEqual(["beta"], [m["name"] for m in security["modes"]])
        self.assertEqual({"review-pack"}, set(security["packs"].keys()))

        review = search_catalog("review", index_path=path)
        self.assertEqual(["beta"], [m["name"] for m in review["modes"]])
        self.assertEqual({"review-pack"}, set(review["packs"].keys()))

        architecture = search_catalog("architecture", index_path=path)
        self.assertEqual(["alpha"], [m["name"] for m in architecture["modes"]])
        self.assertEqual({}, architecture["packs"])

        build = search_catalog("BUILD", index_path=path)
        self.assertEqual([], build["modes"])
        self.assertEqual({"build"}, set(build["packs"].keys()))

        none = search_catalog("no-such-term", index_path=path)
        self.assertEqual([], none["modes"])
        self.assertEqual({}, none["packs"])

    def test_search_catalog_supports_pack_list_shape(self):
        catalog = {
            "version": 1,
            "modes": [],
            "packs": [
                {"name": "build", "description": "Ship fast", "modes": ["alpha"], "tags": ["delivery"]},
                {"name": "review", "description": "Audit code", "modes": ["beta"], "tags": ["quality"]},
            ],
        }
        path = write_catalog(self.tmp_path / "list-packs.json", catalog)
        matched = search_catalog("DELIVERY", index_path=path)
        self.assertEqual(1, len(matched["packs"]))
        self.assertEqual("build", matched["packs"][0]["name"])

    def test_get_git_head_detects_repository_and_returns_none_outside(self):
        repo = self.tmp_path / "repo"
        init_git_repo(repo)
        sha = commit_file(repo, "file.txt", "hello\n", "initial")

        self.assertEqual(sha, get_git_head(repo))
        self.assertEqual(sha, get_git_head(repo / "file.txt"))
        self.assertIsNone(get_git_head(self.tmp_path / "plain-dir"))
        plain = self.tmp_path / "plain"
        plain.mkdir()
        self.assertIsNone(get_git_head(plain))
        self.assertIsNone(get_git_head(self.tmp_path / "missing"))

    def test_install_pack_registers_saves_pins_activates_and_symlinks(self):
        git_mode = self.tmp_path / "fixtures" / "deep-mode"
        init_git_repo(git_mode)
        head = commit_file(
            git_mode,
            "SKILL.md",
            "---\nname: deep-mode\ndescription: Deep fixture\nlicense: MIT\n---\n# Deep\n",
            "init",
        )
        plain_mode = make_skill_dir(self.tmp_path / "fixtures" / "plain-mode", "plain-mode")
        catalog_path = write_catalog(
            self.tmp_path / "catalog.json",
            {
                "version": 1,
                "modes": [
                    {
                        "name": "deep-mode",
                        "description": "Deep fixture",
                        "source": str(git_mode),
                        "priority": 25,
                        "stopPhrases": ["stop deep-mode"],
                        "tags": ["build"],
                    },
                    {
                        "name": "plain-mode",
                        "description": "Plain fixture",
                        "source": str(plain_mode),
                        "priority": 35,
                        "stopPhrases": [],
                        "tags": ["plain"],
                    },
                ],
                "packs": {"shipping": ["deep-mode", "plain-mode"]},
            },
        )

        result = install_pack("Shipping", index_path=catalog_path, home=self.fake_home)
        self.assertEqual("shipping", result["pack"])
        self.assertEqual("shipping", result["profile"])
        self.assertTrue(result["activated"])
        self.assertEqual("shipping", result["activeProfile"])
        self.assertEqual(["deep-mode", "plain-mode"], result["modes"])
        self.assertEqual(head, result["pinnedCommits"]["deep-mode"])
        self.assertIsNone(result["pinnedCommits"]["plain-mode"])

        reg = load_registry()
        self.assertEqual("shipping", reg["activeProfile"])
        self.assertEqual(["deep-mode", "plain-mode"], reg["profiles"]["shipping"])
        deep = reg["modes"]["deep-mode"]
        self.assertEqual(head, deep["pinnedCommit"])
        self.assertEqual(25, deep["priority"])
        self.assertEqual(["stop deep-mode"], deep["stopPhrases"])
        self.assertTrue(deep["enabled"])
        plain = reg["modes"]["plain-mode"]
        self.assertNotIn("pinnedCommit", plain)
        self.assertEqual(["pause plain-mode", "stop plain-mode"], plain["stopPhrases"])
        self.assertTrue(plain["enabled"])

        for mode_name in ("deep-mode", "plain-mode"):
            expected_target = Path(reg["modes"][mode_name]["skillPath"]).parent.resolve()
            for rel in (
                ".claude/skills",
                ".codex/skills",
                ".agents/skills",
                ".gemini/config/skills",
                ".omp/agent/skills",
            ):
                link = self.fake_home / rel / mode_name
                self.assertTrue(link.is_symlink(), link)
                self.assertEqual(expected_target, link.resolve())

    def test_install_pack_without_activation_and_preserves_existing_state(self):
        one = make_skill_dir(self.tmp_path / "fixtures" / "one", "one")
        two = make_skill_dir(self.tmp_path / "fixtures" / "two", "two")
        catalog_path = write_catalog(
            self.tmp_path / "catalog.json",
            {
                "version": 1,
                "modes": [
                    {"name": "one", "description": "One", "source": str(one), "priority": 10, "stopPhrases": [], "tags": []},
                    {"name": "two", "description": "Two", "source": str(two), "priority": 20, "stopPhrases": [], "tags": []},
                ],
                "packs": {"first": ["one"], "second": ["one", "two"]},
            },
        )

        first = install_pack("first", index_path=catalog_path, home=self.fake_home)
        self.assertTrue(first["activated"])
        self.assertTrue(load_registry()["modes"]["one"]["enabled"])

        second = install_pack("second", index_path=catalog_path, activate=False, home=self.fake_home)
        self.assertFalse(second["activated"])
        self.assertEqual("first", second["activeProfile"])
        reg = load_registry()
        self.assertEqual("first", reg["activeProfile"])
        self.assertEqual(["one", "two"], reg["profiles"]["second"])
        self.assertTrue(reg["modes"]["one"]["enabled"])
        self.assertFalse(reg["modes"]["two"]["enabled"])

    def test_install_pack_resolves_builtin_relative_modes(self):
        catalog_path = write_catalog(
            self.tmp_path / "builtin.json",
            {
                "version": 1,
                "modes": [
                    {
                        "name": "deep-build",
                        "description": "Deep build",
                        "source": "modes/deep-build",
                        "priority": 30,
                        "stopPhrases": ["pause deep-build", "stop deep-build"],
                        "tags": ["implementation"],
                    }
                ],
                "packs": {"builtin": ["deep-build"]},
            },
        )
        install_pack("builtin", index_path=catalog_path, home=self.fake_home)
        reg = load_registry()
        entry = reg["modes"]["deep-build"]
        self.assertEqual(str((ROOT / "modes" / "deep-build").resolve()), entry["source"])
        self.assertTrue(Path(entry["skillPath"]).is_file())
        expected_head = get_git_head(ROOT / "modes" / "deep-build")
        if expected_head is None:
            self.assertNotIn("pinnedCommit", entry)
        else:
            self.assertEqual(expected_head, entry["pinnedCommit"])

    def test_install_pack_rejects_unknown_pack_or_mode(self):
        mode_dir = make_skill_dir(self.tmp_path / "fixtures" / "solo", "solo")
        catalog_path = write_catalog(
            self.tmp_path / "catalog.json",
            {
                "version": 1,
                "modes": [{"name": "solo", "description": "Solo", "source": str(mode_dir), "priority": 10, "stopPhrases": [], "tags": []}],
                "packs": {"broken": ["solo", "missing-mode"]},
            },
        )
        with self.assertRaises(KeyError):
            install_pack("unknown-pack", index_path=catalog_path, home=self.fake_home)
        with self.assertRaises(KeyError):
            install_pack("broken", index_path=catalog_path, home=self.fake_home)

    def test_update_modes_pulls_cloned_repo_and_pins_commit(self):
        origin = self.tmp_path / "origin"
        init_git_repo(origin)
        first_sha = commit_file(
            origin,
            "SKILL.md",
            "---\nname: remote-mode\ndescription: Remote fixture\n---\n# V1\n",
            "v1",
        )
        bare = self.tmp_path / "remote.git"
        init_git_repo(bare, bare=True)
        run_git(origin, "remote", "add", "origin", str(bare))
        run_git(origin, "push", "-u", "origin", "main")

        clone = sources_dir() / "remote-mode"
        clone.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", str(bare), str(clone)],
            check=True,
            capture_output=True,
            text=True,
        )
        add_mode(str(clone))
        self.assertEqual(first_sha, get_git_head(clone))

        second_sha = commit_file(
            origin,
            "SKILL.md",
            "---\nname: remote-mode\ndescription: Remote fixture\n---\n# V2\n",
            "v2",
        )
        run_git(origin, "push", "origin", "main")

        results = update_modes("remote-mode")
        self.assertEqual(
            [{"name": "remote-mode", "status": "updated", "commit": second_sha}],
            results,
        )
        self.assertIn("# V2", (clone / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual(second_sha, load_registry()["modes"]["remote-mode"]["pinnedCommit"])

        again = update_modes("all")
        self.assertEqual(
            [{"name": "remote-mode", "status": "up-to-date", "commit": second_sha}],
            again,
        )

    def test_update_modes_refreshes_local_mode_without_mutating_worktree(self):
        repo = self.tmp_path / "local-mode"
        init_git_repo(repo)
        first_sha = commit_file(
            repo,
            "SKILL.md",
            "---\nname: local-mode\ndescription: Local fixture\n---\n# Local\n",
            "v1",
        )
        add_mode(str(repo))

        skill_file = repo / "SKILL.md"
        edited = skill_file.read_text(encoding="utf-8") + "\nUncommitted local edit.\n"
        skill_file.write_text(edited, encoding="utf-8")

        refreshed = update_modes("local-mode")
        self.assertEqual(
            [{"name": "local-mode", "status": "refreshed", "commit": first_sha}],
            refreshed,
        )
        self.assertEqual(edited, skill_file.read_text(encoding="utf-8"))
        self.assertIn("SKILL.md", run_git(repo, "status", "--porcelain"))
        self.assertEqual(first_sha, load_registry()["modes"]["local-mode"]["pinnedCommit"])

        run_git(repo, "add", "SKILL.md")
        run_git(repo, "commit", "-m", "v2")
        second_sha = run_git(repo, "rev-parse", "HEAD")
        self.assertNotEqual(first_sha, second_sha)

        advanced = update_modes("all")
        self.assertEqual(
            [{"name": "local-mode", "status": "refreshed", "commit": second_sha}],
            advanced,
        )
        self.assertEqual(second_sha, load_registry()["modes"]["local-mode"]["pinnedCommit"])

        stable = update_modes("all")
        self.assertEqual(
            [{"name": "local-mode", "status": "up-to-date", "commit": second_sha}],
            stable,
        )

    def test_update_modes_reports_non_git_missing_and_unknown(self):
        plain = make_skill_dir(self.tmp_path / "plain-mode", "plain-mode")
        add_mode(str(plain))

        gone = make_skill_dir(self.tmp_path / "gone-mode", "gone-mode")
        add_mode(str(gone))
        shutil.rmtree(gone)

        results = {item["name"]: item for item in update_modes("all")}
        self.assertEqual(
            {"name": "plain-mode", "status": "not-git", "commit": None},
            results["plain-mode"],
        )
        self.assertEqual(
            {"name": "gone-mode", "status": "missing", "commit": None},
            results["gone-mode"],
        )

        with self.assertRaises(KeyError):
            update_modes("does-not-exist")


if __name__ == "__main__":
    unittest.main()
