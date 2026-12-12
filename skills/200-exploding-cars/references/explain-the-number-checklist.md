# Explain the Number, `benchmark-checklist`, and Hillclimb Discipline

This reference distills Lauren Tan's (`@poteto`) performance verification workflow from `pstack` (`principle-explain-the-number`, `benchmark-checklist`, `playbooks/hillclimb.md`, `playbooks/perf-issue.md`, `principle-subtract-before-you-add`, `principle-laziness-protocol`, and `principle-encode-lessons-in-structure`) and explains how `scripts/hillclimb_bench.py` enforces it mechanically.

## Poteto Pyramid v2 Layer 3: Why Measured Verification Beats Prose

In Poteto Pyramid v2 (AI Engineer CODE, Nov 14, 2026; Dec 10, 2026 livestream with Matt Palmer), Lauren split **Layer 3: Runtime and Formal Verification** into its own tier above Layer 4 prose. Performance work fails catastrophically when left to Layer 4 ("optimize this loop, make it fast") because LLMs will:

- Claim speedups from reading code without running a benchmark.
- Report a single lucky run after a warm cache or OS page-cache hit.
- Optimize a fast error path or skipped no-op that exits early (`"it got 10x faster because it threw an exception on line 3"`).
- Add caching layers, abstractions, and dead branches that add complexity without moving the end-to-end bottleneck.

Moving the check into Layer 3 with a frozen deterministic harness (`scripts/hillclimb_bench.py`) eliminates guesswork: every hypothesis either beats the noise band while keeping correctness green, or gets reverted.

## `Explain the Number` (4 Non-Negotiable Rules)

Before running a benchmark and before reporting any speedup, regression, throughput, or latency number:

1. **Write the decision before you run.** State the claim you expect to make ("downtown frame rate hits >= 120 fps on 200 exploding cars"), the metric direction, and the noise floor. Stop when run-to-run spread is larger than the effect.
2. **Ask "why not double?"** Name the resource or code path that bounds the result from an actual profile or counter taken during a run (`py-spy`, `perf`, `node --cpu-prof`, `strace -c`, `pidstat`). Guessing from reading source code is not a limiter.
3. **Rule out everything else the number could be measuring.** Cold caches, fast error responses, skipped work, untuned defaults, background CPU noise, or a micro-helper that is 1% of end-to-end latency.
4. **Keep run count, spread, and limiter glued to the number.** Never publish a naked percentage like `"32% faster"` without `N` runs, median, IQR/range, and the named bottleneck.

## The 7 `benchmark-checklist` Questions

Vet the frozen harness before trusting baseline or candidate numbers:

| # | Question | Failure Mode It Catches | How `hillclimb_bench.py` / Workflow Enforces It |
| :--- | :--- | :--- | :--- |
| 1 | **Why not double?** | Optimizing the wrong bottleneck or saturating the load generator instead of the target. | Profile in a separate unmeasured run; bind the named limiter with `--limiter`. |
| 2 | **Was it tuned?** | Comparing a release/warm candidate against a debug/cold baseline (comparing configs, not implementations). | `compare` rejects mismatched `--cmd`, `--unit`, `--direction`, and `--metric-regex` (exit `2`). |
| 3 | **Did it break limits?** | Impossible speedups (removing 10% of runtime cannot yield >11% total speedup) caused by caches or bugs. | Check arithmetic against hardware bandwidth/CPU budget before accepting a win. |
| 4 | **Did it error?** | Fast rejections or silent failures looking like latency wins. | Every warmup and measured run must exit `0`; any non-zero exit or timeout halts with exit `2`. |
| 5 | **Does it reproduce?** | Single-run noise, cold-cache bias, or thermal/CPU drift masquerading as a speedup. | Discards `--warmup` runs; refuses `--runs < 3` by default; enforces `--max-spread` (`IQR / median`), non-overlapping IQRs, and `interleave` A/B alternation. |
| 6 | **Does it matter?** | Winning 50% on a micro-helper that is 0.5% of the user-facing path. | Freeze an end-to-end realistic stress workload (e.g. 200 exploding cars, realistic data size and concurrency). |
| 7 | **Did it even happen?** | Lazy generators, unawaited promises, or dead-code elimination timing work that never ran. | Pass `--work-regex` to assert positive work count (`> 0`) on stdout for every single run. |

## Software-Factory Perf Hillclimb Loop

A software factory is a trigger and a verified loop. An automated perf hillclimb only works when the inner measurement gate can stop bad patches mechanically:

1. **Ground and freeze:** Reproduce the symptom with a realistic workload. Confirm an easier workload separates cleanly from the stress case (sensitivity check). Freeze the harness command and record `baseline.json` at a clean git commit.
2. **Maintain `decision.tsv`:** Keep an untracked ledger outside the commit tree with one row per attempt (`id`, `hypothesis`, `change`, `before`, `after`, `delta`, `tests`, `verdict`, `limiter`).
3. **One hypothesis per iteration:** Ground each hypothesis in the profile and try the 7 performance mantras cheapest-first (don't do it -> don't do it again -> do it less -> do it later -> do it when they're not looking -> do it concurrently -> do it cheaper).
4. **Accept or revert cleanly:** Accept only when `compare` returns `IMPROVED` (non-overlapping IQRs, spread within `--max-spread`, effect clears noise floor) AND the regression test suite passes. Otherwise revert the diff completely.
5. **Push past the first plateau, then subtract:** After hitting the target, run a deletion pass (`principle-subtract-before-you-add`, `principle-laziness-protocol`) gated by `compare --hold --target <T>`. Delete dead paths, speculative caches, and indirection while proving the target number still holds.

## Verdicts and Exit Codes (`scripts/hillclimb_bench.py`)

| Subcommand | Verdict / Status | Exit Code | Meaning |
| :--- | :--- | :--- | :--- |
| `measure` | `OK` | `0` | All warmup and measured runs exited `0`, work verified, `IQR / median <= --max-spread`. |
| `measure` | `NOISY` | `1` | Measurement completed, but relative spread exceeded `--max-spread` (or `0` with `--warn-only`). |
| `compare` / `interleave` | `IMPROVED` (target met or unset) | `0` | Real gain cleared noise band (`not iqr_overlaps`, `gain > max(IQR)`, both sides within `--max-spread`) and met `--min-improvement-pct` / `--target`. |
| `compare` / `interleave` | `UNCHANGED` (`--hold` + target met) | `0` | Simplification/deletion pass held the number with clean spread and satisfied `--target`. |
| `compare` / `interleave` | `NOISY`, `REGRESSED`, `UNCHANGED` (climb mode), or target missed | `1` | Gate failed. Revert the candidate or stabilize the environment. |
| Any | Error | `2` | Invalid flags (`--runs < 3` without `--allow-low-n`), failed workload command, timeout, missing regex match, zero work count, or mismatched baseline/candidate workload or unit. |
