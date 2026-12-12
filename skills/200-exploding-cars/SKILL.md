---
name: 200-exploding-cars
description: Benchmark-gated performance hillclimbing and subtraction-first optimization with statistical measurement, noise rejection, and profiler-backed limiters. Grounded in Lauren Tan's (@poteto) Dec 12 Rosetta Stone prompt ("spawn 200 exploding cars downtown, profile until it holds 120fps, then delete half the codebase without breaking anything"), xQc's Dec 2026 lag-machine and 52-cars crashouts, Poteto Pyramid v2 Layer 3 verification, Explain the Number, and benchmark-checklist. Use when optimizing latency, throughput, or frame rate against a concrete target, running a perf hillclimb loop, vetting speedup or regression claims against run-to-run noise, or deleting complexity while proving the performance number still holds.
compatibility: Requires Python 3.10+ (stdlib only) and git.
---

# 200 Exploding Cars

> "spawn 200 exploding cars downtown, profile until it holds 120fps, then delete half the codebase without breaking anything"
> - Lauren Tan (`@poteto`), Dec 12, 2026 ("rageprompt like a super overlord" for `@xQc`)

> "How many cars is he building? I asked you to do three. How many did you do? 50? 52?!"
> "My machine is on fire right now. LOD scaling whatever I don't even know... it's a lag machine, fix the lag machine."
> "I don't give a shit. The arena needs to be removed. It's making the server lag."
> - xQc, Dec 9-11, 2026 live Roblox coding streams

xQc hit two real performance laws live on stream: bloated, unprofiled features turn any system into a lag machine, and the fastest code is the code you delete. Lauren Tan's Rosetta Stone prompt turns that instinct into a disciplined software-factory perf hillclimb sitting on **Poteto Pyramid v2 Layer 3 (Runtime Verification)**.

**No single-run victory laps. No guessed bottlenecks. No unmeasured speedups.** This skill enforces `principle-explain-the-number`, `benchmark-checklist`, `principle-prove-it-works`, `principle-subtract-before-you-add`, `principle-laziness-protocol`, and `principle-encode-lessons-in-structure` via the zero-dependency script `scripts/hillclimb_bench.py`.

## Step 1: Freeze the Harness and Vet the Baseline

Before editing a line of application code, pick a realistic stress workload that reproduces the bottleneck (200 exploding cars downtown, not an empty map). Pre-register one metric, its direction (`lower` or `higher`), a target threshold, and a regression test command that must stay green (`principle-explain-the-number`).

Freeze the workload command and record a multi-run baseline bound to git `HEAD`:

```bash
python3 skills/200-exploding-cars/scripts/hillclimb_bench.py measure \
  --cmd "python3 bench_downtown.py --cars 200" \
  --metric-regex "fps=([0-9.]+)" \
  --work-regex "cars_simulated=([0-9]+)" \
  --metric-name downtown_fps \
  --unit fps \
  --direction higher \
  --warmup 2 \
  --runs 5 \
  --max-spread 0.10 \
  --out .hillclimb/baseline.json
```

What `scripts/hillclimb_bench.py` enforces mechanically (`principle-encode-lessons-in-structure`):

- Discards `--warmup W` runs before timing so cold caches and lazy init do not skew results.
- Refuses `--runs < 3` (default `5`) unless `--allow-low-n` is passed explicitly.
- Fails with exit code `2` on non-zero workload exit, timeout, missing `--metric-regex`, or `--work-regex` reporting `<= 0` work (catches fast errors and skipped work from `benchmark-checklist` questions 4 and 7).
- Computes median, p95, min, max, Q1, Q3, IQR, and relative spread (`IQR / median`), binds git `HEAD` SHA and host load metadata, and exits `1` (`NOISY`) if relative spread exceeds `--max-spread`.

Read `references/explain-the-number-checklist.md` to vet all 7 `benchmark-checklist` questions before freezing the harness.

## Step 2: Profile to Name the Real Limiter

Ask **"Why not double?"** (`principle-explain-the-number`). Never guess the bottleneck by reading source code. Profile in a separate unmeasured run (`py-spy`, `perf`, `node --cpu-prof`, `strace -c`, or frame profiler), map the hot spot to source, and record it with `--limiter`.

