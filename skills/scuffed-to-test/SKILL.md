---
name: scuffed-to-test
description: Turn every scuffed bug fix and recurring agent slip into a verified permanent Layer 2 regression or property test instead of a Layer 4 prompt rule. Grounded in Lauren Tan's (@poteto) Dec 12 Rosetta Stone rule ("turn every scuffed bug into a permanent property test so the next swarm can never reintroduce it"), xQc's recurring stream regressions, and the 5-layer Poteto Pyramid v2. Enforces red-before-fix / green-after-fix proof via isolated temporary git worktrees (catching tautological theater tests) and audits PR diffs to block prose-only fixes in AGENTS.md, SKILL.md, or rules. Use whenever fixing a bug, converting a repeated agent failure into a permanent test or lint, auditing a PR for prose-only fixes, or proving a regression test actually fails on the buggy commit.
compatibility: Requires Python 3.10+ (stdlib only) and git.
---

# Scuffed-to-Test

> "turn every scuffed bug into a permanent property test so the next swarm can never reintroduce it"
> - Lauren Tan (`@poteto`), Dec 12, 2026 Rosetta Stone reply to `@xQc`

> "How could that be true if I asked you ten times and it's still not lowered? ... I heard the notification AND the boop later on, how does that make sense?"
> - xQc, Twitch VOD `2956082200` (Dec 11, 2026, `06:10:26` and `06:15:05`)

On stream, xQc watched AI agents claim a bug was muted ten times in a row while the notification and the boop kept firing live, watched long threads rot into "black mold" that broke solved behavior, and tried to fix regressions by appending `"make no mistake"` to prompts. Every engineering team hits the same trap when they patch a bug and add another bullet to `AGENTS.md` instead of locking the invariant in code.

**Software factories only compound when bugs stay dead.** Lifting a lesson from Layer 4 prose (`AGENTS.md`, `SKILL.md`, `.cursor/rules`) or Layer 5 human review up into a Layer 2 permanent test or lint removes per-turn token tax and guarantees no future swarm can reintroduce that bug.

## Grounding in `@poteto` Principles & Poteto Pyramid v2

| Principle | What It Demands Here | Enforced By |
| :--- | :--- | :--- |
| **`principle-encode-lessons-in-structure`** | Lift recurring bugs from Layer 4 prose up to Layer 2 tests/lints; delete the prose once enforced. | `scripts/regression_gate.py` (`audit-pr`) |
| **`principle-fix-root-causes`** | Reproduce first and fix the first wrong decision instead of hiding bugs behind guards or retries. | Step 1 + `prove` red baseline |
| **`principle-test-behavior-not-implementation`** | Assert observable user behavior through public interfaces so the test breaks when the bug returns and survives refactors. | Step 1 + tautology check |
| **`principle-prove-it-works`** | Prove the test fails on the buggy commit and passes on the fixed commit instead of trusting green runs. | `scripts/regression_gate.py` (`prove`) |
| **`principle-build-the-lever`** | Ship a rerunnable gate script and JSON proof receipt instead of one-off manual checks. | `scripts/regression_gate.py` |

Read `references/rosetta-stone-and-xqc-regressions.md` for Lauren's Dec 12 Rosetta Stone citations and verified xQc stream regression moments. Read `references/poteto-pyramid-elevator.md` for the Poteto Pyramid v2 elevator model and property-test vs lint selection guide.

## Workflow (4 Mandatory Steps)

### Step 1: Write a Behavioral or Property Regression Test First

Reproduce the failure at the root cause (`principle-fix-root-causes`) before polishing any fix:

1. Drive the public interface (CLI, API, pure function, or state transition) with concrete or generated inputs that trigger the scuffed behavior (`principle-test-behavior-not-implementation`).
2. Prefer a **property or invariant test** when a class of inputs can regress (e.g., muted mode never emits audio events across arbitrary notification payloads; inventory never duplicates across random action sequences).
3. Avoid mocking private helpers, asserting on data built inside the test, or swallowing exceptions with fallback guards.

### Step 2: Prove Red-Before-Fix and Green-After-Fix

A green test after a fix proves nothing if it also passed on the buggy code. Run `scripts/regression_gate.py` with `prove` to execute the new test(s) against `--base-ref` in an isolated temporary git worktree, then against `--head-ref`:

```bash
python3 skills/scuffed-to-test/scripts/regression_gate.py prove \
  --repo . \
  --base-ref HEAD~1 \
  --head-ref HEAD \
  --test-cmd "python3 -m unittest tests/test_notifications.py" \
  --test-paths tests/test_notifications.py \
  --out .scuffed-proof.json
```

What `prove` enforces mechanically:
- Checks out `--base-ref` into a temporary detached git worktree, overlays only `--test-paths` from `--head-ref`, and runs `--test-cmd`.
- Rejects tautological/theater tests (`REJECTED_TAUTOLOGICAL`, exit `1`) if the test already passes on `--base-ref`.
- Rejects broken fixes (`REJECTED_STILL_FAILING`, exit `1`) if the test still fails on `--head-ref`.
- Rejects missing commands (`126`/`127`) or timeouts (`REJECTED_CMD_ERROR`, exit `1`) so launch errors never masquerade as red tests.
- Tears down every temporary worktree in `try/finally` and writes a JSON receipt with SHAs, exit codes, durations, and output excerpts when `--out` is set.

### Step 3: Block Prose-Only "Fixes" on the PR Diff

Before opening or merging a PR, audit the branch diff so code fixes always ship with Layer 2 tests or lints and lessons do not stop at Layer 4 text:

```bash
python3 skills/scuffed-to-test/scripts/regression_gate.py audit-pr \
  --repo . \
  --base-ref main \
  --head-ref HEAD
```

What `audit-pr` enforces mechanically:
- Flags `PROSE_ONLY_FIX` (exit `1`) when a PR adds rules to `AGENTS.md`, `CLAUDE.md`, `SKILL.md`, or `.cursor/rules` with zero paired test or lint additions.
- Flags `CODE_WITHOUT_TEST` or `CODE_AND_PROSE_WITHOUT_TEST` (exit `1`) when production code changes without new or updated test/lint files (deleted tests do not count).
- Exits `0` (`CLEAN`) when code or rule changes are backed by active Layer 2 tests or lints, or when a PR purely subtracts stale prose.

### Step 4: Delete the Redundant Prose

Apply the corollary of `principle-encode-lessons-in-structure`: once the permanent test or lint enforces the invariant in CI, delete any duplicate prose rule from `AGENTS.md`, `SKILL.md`, or `.cursor/rules` that previously tried to remind agents not to repeat that bug.

## Exit Codes

Both subcommands follow strict exit semantics with zero quiet fallbacks:
- `0`: Regression proof is `PROVEN` or PR audit is `CLEAN`.
- `1`: Gate rejected (`REJECTED_TAUTOLOGICAL`, `REJECTED_STILL_FAILING`, `REJECTED_INVERTED`, `REJECTED_CMD_ERROR`, `PROSE_ONLY_FIX`, `CODE_WITHOUT_TEST`, `CODE_AND_PROSE_WITHOUT_TEST`).
- `2`: Invalid CLI inputs, non-git path, bad refs, identical base/head commits, no-op test command, or missing `--test-paths`.

## References

- `references/rosetta-stone-and-xqc-regressions.md`: Lauren Tan's Dec 12 Rosetta Stone post and verified xQc Dec 8-12, 2026 stream regression moments.
- `references/poteto-pyramid-elevator.md`: Poteto Pyramid v2 layer economics, software factory compounding reliability, and choosing between property tests, regression tests, and lint rules.
