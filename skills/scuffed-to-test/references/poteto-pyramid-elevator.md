# Lifting Bugs Up the Poteto Pyramid v2

## Why Layer 2 Tests Make Software Factories Compound

In Lauren Tan's (`@poteto`) **5-layer Poteto Pyramid v2** (Oct 16, 2026 v1 -> Nov 14, 2026 AI Engineer CODE keynote *All Code Is Slop (Except Mine)* -> Dec 10, 2026 livestream with Matt Palmer), reliability comes from moving enforcement upward from expensive, non-deterministic layers into cheap, deterministic layers:

| Layer (Top = Highest Leverage) | Deterministic? | Cost per Turn | What Happens When a Bug Lives Here |
| :--- | :--- | :--- | :--- |
| **1. Codebase & Architecture** | Yes | $0 tokens | Illegal state is unrepresentable in the domain model; bug cannot be expressed. |
| **2. Static Analysis, Types, Lints & Tests** | Yes | ~$0 (local/CI) | **Target of `scuffed-to-test`.** Permanent property/regression test or lint fails every future PR that reintroduces the bug. |
| **3. Runtime & Formal Verification** | Hybrid | Medium | Finds live bugs (fuzzing, Bombadil, VM runs, smoke CLIs) and feeds replay seeds into Layer 2. |
| **4. Prose (`AGENTS.md`, `SKILL.md`, rules)** | No | High ("hella expensive") | Paid on turn 1 of every session, rots silently when code changes, and relies on model compliance. |
| **5. Human Review (Sampling)** | No | Highest | Reviewer catches the same bug manually over and over; does not scale across swarms. |

As Lauren stated at AI Engineer CODE (Nov 14, 2026):

> `"whenever you're correcting your agent, think about how you can make that a deterministic check instead of adding another line to your rules or your agents.md"`

### Compounding vs Regressing Software Factories

A software factory ("a trigger and a loop") runs agents continuously against a repository. Without Layer 2 ratchet gates, every parallel wave has a non-zero chance of breaking invariants solved last week, so throughput rises while net quality oscillates.

When every fixed bug becomes a proven red-to-green Layer 2 test:
1. **The ratchet only turns one way.** Once a bug is captured in CI, no future worker, model swap, or refactor can silently reintroduce it.
2. **Token cost goes down, not up.** Instead of growing `AGENTS.md` with 50 warnings that burn context on every turn, the test suite costs zero prompt tokens and runs deterministically.
3. **Human sampling stays cheap.** Reviewers inspect a JSON proof receipt (`scripts/regression_gate.py prove`) showing the test failed on the buggy commit and passed on the fix, instead of re-deriving whether a test is theater.

---

## The 5 `@poteto` Principles Behind `scuffed-to-test`

1. **`principle-encode-lessons-in-structure`:** On the second time writing an instruction, encode it as a test, lint, type, or script. Corollary: if a structural fix exists, delete the prose; the instruction is the symptom.
2. **`principle-fix-root-causes`:** Reproduce first, trace to the first wrong decision, and fix the pattern rather than masking impossible states with fallback guards, retries, or swallowed errors.
3. **`principle-test-behavior-not-implementation`:** Judge every regression test against two imagined edits: (a) break the behavior and confirm the test fails; (b) change the internals while preserving observable output and confirm the test still passes. `scripts/regression_gate.py prove` automates check (a) directly against the buggy baseline commit.
4. **`principle-prove-it-works`:** Verify against the real artifact, not proxies ("it compiles", self-reports, or mocked unit tests that already passed before the fix).
5. **`principle-build-the-lever`:** Ship a small, rerunnable gate script (`scripts/regression_gate.py`) that any contributor or CI workflow can execute identically.

---

## Choosing the Right Layer 2 Ratchet

When a scuffed bug is fixed, pick the highest-leverage deterministic check that fits:

| Bug Shape | Best Layer 2 Ratchet | Example |
| :--- | :--- | :--- |
| **Input-space / invariant bug** (parser edge case, loot dupe, state transition, permission check) | **Property test** looping over generated/seeded cases asserting the invariant holds for all inputs | Assert `muted=True` emits zero audio events across 200 randomized event sequences |
| **Single user-visible contract regression** (CLI exit code, API response shape, specific crash seed) | **Behavioral regression test** driving the public interface and asserting observable output/error type | Call the public CLI with the saved crash seed and assert clean structured output |
| **Code-pattern / API misuse** (banned helper, unsafe call, missing exhaustiveness, stale rule) | **Lint rule, compiler flag, or static check script** whose error message names the replacement | Custom lint rule or strict typecheck rejecting the footgun across the entire repo |
| **Irreducible human taste / product judgment** | Keep thin Layer 4 prose only if no deterministic check can express it | Design voice or subjective UX trade-offs |
