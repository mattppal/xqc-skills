---
name: megaswarm
description: Multi-wave parallel agent orchestration with deterministic guardrails (trust preflight, disjoint write scopes, bounded concurrency with gradual ramp, SHA/evidence aggregation, and rerun-verified replay gates). Uses xQc's Dec 2026 "mega swarm" stream moments as the hook to teach and enforce Lauren Tan's (@poteto) principles, the 5-layer Poteto Pyramid v2, and software factories. Use whenever the user asks to megaswarm, megacook, run a multi-wave swarm, parallelize a bakeoff plus adversarial gauntlet, scale agent fan-out without breaking the repo or machine, or upgrade single-wave swarm execution with structural checks.
compatibility: Requires Python 3.10+ (stdlib only) and git.
---

# Megaswarm

> `"75 existing guard files, 53 agents working. This is good."`
> 16 seconds later: `"My computer actually blew up by the way. My USBs are just starting to come back in... Let's only keep it max at four instances total at a time... open things kind of more gradual instead of abruptly."`
> — xQc, Twitch VOD `2956082200` (Dec 11, 2026, `01:54:30` -> `01:59:58`)

xQc tried to brute-force a Roblox game live with 53 parallel agents, crashed his $10K PC, and derived three real distributed-systems laws in real time: **bounded concurrency**, **gradual backpressure**, and **isolated workspaces** (`"all doing their own tests in their own instance"`).

**xQc is the hook. The Poteto Pyramid is the payload.** Every guardrail in this skill encodes Lauren Tan's (`@poteto`) engineering principles and the **5-layer Poteto Pyramid v2** directly into executable Python scripts (`principle-encode-lessons-in-structure`, `principle-build-the-lever`) instead of relying on prompt prose alone.

## Why Megaswarm Beats Single-Wave Swarm

Single-wave `/swarm` fans out once and checks compliance in prose. Megaswarm turns fan-out into a **disciplined multi-wave software factory** ("a trigger and a loop" earned only after the inner loop is verified):

| Layer (Poteto Pyramid v2) | What Megaswarm Encodes Here | Enforcer |
| :--- | :--- | :--- |
| **L1. Codebase & Architecture** | Disjoint write scopes or isolated worktrees per worker (`principle-separate-before-serializing-shared-state`) | `scripts/plan_manifest.py` |
| **L2. Static Analysis, Types, Lints & Tests** | Pinned git checkpoint + falsifiable `done_cmd` before spawning (`principle-foundational-thinking`, `principle-sequence-verifiable-units`) | `scripts/preflight.py` |
| **L3. Runtime & Formal Verification** | SHA/method/command-evidence gate + rerun-verified repro seeds (`principle-prove-it-works`, `principle-test-behavior-not-implementation`) | `scripts/aggregate.py`, `scripts/replay_gate.py` |
| **L4. Prose (Skills, Rules)** | Thin wave recipe only; zero compliance checks left to hope (`principle-encode-lessons-in-structure`, `principle-guard-the-context-window`) | This file (<250 lines) |
| **L5. Human Review (Sampling)** | One compact Markdown scorecard + TSV audit trail, never raw worker dumps (`principle-guard-the-context-window`) | `scripts/aggregate.py` |

Read `references/poteto-pyramid-and-principles.md` for the full mapping to Lauren's principles and software-factory prerequisites. Read `references/xqc-stream-hooks.md` for verbatim VOD quotes and timestamps.

## Modes (Pick One at Frame)

Choose the orchestration shape before spawning a single worker:

1. **`coverage`** — Partition the repo or task list into disjoint slices, fan out with bounded concurrency, and fail on any missing slice (`GAP`) or non-compliant worker.
2. **`megacook`** — Multi-wave build, grief, synthesize, and lock (`principle-exhaust-the-design-space` + adversarial verification):
   - **Wave 1 (Cook):** 2+ isolated `builder` candidates in separate worktrees/branches on one brief, with a pre-declared `selection_rule` (`first_pass`, `rank_all`, `best_of`, or `synthesize_best`).
   - **Wave 2 (Grief):** Adversarial `breaker` workers with distinct seeds/personas try to break the leading candidate(s) and emit runnable `repro_cmd` + `seed` pairs.
   - **Wave 3 (Synthesize & Lock):** Run `replay_gate.py --mode verify-bug` to strip unproven claims, synthesize the winning approach, and convert every surviving replay seed into a permanent regression test.
   - **Wave 4 (Verify):** Run `replay_gate.py --mode verify-fixed` (100% of seeds must exit `0`) plus independent `verifier` check at the new SHA.
3. **`gauntlet`** — Pure adversarial stress/fuzz wave against a pinned SHA. Every worker gets a distinct `seed` or `persona` and must report *every* provable defect with a runnable `repro_cmd`.

## Workflow (4 Mandatory Gates)

Never skip a gate. If a script exits non-zero, stop and fix the root cause (`principle-fix-root-causes`) before advancing to the next wave.

### Gate 1: Trust Preflight (`"Do the Git Thing"` + Inner-Loop Check)

Lauren's software-factory rule: if your inner coding loop produces slop, automating it only produces more slop faster. Earn the swarm by proving the git checkpoint and done predicate first:

```bash
python3 skills/megaswarm/scripts/preflight.py \
  --repo . \
  --done-cmd "pytest -q" \
  --out .megaswarm/preflight.json
```

