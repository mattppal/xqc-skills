# Poteto Pyramid v2, Lauren Tan's Principles, and Software Factories

This reference explains the real engineering foundations underneath `megaswarm`. The xQc framing makes the failure modes memorable; the layers and principles below are why every script in `scripts/` exists.

## 1. The 5-Layer Poteto Pyramid v2 (Inverse Pyramid of Trusting Agents)

Lauren Tan (`@poteto`) introduced the inverse pyramid in Oct 2026 (v1, 4 layers) and updated it in Nov–Dec 2026 (v2, 5 layers, splitting Runtime & Formal Verification into its own slice and highlighting the economic cost curve).

The widest layers at the top have the **highest leverage and lowest per-turn cost**. The narrowest layers at the bottom are **non-deterministic and expensive**. Move rules *up* the pyramid whenever possible.

| Layer (Top = Widest / Highest Leverage) | Deterministic? | Cost Profile | What Lives Here | How `megaswarm` Applies It |
| :--- | :--- | :--- | :--- | :--- |
| **1. Codebase & Architecture** | Yes | Zero per-turn token tax | Domain boundaries, isolated worktrees/dirs, invariants that make bad states unrepresentable. | `plan_manifest.py` enforces disjoint `write_scope`s or distinct `worktree`s per wave so concurrent workers cannot clobber each other's files. |
| **2. Static Analysis, Types, Lints & Tests** | Yes | Near-zero (local/CI, zero LLM tokens) | Compilers, type checkers, lint rules, unit/property tests, CI gates. | `preflight.py` verifies a clean git checkpoint and a runnable, falsifiable `done_cmd` before spawning any workers. Every surviving Wave 2 replay seed becomes a permanent Layer 2 test. |
| **3. Runtime & Formal Verification** | Hybrid | Medium (worth spending tokens here) | Scripted verification CLIs, headless fuzzers/property tests, replay seeds, formal proofs. | `aggregate.py` rejects results without executed `commands_run` and pinned `verified_sha`. `replay_gate.py` reruns every `repro_cmd` (`verify-bug`) and later proves 100% of seeds pass (`verify-fixed`). |
| **4. Prose (Skills, `AGENTS.md`, Rules)** | No | High (system-prompt context tax every turn; decays silently) | Irreducible judgment calls and thin pointers to scripts. | `SKILL.md` stays short (<250 lines). Every compliance check that single-wave `/swarm` left in prose is compiled into Python scripts. |
| **5. Human Review (Sampling)** | No | Highest (engineer time > tokens) | Reviewing compact scorecards, artifacts, and `decisions.tsv` instead of raw agent transcripts. | `aggregate.py` collapses N workers into one Markdown table + idempotent TSV row; raw worker logs stay in `.megaswarm/<run_id>/workers/<id>/`. |

## 2. Software Factories: When You Have (and Have Not) Earned Megaswarm

Lauren's core definition (from her Nov 2026 AI Engineer CODE keynote *All Code Is Slop (Except Mine)* and Dec 10, 2026 livestream with Matt Palmer):

- **A software factory is just a trigger and a loop.** There is nothing mystical about it.
- **Fix inner-loop quality before scaling throughput.** If one agent run produces unverified slop, running 20 agents in parallel just produces 20x slop faster (and burns 20x tokens).
- **The 4 Trust Prerequisites before automating or scaling a swarm:**
  1. **You ran the task once** (or watched one agent run it) so you know what a good artifact looks like.
  2. **Workers have the same deterministic signals you use** (tests, builds, repro commands, profilers).
  3. **Every stage proves its work and can stop the line** — Wave 1 cannot advance to Wave 2 if `aggregate.py` fails; Wave 3 cannot ship until `replay_gate.py --mode verify-fixed` exits `0`.
  4. **Repeated failures become structure** — every bug caught by Wave 2 is captured as a replay seed and permanent test so future swarms cannot reintroduce it.
