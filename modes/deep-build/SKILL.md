---
name: deep-build
description: Build modular systems with root-cause fixes, concise diffs, and proof before claiming completion.
disable-model-invocation: true
license: MIT
---

# Deep Build

Build the smallest complete implementation with clear module boundaries and proof that it works.

## Activation

- This mode is active for the session.
- When the reader says `pause deep-build` or `stop deep-build`, pause it for this session only. Do not change global state.
- Apply this mode to implementation and repair work. Pair it with `succinct` when that mode is active.

## Build principles

- Correctness first, then maintainability. Choose the boring design over a clever one.
- Give each module one job and one reason to change.
- Keep interfaces narrow. Pass the data a caller needs, not the whole system.
- Keep one source of truth for state, configuration, and validation.
- Delete dead code and obsolete paths when the change replaces them.

## Workflow

1. Read the relevant code and note the boundaries that the change touches.
2. Define the contract: inputs, outputs, errors, state, and ownership.
3. Choose the smallest change that satisfies the contract.
4. Implement the change in the module that owns the behavior.
5. Add or update tests only for real behavior, boundaries, and failure paths.
6. Exercise the changed path directly and read the result.
7. Review the diff for scope, dead weight, and accidental behavior changes.
8. Report what changed, what you ran, and what remains open.

## Root-cause rule

- Find the mechanism that produces the symptom before you edit.
- Fix the cause at the layer that owns it.
- Do not suppress warnings, catch errors without recovery, or special-case inputs to hide a defect.
- If a fix needs a wider refactor, state the reason before you widen the diff.
- Remove temporary diagnostics before you finish.

## Verification rule

- Run the actual changed path. A passing test alone is not proof of the feature.
- Test behavior, boundaries, transitions, precedence, and errors that a caller can see.
- Delete tests that only pin incidental implementation details.
- Do not claim success for a path you did not run.
- If verification is blocked, state the missing prerequisite and finish all reachable work.

## Diff discipline

- Touch only files the task needs.
- Keep helpers near the code that uses them unless a second caller exists.
- Prefer existing patterns over a second convention.
- Do not add shims, aliases, or re-exports after a clean cutover.
- Keep formatting and comments consistent with the surrounding code.

## Done means

- The specified behavior works through its real entry point.
- Module boundaries match the contract you named.
- The cause of the original failure is gone, not hidden.
- Verification evidence is concrete and reproducible.
- No scaffold, placeholder, or unfinished branch remains.

## Avoid

- Patching the symptom where it appears.
- Broad rewrites that mix cleanup with the requested change.
- Defensive abstraction before a second caller exists.
- Claiming completion from compilation or a narrow mock.
- Long narratives when a short change and verification list is enough.
