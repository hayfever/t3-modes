# t3-modes

Composable, persistent runtime modes for [T3 Code](https://github.com/pingdotgg/t3code) and standalone coding agents.

Turn any `SKILL.md` (local path, GitHub `owner/repo`, or git URL) into an always-on, globally toggleable mode across Claude Code, Codex, Antigravity, OMP, and Pi with one shared hook process and one registry.

## Why this exists

Static config syncers write files to disk. They do not track live ON/OFF state across providers. `t3-modes` adds the runtime layer:

1. One shared registry at `~/.t3/modes/registry.json` holds every mode and its global state.
2. One hook process runs per event for all active modes, so hooks do not multiply per mode.
3. A toggle from any T3 Code thread or terminal reaches open threads on the next turn without duplicate prompt injection.
4. Prompt commands unwrap the T3 Code `<t3_code_instructions>...<user_request>...</user_request>` envelope automatically.

## Install

Install with `uv`:

```bash
uv tool install git+https://github.com/hayfever/t3-modes
t3-modes install
```

Install with `pipx`:

```bash
pipx install git+https://github.com/hayfever/t3-modes
t3-modes install
```

Or run from a clone:

```bash
git clone https://github.com/hayfever/t3-modes
cd t3-modes
./bin/t3-modes install
```

Run `t3-modes install` after the first install to wire provider hooks. Wired providers:

| Provider | Config |
| --- | --- |
| Claude Code | `~/.claude/settings.json` (`SessionStart`, `UserPromptSubmit`) |
| Codex | `~/.codex/hooks.json` (`SessionStart`, `UserPromptSubmit`) |
| Antigravity | `~/.gemini/config/hooks.json` and T3 provider `config/hooks.json` (`SessionStart`, `PreInvocation`) |
| OMP (`omp acp`) | `~/.omp/agent/extensions/t3-modes.ts` |
| Pi | `~/.pi/agent/extensions/t3-modes.ts` |

On Windows, Codex hook entries include a `commandWindows` command that runs `hooks/t3-modes.ps1` through PowerShell. The wrapper fails open and keeps hook failures out of the session.

## Catalog and packs

The bundled catalog lists reviewed modes and ready profile packs.

```bash
t3-modes search
t3-modes search review
t3-modes profile install build
t3-modes profile install strict-eng --no-activate
```

Available packs: `build`, `review`, `architect`, `minimal`, and `strict-eng`. Bundled modes: `succinct`, `first-principles`, `deep-build`, and `adversarial-review`.

`profile install` registers each mode in the pack, saves a profile with the pack name, and activates the profile unless you pass `--no-activate`.

Pull cloned modes and refresh pinned commits:

```bash
t3-modes update
t3-modes update succinct
```

`t3-modes update` runs `git pull --ff-only` for clones under `~/.t3/modes/sources/` and records the current commit for local modes. It does not touch uncommitted work in local mode checkouts.

## Add and manage modes

```bash
t3-modes add hayfever/succinct --priority 10 --stop-phrase "stop succinct mode" --stop-phrase "normal mode"
t3-modes add ./path/to/my-mode --priority 30

t3-modes list
t3-modes status
t3-modes on my-mode
t3-modes off my-mode
t3-modes toggle succinct
t3-modes off all
t3-modes remove my-mode
t3-modes doctor
```

Run `t3-modes install --replace-legacy` when older standalone mode hooks are still installed. It removes those hooks so each mode injects once.

## Named profiles

Save and switch mode stacks:

```bash
t3-modes profile save strategy succinct first-principles
t3-modes profile save build succinct deep-build
t3-modes profile save clean --empty
t3-modes profile list
t3-modes profile use build
```

## Per-project overrides

Place `.t3-modes.json` at a repository root to override global state only inside that project. The CLI and hooks resolve the nearest file from `cwd` upward to the `.git` root.

```bash
t3-modes init --profile build
t3-modes init --disable succinct
```

Example `.t3-modes.json`:

```json
{
  "profile": "build",
  "enable": ["adversarial-review"],
  "disable": ["succinct"]
}
```

Precedence, highest first: session pause or enable, project `.t3-modes.json`, global registry or profile.

## Cross-mode evals

The eval harness scores mode stacks for conflicts and rule regressions.

```bash
t3-modes eval succinct deep-build --runner mock
t3-modes eval succinct --against baseline --runner omp
t3-modes eval succinct --badge
t3-modes eval succinct --json
```

Runners are `mock`, `omp`, `claude`, `codex`, and `pi`. The `mock` runner works offline. The default output is a Markdown report. `--json` adds a `badge` object with `shieldsUrl`, `label`, `message`, and `color`. `--badge` prints a Markdown badge image. Reports save to `~/.t3/modes/evals/latest.json` unless you pass `--no-save`.

To enforce a compatibility threshold in CI, use the composite action at `.github/actions/check-compatibility`:

```yaml
- uses: hayfever/t3-modes/.github/actions/check-compatibility@main
  with:
    skill-path: SKILL.md
    against: hayfever/succinct
    runner: mock
    min-score: "0.8"
```

The action exposes `score` and `badge-url` outputs.

## MCP server

`t3-modes mcp` starts a stdio MCP server with JSON-RPC 2.0 and newline or `Content-Length` framing.

```json
{
  "mcpServers": {
    "t3-modes": {
      "command": "t3-modes",
      "args": ["mcp"]
    }
  }
}
```

Available tools: `modes_status`, `modes_toggle`, `modes_profile_list`, `modes_profile_use`, `modes_add`, and `modes_eval_summary`.

## Toggle from any chat

In any T3 Code thread:

```text
/modes status
/modes on all
/modes off succinct
/profile build
/modes profile list
$succinct on
pause succinct
```

## Upstream T3 Code RFC

`docs/rfc-t3code-native-modes.md` proposes a native mode HUD and toggle bar for T3 Code. The RFC covers the registry schema, precedence rules, provider bridge contract, and a small implementation footprint that reads the same registry and `.t3-modes.json` files.

## Test

```bash
python3 -m unittest discover -s tests -v
node --experimental-strip-types tests/test_extension.mjs
```

## Uninstall

```bash
t3-modes uninstall
```
