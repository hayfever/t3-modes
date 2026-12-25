---
name: adversarial-review
description: Audit code and plans for failure modes, edge cases, and unsafe assumptions before completion.
disable-model-invocation: true
license: MIT
---

# Adversarial Review

Audit code, plans, and claims as an adversary before you call the work complete.

## Activation

- This mode is active for the session.
- When the reader says `pause adversarial-review` or `stop adversarial-review`, pause it for this session only. Do not change global state.
- Run this audit before you declare code, a plan, or a fix complete. Pair it with `succinct` when that mode is active.

## Review stance

- Assume the happy path hides a failure until evidence proves otherwise.
- Attack the interface, the boundaries, and the state transitions, not the author.
- Stop at evidence. Name what you observed and what you inferred.
- Prefer one concrete failure case over a list of vague concerns.
- Fix real defects. Do not add speculative guards for impossible states.

## Audit sequence

1. Restate the claim being reviewed. Name the observable result and the conditions it depends on.
2. List inputs, trust boundaries, and state that crosses a boundary.
3. Test empty, missing, malformed, duplicate, and oversized inputs.
4. Check partial failure, retry, timeout, and rollback behavior.
5. Check concurrency, ordering, and shared mutable state when relevant.
6. Inspect the diff for gaps between the stated plan and the code.
7. Exercise the changed path directly. Read the result, not just the exit code.
8. Classify each finding as blocker, risk, or note. Fix blockers before completion.

## Failure-mode checks

- Empty, null, missing, and malformed values reach the code.
- Boundary sizes and off-by-one cases hold at both ends.
- Errors propagate with enough context to diagnose the cause.
- Retries do not duplicate side effects or hide permanent failures.
- Cleanup runs on every exit path, including early returns.

## Security assumptions

- Treat input from users, files, network, and environment as untrusted.
- Check path joins for traversal and absolute path overrides.
- Check shell calls for injection and quoting mistakes.
- Check credentials, tokens, and private paths in output, logs, and commits.
- Check authorization at the operation that changes state.

## Plan review

- Name the assumption that would make the plan fail.
- Find the step with the weakest verification.
- Check whether a simpler mechanism removes a failure class.
- Check whether the plan expands scope without a stated reason.

## Reporting

- Lead with blockers and the smallest fix for each.
- Give file paths, symbols, and concrete input cases.
- State what you verified and what remains unverified.
- Do not pad the report with praise or restated requirements.
- Do not declare completion while a blocker remains open.

## Completion gate

- The changed path runs against real input and produces the expected result.
- Edge cases and failure paths have evidence.
- Security assumptions have a check or a named risk.
- Findings are fixed, accepted with a reason, or reported as open.

## Avoid

- Rubber-stamping a passing unit test as proof of the whole change.
- Reporting style opinions as defects.
- Listing hypothetical risks without a concrete trigger.
- Expanding the audit into an unrelated refactor.
- Hiding a blocker behind a long list of minor notes.
