# t3-modes

Composable, persistent runtime modes for [T3 Code](https://github.com/pingdotgg/t3code) and standalone coding agents.

Turn any `SKILL.md` (local path, GitHub `owner/repo`, or git URL) into an always-on, globally toggleable mode across Claude Code, Codex, Antigravity, OMP, and Pi with one shared hook process and one registry.

## Why this exists

Static config syncers (`rulesync`, `npx skills`) write files to disk. They do not manage live runtime ON/OFF state across multiple providers. `t3-modes` fills the runtime layer:

1. One shared registry (`~/.t3/modes/registry.json`) holds every mode and its global state.
2. One hook process runs per event for all active modes (no per-mode hook sprawl).
3. Toggling a mode from any T3 Code thread or terminal syncs to open threads on their next turn with zero duplicate prompt injection.
4. Prompt commands unwrap T3 Code's `<t3_code_instructions>...<user_request>...</user_request>` envelope automatically.

## Install

```bash
git clone https://github.com/hayfever/t3-modes
cd t3-modes
./bin/t3-modes install
```

Pass `--replace-legacy` if migrating from standalone `think-big` or `succinct` T3 hooks so no mode injects twice.

Wired providers:

| Provider | Config |
| --- | --- |
| Claude Code | `~/.claude/settings.json` (`SessionStart`, `UserPromptSubmit`) |
| Codex | `~/.codex/hooks.json` (`SessionStart`, `UserPromptSubmit`) |
| Antigravity | `~/.gemini/config/hooks.json` and T3 provider `config/hooks.json` (`SessionStart`, `PreInvocation`) |
| OMP (`omp acp`) | `~/.omp/agent/extensions/t3-modes.ts` |
| Pi | `~/.pi/agent/extensions/t3-modes.ts` |

## Add and manage modes

```bash
t3-modes add hayfever/succinct --priority 10 --stop-phrase "stop succinct mode" --stop-phrase "normal mode"
t3-modes add ~/Documents/think-big --priority 20 --stop-phrase "pause think-big" --stop-phrase "stop think-big"

t3-modes list
t3-modes status
t3-modes on think-big
t3-modes off think-big
t3-modes toggle succinct
t3-modes off all
t3-modes remove think-big
t3-modes doctor
```

## Named profiles

Save and switch mode stacks in one command:

```bash
t3-modes profile save strategy succinct think-big
t3-modes profile save build succinct
t3-modes profile save clean --empty
t3-modes profile list
t3-modes profile use build
```

## Per-project overrides (`.t3-modes.json`)

Place a `.t3-modes.json` at a repository root to override global modes only inside that project (resolved upward from `cwd` to `.git`):

```bash
t3-modes init --profile build
t3-modes init --disable think-big
```

Example `.t3-modes.json`:

```json
{
  "profile": "build",
  "enable": ["think-big"],
  "disable": ["succinct"]
}
```

Precedence (highest first): session pause/enable, project `.t3-modes.json`, global registry/profile.

## Toggle from any chat

In any T3 Code thread (any model, any provider):

```text
/modes status
/modes on all
/modes off think-big
/profile build
/modes profile list
/think-big off
$succinct on
pause think-big
stop succinct mode
```

## Test

```bash
python3 -m unittest discover -s tests -v
node --experimental-strip-types tests/test_extension.mjs
```

## Uninstall

```bash
t3-modes uninstall
```
