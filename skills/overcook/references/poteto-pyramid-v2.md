# The Poteto Pyramid v2 & Software Factories

Grounded in Lauren Tan's (`@poteto`) *Inverse Pyramid of Trusting Agents* (Oct 2026 v1 -> Nov 14, 2026 AI Engineer CODE v2 -> Dec 10, 2026 livestream with Matt Palmer) and her `pstack` engineering principles.

## The 5-Layer Poteto Pyramid v2

The pyramid is **inverted**: put the widest investment at the top (Layers 1-3, deterministic and cheap per turn) and the smallest possible surface at the bottom (Layers 4-5, non-deterministic and expensive).

| Layer (Top = Highest Leverage) | Deterministic? | Cost per Turn | What Belongs Here | Why It Beats Lower Layers |
| :--- | :--- | :--- | :--- | :--- |
| **1. Codebase & Architecture** | Yes | Zero tokens | Clean domain models, invariants, clear boundaries, small direct modules, removing footguns. | Agents imitate existing code and take the shortest path. Make the easy path the right path once. |
| **2. Static Analysis, Types, Lints & Tests** | Yes | Near-zero (local/CI) | Strict types making illegal states unrepresentable, lint rules whose errors name the fix, behavioral unit/property tests, CI gates. | Enforces rules on every commit for every human and agent with zero prompt tax. |
| **3. Runtime & Formal Verification** *(split out in v2)* | Hybrid | Medium (focused spend) | Scripted verification CLIs, real app/smoke harnesses, property fuzzers, replay seeds, formal invariant checks. | Proves the real artifact works end-to-end instead of trusting "it compiles" or agent self-reports. |
| **4. Prose (Rules, Skills, `AGENTS.md`, Comments)** | No | **High** ("hella expensive") | Only irreducible judgment calls and thin pointers to tools. | Concatenates into system prompts every turn, rots silently when code moves, and requires re-testing on every model upgrade. |
| **5. Human Review (Sampling)** | No | **Highest** (human time) | Spot-checking diffs and verification artifacts; fixing the environment when defects slip through. | Does not scale to line-by-line policing of every agent output. |

### Prose-Tax Economics

Lifting a rule up the pyramid (Layer 4 -> Layers 1-2) is not an enterprise luxury. It is how you **save tokens, context budget, and money**. Every rule stuck in `AGENTS.md` or `.cursor/rules` is paid for on turn 1 of every session and still relies on probabilistic compliance. Moving that rule into a linter, type, or test eliminates per-turn prompt tax and enforces it mechanically.

### The Elevator Rule (`Encode Lessons in Structure`)

1. The first time you correct a recurring mistake, a short note is acceptable if you are still learning the pattern.
2. **The second time you write the same instruction**, stop adding prose. Encode the rule as a type, lint check, runtime validator, or test script.
3. **Delete the prose.** If a structural check enforces the rule, keeping the prose instruction only adds context tax and drift.

Use `scripts/prose_tax.py` to measure your current Layer 4 surface and spot rules ready for the elevator.

---

## Software Factories & The "Buy-Hard" Trap

### What a Software Factory Actually Is

Strip away the hype: **a software factory is a trigger and a loop** (a webhook, alert, schedule, or ticket trigger launching a verified agent loop).

### Fix Quality Before Throughput

Automating a low-trust inner loop does not fix quality. It multiplies slop:

> "If your inner coding loop produces slop, then automating that loop just produces more slop... Why would you want to automate that?" — Lauren Tan (AI Engineer CODE, Nov 2026; Dec 10, 2026 livestream)

### The "Buy-Hard" Trap

Building multi-agent routers, auto-PR crons, and orchestration frameworks before your core product and inner verification loop work is like a beginner tennis player buying a $5,000 racket. Before throughput is your proven bottleneck, **mute the phrase "software factory"** and make one manual/single-agent loop produce clean, verified changes every time.

### The 4 Trust Prerequisites Before Automating

Before wiring any trigger into an automated agent loop (verified by `scripts/factory_readiness.py`):

1. **Done by hand first:** You have run the task yourself or watched an agent run it so you know what a good output looks like.
2. **Same tools and signals:** The agent has direct access to the exact test, lint, typecheck, and verification commands you rely on.
3. **Every stage can stop the line:** Triage, reproduction, fix, and verification each produce concrete evidence and halt bad work early rather than masking errors with fallbacks.
4. **Failures become structure:** Repeated failure modes from real transcripts have been converted into deterministic Layer 1-3 checks, not longer prompt paragraphs.

---

## Core `@poteto` Principles Used by `overcook`

- **Laziness Protocol:** Consolidate decisions into one source of truth; ship the smallest diff that solves the problem.
- **Subtract Before You Add:** Remove dead code, redundant validators, and bloated prose before constructing anything new.
- **Minimize Reader Load:** Collapse single-caller wrappers and single-implementation adapters; shrink mutable state scope; pass the 30-second trace test.
- **Redesign from First Principles:** Integrate new requirements as if foundational from day one instead of bolting on special cases.
- **Attack the Premise:** After 2+ failed fixes share a premise, write the premise in one sentence and test it directly before writing another fix.
- **Boundary Discipline:** Validate and parse at system boundaries; trust internal types; keep core logic pure.
- **Fix Root Causes:** Reproduce first, trace to the first wrong decision, and never mask broken state with quiet fallbacks or swallowed errors.
- **Build the Lever:** For non-trivial checks or workflows, build the smallest rerunnable script instead of doing it by hand or building a framework.
- **Encode Lessons in Structure:** On the second time writing an instruction, replace the prose with a lint, type, runtime check, or script.
- **Prove It Works:** Verify directly against the real artifact (tests, diff, runtime output), never proxies or self-reports.
- **Sequence Work into Verifiable Units:** Bracket each small change with a real check; land deletions before reshapes.
