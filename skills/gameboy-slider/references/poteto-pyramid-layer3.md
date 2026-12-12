# Poteto Pyramid v2 Layer 3: Proxies vs Empirical Runtime Verification

Grounded in Lauren Tan's (`@poteto`) 5-layer Poteto Pyramid v2, presented in her November 14, 2026 AI Engineer CODE keynote *All Code Is Slop (Except Mine)* ([YouTube](https://www.youtube.com/watch?v=O_zcc6Xl12g)) and her December 10, 2026 livestream with Matt Palmer ([YouTube](https://www.youtube.com/watch?v=7_kbBlaCQ9k)), plus *The Complete Guide to pstack Pt. 1* ([poteto.fyi](https://poteto.fyi/en/articles/the-complete-guide-to-pstack-pt-1/)).

## Why Layer 3 Was Split Out in Poteto Pyramid v2

In v1 of *The inverse pyramid of trusting agents* (October 16, 2026, [poteto.fyi](https://poteto.fyi/en/prompts/the-inverse-pyramid-of-trusting-agents/)), static analysis and verification lived in a single slice. On the December 10, 2026 stream, Lauren explained that v1 "was missing one slice, which was verification," and promoted **Layer 3: Runtime and formal verification** into its own layer:

| Layer (Top = Highest Leverage) | Deterministic? | Cost per Turn | Role |
| :--- | :--- | :--- | :--- |
| **1. Codebase and architecture** | Yes | Zero tokens | Domain models, invariants, clean boundaries, making the easy path the right path. |
| **2. Static analysis, types, lints, and tests** | Yes | Near-zero (local/CI) | Compilers, type checkers, lints naming the fix, unit and property tests. |
| **3. Runtime and formal verification** *(added in v2)* | Hybrid | Medium (focused spend) | Scripted verification CLIs, real app/CLI smoke runs, artifact checks, VM fuzzing, Bombadil UI property testing, TLA+/Lean 4 proofs. |
| **4. Prose (rules, skills, `AGENTS.md`, comments)** | No | High | Irreducible judgment calls and thin pointers only; carries per-turn context tax and silent rot. |
| **5. Human review (sampling)** | No | Highest | Spot-checking diffs and verification receipts; fixing the environment when defects escape. |

Lauren has called a high-quality verification skill *"the most critical skill to have in your toolbox"* and noted that most of her productive token spend goes to verification. Layers 1 and 2 stop classes of bugs cheaply at rest; Layer 3 proves the real running system exhibits the user-visible behavior you asked for.

## Proxies vs Empirical Runtime Verification

Agents default to the cheapest check that looks green. Without a mechanical gate, they substitute Layer 2 proxies or Layer 4 prose assurances for Layer 3 runtime evidence.

| Proxy (Do Not Treat as Runtime Proof) | Why It Fails in Practice | Empirical Layer 3 Equivalent |
| :--- | :--- | :--- |
| `tsc --noEmit`, `mypy`, `pyright`, `cargo check`, `py_compile` | Proves syntax and types align, not that audio muted, HTTP returned 200, or state persisted. | Boot the real binary, CLI, or service and assert its exit code and observable outputs. |
| `ruff`, `eslint`, `biome`, `prettier`, `flake8`, `shellcheck` | Checks style and static patterns only; broken runtime logic passes cleanly. | Run the real code path end-to-end with positive and negative behavioral assertions. |
| File existence (`test -f`) or modified timestamps (`stat`, mtime) | Proves a file was touched, not that its contents match the contract or that it came from `HEAD`. | Hash the artifact (SHA-256) and assert exact content or JSON equality. |
| Mock-heavy unit tests pinned to private helpers | Pass even when wiring, config parsing, or real I/O is completely broken. | Test public interfaces and observable state changes (`principle-test-behavior-not-implementation`). |
| Receipt from an earlier commit or dirty worktree | An edit made 10 seconds after the green run can break everything silently. | Bind the receipt to exact git `HEAD` SHA and clean worktree status; fail `check` on drift. |
| Single warm timing sample ("2x faster!") | Warm caches, fast error paths, or dead code fake speedups. | Run `N` iterations, record `min`/`median`/`max`/`spread`, and verify real work executed (`principle-explain-the-number`). |
| Agent self-report ("fixed now", "should work") | Probabilistic prose with zero causal link to runtime state. | Machine-generated `receipt.json` validated by `scripts/verify_receipt.py check`. |

## Software Factory Inner-Loop Prerequisite

In Matt Palmer's summary of Lauren's model, **"a factory is a trigger and a loop."** Lauren's hard rule for any automation is **fix quality before throughput**:

> "if your inner coding loop produces slop, then automating that loop just produces more slop."

Before wiring webhooks, crons, or parallel swarms (`megaswarm`), `pstack/docs/guide/07-overnight.md` requires four trust conditions:

1. You ran the task once by hand (or watched an agent do it) and know what good looks like.
2. The agent has the exact verification CLI, profiler, and signals you use.
3. Every stage proves its work empirically and can stop the line when checks fail.
4. Repeated failure modes from real runs are encoded into deterministic scripts, not longer prompts.

`gameboy-slider` directly satisfies conditions 2, 3, and 4 for the inner loop. A downstream pipeline or PR gate can run `verify_receipt.py check` to halt bad work automatically whenever an agent fails to prove runtime behavior at `HEAD`.

## The 5 `@poteto` Principles Behind `gameboy-slider`

1. **`principle-prove-it-works`:** Verify directly against the real artifact (run the feature, inspect the output, check the artifact hash), never a proxy or self-report. When a check disagrees with observed reality, suspect the check before trusting the model.
2. **`principle-test-behavior-not-implementation`:** Assert public observable behavior (exit codes, stdout, stderr, persisted files, JSON state). Good verification fails when user-visible behavior breaks and survives internal refactors.
3. **`principle-explain-the-number`:** Never report a bare timing or single fluke run as proof. Execute multiple runs (`--runs N`), record `min`, `median`, `max`, and `spread`, rule out fast error paths, and name the real limiter.
4. **`principle-build-the-lever`:** Build the smallest rerunnable deterministic script instead of checking outputs by hand or pasting terminal snippets into chat.
5. **`principle-encode-lessons-in-structure`:** On the second time you have to tell an agent "actually run it and check the output," stop adding prompt lines. Put a deterministic receipt gate in the repo so unverified claims fail non-zero.
