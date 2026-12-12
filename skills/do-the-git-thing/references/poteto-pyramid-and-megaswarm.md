# Poteto Pyramid v2 (Layers 1-2), Principles, and Megaswarm Prerequisites

This reference maps `do-the-git-thing` to Lauren Tan's (`@poteto`) 5-layer Poteto Pyramid v2, her `pstack` engineering principles, and why git worktree fencing plus atomic checkpoints must exist before scaling parallel workers in `megaswarm` or a software factory.

## 1. Where `do-the-git-thing` Sits on the Poteto Pyramid v2

In Lauren Tan's Poteto Pyramid v2 (Nov-Dec 2026), the widest, highest-leverage, lowest-cost layers sit at the top: **Layer 1 (Codebase and Architecture)** and **Layer 2 (Static Analysis, Types, Lints, and Tests)**. Both layers are 100% deterministic and cost zero per-turn model tokens. Layer 4 (Prose in `AGENTS.md`, rules, and skills) is non-deterministic and expensive because it consumes context on every turn and still fails under parallel load.

| Poteto Pyramid v2 Layer | Deterministic? | Token Cost | What `do-the-git-thing` Encodes Here |
| :--- | :--- | :--- | :--- |
| **Layer 1: Codebase & Architecture** | Yes | Zero | Physical filesystem isolation per parallel actor using git branches and worktrees (`git worktree add`), plus SHA-pinned checkouts so two agents cannot write to the same working directory. |
| **Layer 2: Static Analysis, Types, Lints & Tests** | Yes | Near-zero | `scripts/checkpoint_guard.py`: deterministic preflight (cleanliness, staleness, shared dirty paths), pre-commit hazard refusal (empty files, conflict markers, empty commits), and non-destructive `git merge-tree --write-tree` conflict detection across branches. |
| **Layer 3: Runtime & Formal Verification** | Hybrid | Medium | Downstream consumer (`megaswarm` `aggregate.py` and `replay_gate.py`, or runtime test suites) proves behavior against the exact `checkpoint_sha` pinned at Layer 2. |
| **Layer 4: Prose (Skills, Rules)** | No | High | Kept thin (`SKILL.md` well under 250 lines). Every rule that would otherwise be repeated prose nagging lives in `scripts/checkpoint_guard.py`. |
| **Layer 5: Human Review (Sampling)** | No | Highest | Compact rollback tags (`checkpoint/<slug>-<short-sha>`) and exact conflicting file lists let a reviewer sample outcomes or revert a bad wave in one command. |

## 2. Lauren's Five Core Principles Grounding This Skill

1. **`principle-separate-before-serializing-shared-state` (Layer 1 Parallelism)**
   - Core rule: "Instructions are not concurrency control." Give concurrent actors separate branches and worktrees first, and merge only at explicit integration boundaries.
   - Structural enforcement: `preflight` inspects every active `git worktree list` entry and exits `1` whenever two worktrees hold uncommitted edits to the same relative file path.

2. **`principle-foundational-thinking` (Layer 1 Scaffold)**
   - Core rule: Establish isolated state, clean baselines, and verification scaffolds before building features or fanning out workers.
   - Structural enforcement: `preflight` refuses to pass on an uncheckpointed dirty tree (unless `--allow-dirty` is explicitly passed) or an unborn repository with no initial commit, and pins the exact 40-character `HEAD` SHA.

3. **`principle-sequence-verifiable-units` (Layer 2 Unit Bracketing)**
   - Core rule: Bracket every small unit of work: known-good state -> one change -> check -> checkpoint -> next unit. Never stack ten unverified edits on top of a dirty tree.
   - Structural enforcement: `checkpoint` seals each completed slice into an atomic commit and tag only after verifying non-empty diff, non-empty files, and zero conflict markers.

4. **`principle-make-operations-idempotent` (Layer 1-2 Recovery)**
   - Core rule: Operations should converge cleanly from current state and remain safe to rerun after crashes or retries without leaving half-written state.
   - Structural enforcement: `conflict-check` uses `git merge-tree --write-tree` (pure object-store dry run) so checking 2 or 10 branches never mutates the working tree or index; `checkpoint` refuses to overwrite an existing `--tag` and validates every hazard before running `git add` or `git commit`.

5. **`principle-encode-lessons-in-structure` (Layer 4 -> Layers 1-2 Elevator)**
   - Core rule: On the second time writing an instruction ("remember to check git status", "don't commit conflict markers", "make sure your branch is up to date"), encode it as a deterministic check and delete the prose.
   - Structural enforcement: All three failure modes are compiled into `scripts/checkpoint_guard.py` with strict exit codes (`0` pass, `1` guard tripped, `2` usage/environment error) and zero quiet fallbacks.

## 3. Why Worktree Fencing + Atomic Checkpoints Are Prerequisite to `megaswarm` and Software Factories

Lauren Tan's software-factory rule states: **"A factory is a trigger and a loop,"** and automating an unreliable inner loop only produces bad output faster. Before running `megaswarm` (`coverage`, `megacook`, or `gauntlet` modes) or any automated coding trigger:

- **`megaswarm`'s `preflight.py` depends on a clean git checkpoint:** `plan_manifest.py` pins `base_sha` across every worker brief, and `aggregate.py` mechanically drops any worker whose `verified_sha` does not match `base_sha`. Running `do-the-git-thing` `preflight` and `checkpoint` produces that exact pinned SHA and verifies no worktree is silently behind `base_sha`.
- **`megacook` parallel builders need fenced worktrees and safe integration:** Wave 1 builders compete on one brief in separate worktrees. `preflight` catches stale checkouts and shared dirty paths mid-run; `conflict-check` proves which candidate branches integrate cleanly against `main` (and against each other) before touching the main checkout.
- **Stop-the-line rollback for overnight automations:** One of the four trust prerequisites in `pstack/docs/guide/07-overnight.md` is that every stage proves its work and can stop the line cleanly. Atomic tagged checkpoints (`checkpoint/<slug>-<short-sha>`) give both humans and automated pipelines a single deterministic commit to revert to when a downstream wave fails verification.