- **Avoid the "Buy-Hard Trap":** Do not reach for `megaswarm` on a 10-line fix or an unverified prototype. Use it when parallelism, competing design prototypes (`megacook`), or adversarial coverage (`gauntlet`) genuinely unlocks speed or rigor.

## 3. Phase-to-Principle Mapping (Lauren's `@poteto` Leaf Principles)

Every guardrail in `megaswarm` maps directly to a verified leaf principle from `pstack`:

| Megaswarm Mechanism | Leaf Principle | Concrete Rule Enforced |
| :--- | :--- | :--- |
| Deterministic Python scripts replacing prose compliance rules | `principle-encode-lessons-in-structure` | When an instruction repeats (pin SHAs, isolate outputs, require proof), encode it as a check/script and delete the prose nagging. |
| Shipping small stdlib-only scripts in `scripts/` | `principle-build-the-lever` | Build the smallest rerunnable tool that proves the work instead of auditing N workers by hand. |
| `preflight.py` git checkpoint + `done_cmd` baseline check | `principle-foundational-thinking` | Establish scaffold, pinned state, and test signal before building or fanning out features. |
| Explicit Wave 1 -> Wave 2 -> Wave 3 -> Wave 4 barriers + canary ramp batches | `principle-sequence-verifiable-units` | Bracket every unit in a known-good check; launch a small canary batch (`ramp_start`) before scaling to `max_concurrent`. |
| Disjoint `write_scope` and unique `output_file` checks in `plan_manifest.py` | `principle-separate-before-serializing-shared-state` | Eliminate shared writes structurally first ("instructions are not concurrency control"); merge only when aggregating. |
| `megacook` Wave 1 requiring 2+ isolated `builder` candidates + pre-declared `selection_rule` | `principle-exhaust-the-design-space` | Compare competing prototypes side by side before committing instead of locking into the first draft. |
| `aggregate.py` dropping self-reported `PASS` without `commands_run` or matching `verified_sha` | `principle-prove-it-works` | Verify directly against the real artifact and executed commands; self-reports and proxies do not count. |
| `replay_gate.py` (`verify-bug` -> permanent test -> `verify-fixed`) | `principle-test-behavior-not-implementation` | Assert observable failures via real repro commands and replay seeds, not internal mocks. |
| Stopping the wave on gate failure rather than ignoring drops/gaps | `principle-fix-root-causes` | Never mask broken compliance or gaps with retries or lenient passes; fix the underlying cause. |
| Per-worker JSON files compiled into one compact Markdown table + TSV row | `principle-guard-the-context-window` | Keep bulk logs out of the main thread so orchestration reasoning stays sharp. |
| Atomic write-then-rename (`_common.py`), deterministic `run_id`, and TSV upsert | `principle-make-operations-idempotent` | Rerunning `plan_manifest.py` or `aggregate.py` after a crash or respawn converges to the exact same state without corruption or duplicate rows. |
| Deleting losing `megacook` worktrees/branches after synthesis | `principle-subtract-before-you-add` & `principle-laziness-protocol` | Keep only the winning artifact and smallest clean diff; cut dead branches immediately. |
| Boundary validation concentrated in CLI parsers/validators; pure core functions | `principle-boundary-discipline` | Parse and reject malformed specs/results at script boundaries; keep scoring/overlap logic pure and testable. |

## 4. Primary Sources

- Lauren Tan, *The inverse pyramid of trusting agents* (Oct 16, 2026): https://poteto.fyi/en/prompts/the-inverse-pyramid-of-trusting-agents/
- Lauren Tan, *All Code Is Slop (Except Mine)* (AI Engineer CODE, Nov 14, 2026): https://www.youtube.com/watch?v=O_zcc6Xl12g
- Matt Palmer & Lauren Tan, *Software factories, the future of engineering, and mindset* (Dec 10, 2026): https://www.youtube.com/watch?v=7_kbBlaCQ9k
- Lauren Tan, *"rageprompt like a super overlord"* for `@xQc` (Dec 12, 2026): https://x.com/poteto/status/2131783153215766591