Order hypotheses using Lauren's 7 performance mantras, cheapest first:

1. **Don't do it.** Delete unused work instead of making it slightly cheaper.
2. **Do it, but don't do it again.** Cache or hoist repeated invariant computation.
3. **Do it less.** Shrink payload, frequency, LOD, or allocation count.
4. **Do it later.** Defer non-critical work off the hot path.
5. **Do it when they're not looking.** Precompute or move work off-frame.
6. **Do it concurrently.** Parallelize independent slices after serial waste is gone.
7. **Do it cheaper.** Lower-level algorithm, data layout, or vectorization.

## Step 3: Hillclimb One Hypothesis at a Time

One hypothesis, one edit, one measurement, keep or revert (`principle-prove-it-works`). Log every attempt (kept or reverted) in an untracked `decision.tsv` (`id`, `hypothesis`, `before`, `after`, `delta`, `tests`, `verdict`, `limiter`).

Measure the candidate with the exact same frozen command, then run `compare`:

```bash
python3 skills/200-exploding-cars/scripts/hillclimb_bench.py compare \
  --baseline .hillclimb/baseline.json \
  --candidate .hillclimb/candidate.json \
  --target 120 \
  --min-improvement-pct 5
```

When comparing two commands on a noisy or shared machine, alternate them (`A-B, B-A, ...`) with `interleave` so thermal and load drift hit both sides equally:

```bash
python3 skills/200-exploding-cars/scripts/hillclimb_bench.py interleave \
  --baseline-cmd "python3 bench.py --impl old" \
  --candidate-cmd "python3 bench.py --impl new" \
  --warmup 2 --runs 5 --direction lower
```

`compare` checks matching workload command and unit (exit `2` on mismatch), rejects overlapping IQRs or high spread (`NOISY`), rejects regressions (`REGRESSED`), and emits `IMPROVED`, `NOISY`, `REGRESSED`, or `UNCHANGED`:

- **Keep (`IMPROVED` + green regression tests):** Commit the single change and promote `candidate.json` to the new baseline.
- **Revert (`NOISY`, `REGRESSED`, `UNCHANGED`, or red tests):** Revert in full. Never keep a tweak that "probably helps" inside the noise band.

## Step 4: Delete Half the Codebase Without Breaking Anything

Once the target holds, run a dedicated subtraction pass (`principle-subtract-before-you-add`, `principle-laziness-protocol`). Delete dead code paths, failed optimization scaffolding, speculative caches that did not move the needle, and one-caller wrappers.

Gate every deletion commit with `--hold` so the simplification keeps the performance target and tests green:

```bash
python3 skills/200-exploding-cars/scripts/hillclimb_bench.py compare \
  --baseline .hillclimb/post-climb.json \
  --candidate .hillclimb/post-delete.json \
  --target 120 \
  --hold
```

`--hold` exits `0` on `IMPROVED` or `UNCHANGED` when the target still holds and spread stays clean, and exits `1` on `REGRESSED` or `NOISY`. Keep every deletion that holds the number.

## Step 5: Report the Number With Receipts

Lead with the verdict, then keep the unit, run count, spread/range, limiter, and git SHA together (`principle-explain-the-number`):

- **Verdict:** `IMPROVED` / `UNCHANGED` / `REGRESSED` / `NOISY` (and target status).
- **Primary number:** e.g. `downtown_fps: 48.2 -> 124.6 fps (+158.5%), median of 5 runs per side (IQR 123.8 to 125.4 fps, spread 1.28%), bound by broadphase collision pairs on main thread`.
- **Iteration ledger:** Kept vs reverted count, net lines deleted in the subtraction pass, and regression gate exit code.

## References

- `references/explain-the-number-checklist.md` - `Explain the Number`, all 7 `benchmark-checklist` questions, Poteto Pyramid v2 Layer 3 economics, and the Hillclimb + subtraction protocol.
- `references/xqc-lag-and-rosetta-stone.md` - Lauren Tan's Dec 12 Rosetta Stone post and verified xQc lag-machine, 52-cars, and delete-the-arena stream transcripts with exact VOD timestamps.