- Fails if the repo has no commit, has uncommitted drift (override only with `--allow-dirty`), or if `--done-cmd` is empty, a no-op (`true`, `:`, `exit 0`), missing (`126`/`127`), or fails baseline (use `--allow-baseline-fail` for red-to-green TDD swarms).
- Record `base_sha` from `preflight.json`. Every worker brief pins this exact SHA.

### Gate 2: Plan & Isolate (`"Max at Four Instances"` + Gradual Ramp)

Write a spec JSON (`mode`, `environment`, `base_sha`, `done_cmd`, optional `selection_rule`, `max_concurrent`, `ramp_start`, and `workers[]`) and run:

```bash
python3 skills/megaswarm/scripts/plan_manifest.py \
  --spec .megaswarm/spec.json \
  --state-root .megaswarm \
  --format markdown
```

What `plan_manifest.py` enforces mechanically:
- **Disjoint write scopes:** Rejects any two writers in the same wave whose `write_scope` paths/globs overlap (including parent/child directories) unless they run in distinct named `worktree`s. Rejects overlapping `output_file` paths across all workers.
- **Bounded concurrency:** Caps `max_concurrent` at `4` for `local` and `16` for `cloud` (default `4` local / `8` cloud). Exceeding the cap fails unless `--unhinged` is passed explicitly.
- **Gradual wave ramp:** Assigns `launch_batch` per wave starting with a canary batch (`ramp_start`, default `min(2, max_concurrent)`), then doubling up to `max_concurrent`. Launch batch 1 first; confirm clean artifacts before launching later batches.
- **Mode contracts:** `megacook` requires a pre-declared `selection_rule` and at least 2 `builder` workers; `gauntlet` requires distinct `seed`/`persona` per worker; `coverage` requires unique slices.
- **Idempotency (`principle-make-operations-idempotent`):** Derives deterministic `run_id` when omitted and atomically writes `.megaswarm/<run_id>/manifest.json` plus isolated per-worker output folders.

### Gate 3: Fan Out & Aggregate (No Self-Reported Passes)

Spawn each wave's workers batch-by-batch following `manifest.waves[].batches`. Prefer cloud VMs (`environment: "cloud"`) over local worktrees once concurrency exceeds 4. Every worker brief is standalone and instructs the worker to write JSON to its assigned `output_file`:

```json
{
  "worker_id": "car-guys",
  "status": "PASS",
  "verified_sha": "<pinned-sha>",
  "method": "pytest tests/test_cars.py (1 run)",
  "commands_run": [{"cmd": "pytest tests/test_cars.py", "exit_code": 0, "summary": "12 passed"}],
  "findings": [],
  "artifacts": [],
  "score": 95,
  "duration_sec": 34.2,
  "attempt": 1
}
```

Drain the wave, then run `aggregate.py` instead of pasting raw worker dumps into the main thread:

```bash
python3 skills/megaswarm/scripts/aggregate.py \
  --manifest .megaswarm/<run_id>/manifest.json \
  --wave 1 \
  --audit-tsv .megaswarm/decisions.tsv \
  --out-json .megaswarm/<run_id>/scorecard-w1.json
```

What `aggregate.py` enforces mechanically:
- **Zero-trust verification (`principle-prove-it-works`):** Drops any result missing `verified_sha`, mismatching `manifest.base_sha`, missing a required `method`, or claiming `PASS`/`ISSUES` with empty or failing `commands_run`.
- **Dropouts & gaps:** Missing or corrupt `result.json` -> `DROPOUT`. Non-compliant `attempt: 1` -> `RESPAWN_ONCE`; second miss (`attempt >= 2`) -> `RECORD_GAP`. Required gaps never count as `PASS`.
- **Context hygiene (`principle-guard-the-context-window`):** Prints one compact Markdown scorecard and idempotently upserts one row per `(run_id, wave)` in `decisions.tsv`.

### Gate 4: Replay Gate (Only Proven Findings Survive; All Seeds Must Pass)

In `gauntlet` or `megacook` Wave 2, rerun every reported defect against the real repo before trusting it:

```bash
python3 skills/megaswarm/scripts/replay_gate.py \
  --findings .megaswarm/<run_id>/scorecard-w2.json \
  --repo . \
  --mode verify-bug \
  --filter-only \
  --out .megaswarm/<run_id>/proven-bugs.json
```

- Strips any finding whose `repro_cmd` is missing, exits `0`, times out, or fails with `126`/`127`. Emits `replay_seeds[]` for every reproduced bug.
- Convert each seed into a permanent Layer 2 test (`principle-encode-lessons-in-structure`), apply fixes, then lock Wave 4 with `--mode verify-fixed`:

```bash
python3 skills/megaswarm/scripts/replay_gate.py \
  --findings .megaswarm/<run_id>/proven-bugs.json \
  --repo . \
  --mode verify-fixed
```

Wave 4 exits `0` **only when 100% of saved replay seeds now exit `0`**.

## Reporting & Cleanup

Report one consolidated summary to the user:
1. **Goal & mode** (`coverage`, `megacook`, or `gauntlet`), pinned SHA, and `selection_rule` (if used).
2. **Scorecard table** from `aggregate.py` (never paste raw worker transcripts).
3. **Proven findings & replay seeds** verified by `replay_gate.py`, plus every `GAP` or `DROPOUT`.
4. **Cleanup:** Remove losing `megacook` branches/worktrees (`principle-subtract-before-you-add`) and keep `.megaswarm/` out of git commits unless the run specifically audits decisions.
