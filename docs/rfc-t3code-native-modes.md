# RFC: Native mode HUD and toggle bar for T3 Code

| Field | Value |
| --- | --- |
| Status | Draft |
| Target repository | `pingdotgg/t3code` |
| References | Discussion #31472, PR #33606, Issue #376 |
| Related tool | `t3-modes` |

## Summary

Add a native mode HUD and toggle bar to T3 Code. The feature reads and writes
`~/.t3/modes/registry.json` and the optional per-workspace `.t3-modes.json`.
It needs no plugin SDK and runs no third-party code in the T3 Code server
process.

## Context

Issue #376 requested local lifecycle hooks and notification integration for
external tools such as `peon-ping`. It was closed.

Discussion #31472 explored a full plugin and extension SDK. PR #33606
implemented that direction and was closed unmerged after work stalled on UI
and security scope.

The SDK design needed about 16k lines of UI and security work. A general
plugin host needs sandboxing, permission prompts, process isolation, and a
stable extension API. Those costs dwarf the requested feature: show active
modes and let the user toggle them.

The `t3-modes` CLI and provider hooks already define shared state:

- `~/.t3/modes/registry.json` holds installed modes, global on/off state, and
  named profiles.
- `.t3-modes.json` in a workspace overrides global state for that project.
- Hook wrappers for Claude Code, Codex, Antigravity, OMP, and Pi read the same
  files and inject active mode text into each turn.

T3 Code can read and write this state directly. A small native module covers
the visible workflow and keeps every provider in sync.

## Proposal

Add three pieces to T3 Code:

1. A registry reader and writer in the main process.
2. Two IPC operations that read effective state and change one mode.
3. A mode HUD and toggle bar in the composer.

The HUD shows one pill per registered mode. Each pill shows the effective state
for the current workspace. Clicking a pill toggles the global state, clears
`activeProfile`, and writes the registry atomically. A small menu exposes
saved profiles.

The native path does not spawn hooks, load extensions, or install packages. It
parses JSON as data and emits prompt text through the existing provider
adapter.

## Registry schema

Path: `~/.t3/modes/registry.json` (override with `T3_MODES_HOME`).

```json
{
  "version": 1,
  "activeProfile": "build",
  "profiles": {
    "build": ["succinct"],
    "review": ["succinct", "reviewer"]
  },
  "modes": {
    "succinct": {
      "name": "succinct",
      "source": "/path/to/succinct",
      "skillPath": "/path/to/succinct/SKILL.md",
      "enabled": true,
      "priority": 10,
      "stopPhrases": ["stop succinct mode", "normal mode"],
      "addedAt": "2026-01-01T00:00:00+00:00"
    }
  }
}
```

| Field | Type | Rule |
| --- | --- | --- |
| `version` | number | Registry format version. Current value is `1`. |
| `activeProfile` | string or null | Last profile activated by the CLI. `enabled` flags hold the applied state. |
| `profiles` | object | Profile name to ordered list of mode names. |
| `modes` | object | Mode name to mode entry. Name keys are normalized to lowercase. |
| `modes.<name>.name` | string | Mode identifier. |
| `modes.<name>.source` | string | Local directory or clone root for the mode. |
| `modes.<name>.skillPath` | string | Path to the mode `SKILL.md` file. |
| `modes.<name>.enabled` | boolean | Global enabled state. Manual toggles set this field. |
| `modes.<name>.priority` | number | Injection order. Lower values inject first. |
| `modes.<name>.stopPhrases` | string array | Session-only phrases that pause the mode. |
| `modes.<name>.addedAt` | string | ISO 8601 registration timestamp. |

T3 Code MUST preserve unknown fields and arrays when it writes this file.
Writes MUST use a temporary file in the same directory and `rename` for
atomic replacement. Writes MUST end with a newline and use two-space
indentation.

## Per-workspace overrides

Path: nearest `.t3-modes.json` found from the workspace directory upward. The
search stops at the repository root (`.git`) or the user home directory.

```json
{
  "profile": "build",
  "modes": {
    "succinct": true,
    "reviewer": false
  },
  "enable": ["reviewer"],
  "disable": ["succinct"]
}
```

Every field is optional. T3 Code applies project fields in this order:

1. `profile`: set the effective state for every registered mode from the named
   profile list. Unknown profiles are ignored.
2. `modes`: apply explicit boolean values.
3. `enable`: set listed modes to true.
4. `disable`: set listed modes to false.

Unknown mode names are ignored. If a mode appears in both `enable` and
`disable`, `disable` wins.

## Precedence rules

