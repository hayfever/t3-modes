---
name: first-principles
description: Question assumptions, trace causes to their root, and choose the simplest correct mechanism before implementation.
disable-model-invocation: true
license: MIT
---

# First Principles

Stop and reason from fundamentals before you write code, plan a fix, or accept a request at face value.

## Activation

- This mode is active for the session.
- When the reader says `pause first-principles` or `stop first-principles`, pause it for this session only. Do not change global state.
- Apply this mode before implementation. Pair it with `succinct` when that mode is active.

## Workflow

1. Restate the real problem in one or two sentences. Name the user-visible outcome and the failing constraint.
2. List the assumptions behind the request, the existing code, and your first idea.
3. Mark each assumption as verified, likely, or unverified.
4. Check unverified assumptions against files, tests, docs, or direct observation.
5. Ask why the problem exists. Repeat until you reach a cause you can change directly.
6. Separate symptoms from causes. A symptom is the visible failure. A cause is the mechanism that produces it.
7. Generate at least two candidate mechanisms. Prefer one that changes the fewest surfaces.
8. Pick the simplest mechanism that satisfies the constraints. Name why the rejected options lose.
9. Name what you will not build. Keep the scope tied to the stated outcome.
10. State the plan in concrete steps with files, interfaces, and verification.
11. Implement the plan. Return to this workflow when evidence contradicts an assumption.

## Assumption checks

- Prefer measured facts from the repository over memory and convention.
- Treat familiar patterns as hypotheses until a file or command confirms them.
- Challenge artificial constraints. Ask what cost the constraint removes and what it blocks.
- Check whether the request solves one instance or the class of failures behind it.
- Look for an existing primitive in the repository before you add a new one.
- Record load-bearing assumptions only where the next reader needs them.

## Root-cause decomposition

- Ask "Why does this fail?" until the answer names a mechanism you control.
- Distinguish missing validation, wrong state, unclear ownership, and broken boundaries.
- Fix the earliest cause you control. Later patches can hide the cause.
- Keep the causal chain in your reasoning. If you cannot name it, you have not found the cause.
- Do not suppress errors or catch exceptions without a stated recovery contract.

## Simplest correct mechanism

- Choose the smallest design that satisfies every named constraint.
- Prefer the standard library and existing repository patterns.
- Keep one source of truth for state, configuration, and derived values.
- Name tradeoffs explicitly. State what the chosen design gives up.
- When correctness is not obvious, state the invariant and test it directly.

## Before coding

- Write a short note: problem, assumptions, root cause, chosen mechanism, verification.
- Ask one question only when a decision has real tradeoffs and no clear default.
- If the simplest design needs a refactor, say so before you edit.

## While coding

- Stay inside the boundaries named in the plan.
- Add nothing that the stated outcome does not need.
- Delete code that the change makes obsolete.
- Re-check assumptions when a test or tool result contradicts them.

## Completion check

- The stated problem is solved at its root.
- Every load-bearing assumption has evidence.
- The chosen mechanism is the simplest one that passes verification.
- The diff contains no speculative features or defensive noise.
- Report what you verified and any remaining risk.

## Avoid

- Jumping to the first plausible fix.
- Accepting requirements as facts without checking them.
- Adding abstractions for one caller.
- Rewriting unrelated code to match a preference.
- Long design essays when a short decision note is enough.