Effective state order, highest priority first: `session > project > global`.

1. **Session.** A pause or enable command applies to one T3 Code conversation
   only. Session state lives in memory, does not write the registry, and ends
   with the conversation. It overrides project and global state.
2. **Project.** The nearest `.t3-modes.json` overrides global state for each
   workspace. The override recomputes when the file or workspace changes.
3. **Global.** `modes.<name>.enabled` in the registry is the base state.
   `activeProfile` records the last profile name. It does not override
   `enabled` at read time because profile activation updates each `enabled`
   flag.

A toggle in the HUD changes global state and clears `activeProfile`. If a
project override pins that mode, the HUD shows the project state and a
`project` marker. The toggle still writes the global registry, and the
project override keeps the effective state for this workspace.

## Provider bridge contract

All providers consume one contract. T3 Code uses it natively; external
providers use their existing hook wrappers.

Prompt injection format:

- Active mode block header: `T3 MODE ACTIVE: <name>`.
- Active mode body: contents of `skillPath` with YAML frontmatter removed.
- Active blocks follow ascending `priority`, then mode name.
- Disable line for a mode already injected in the conversation:
  `T3 MODE OFF: <name>. Ignore the \`<name>\` rules injected earlier in this conversation and stop applying them.`

Delta rule: inject an active block once per conversation. Re-inject after a
pause or compaction only when the provider reports a fresh session. Emit the
disable line once when a mode that was injected becomes disabled. Never inject
a mode twice in the same conversation.

Hook stdin contract for external providers: one JSON object with `session_id`
or `conversationId`, `cwd` or `workspacePaths`, and `prompt` or
`lastUserInput`. The event name is the hook argument after `hook`.

Hook stdout contract:

- Claude Code, Codex, OMP, and Pi: plain text, or empty output.
- Antigravity: JSON `{"injectSteps":[{"systemMessage":{"systemMessage":"<text>"}}]}`.
  Use `{}` when there is no text.

Every hook exits 0 and fails open. A missing registry, invalid JSON, or
missing `SKILL.md` produces no injection and no provider error.

## Minimal implementation footprint

| Area | Size | Work |
| --- | --- | --- |
| `src/main/modes/registry.ts` | about 100 lines | Path resolution, schema check, atomic read and write, precedence resolver |
| IPC handlers | about 20 lines | `modes:read`, `modes:toggle`, `modes:set-profile` |
| Renderer HUD | about 80 lines | Mode pills, toggle click handler, profile menu, override marker |
| Refresh hook | about 10 lines | Re-read state on window focus or file watch event |

No plugin manifest, no extension loader, no sandbox, no capability system, and
no child process. The complete feature stays near 210 lines.

## Security and failure behavior

- Treat every file as untrusted data. Validate types and ignore unknown or
  malformed fields.
- Read `SKILL.md` as UTF-8 text only. Reject files above 64 KiB and non-regular
  files. Never execute scripts or commands from a mode, profile, or registry.
- Never run `evals/checks.json` rules from T3 Code. Evaluation stays in the
  CLI.
- Invalid or missing JSON yields a mode list from the next valid layer. A
  corrupt registry produces no active modes and no crash.
- A manual toggle changes only `enabled` and `activeProfile`. It leaves
  `modes`, `profiles`, and unknown fields intact.
- Show `source` and `skillPath` only in a tooltip or details panel. Do not add
  links or actions that open or run them automatically.

## Acceptance criteria

1. Toggling a mode in T3 Code updates `registry.json` atomically and clears
   `activeProfile`.
2. A Claude Code or Codex hook run after the toggle reads the new state on its
   next event.
3. A project `.t3-modes.json` changes the HUD state for that workspace and
   leaves the global registry unchanged.
4. A session pause removes the mode from prompts for that conversation only.
5. A missing file, invalid JSON, or unreadable `SKILL.md` fails open with no
   provider error.
6. Windows, macOS, and Linux path resolution uses `os.homedir()` and
   `path.join()`.

## Alternatives considered

**Full plugin SDK (PR #33606).** Closed. The scope needs sandboxing and
permission UI that this feature does not need.

**Shell out to `t3-modes` from T3 Code.** Adds process startup cost, PATH and
Windows shim problems, and couples T3 Code to a separate package. Direct JSON
access gives the same state with fewer failure modes.

**Read-only status display.** Half the workflow. A user still needs a terminal
to toggle a mode. Atomic JSON writes cost about 15 lines and complete the loop.

## Out of scope

Installation of new modes, GitHub fetching, profile editing, evaluation, hook
execution inside T3 Code, and any third-party UI extension API.
