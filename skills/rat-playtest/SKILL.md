---
name: rat-playtest
description: Adversarial user-POV chaos fuzzing and deterministic replay-seed regression runner that turns Layer 3 exploration into permanent Layer 2 CI tests. Grounded in Lauren Tan's (@poteto) Dec 12 Rosetta Stone post ("mass swarm 10,000 headless bots to grief the map... save every crash as a replay seed" and "play 1,000 matches like the most disgusting rats imaginable"), xQc's player-POV QA clips, Poteto Pyramid v2, and software factory release-fuzzing loops. Use whenever the user asks to fuzz or grief-test an app from a hostile user POV, run seeded chaos tests, capture crash replay seeds, replay a regression seed corpus, or promote fuzz failures into permanent CI tests.
compatibility: Requires Python 3.10+ (stdlib only) and optional git for HEAD SHA recording.
---

# Rat Playtest

> "I shouldn't analyze the game from far up in the sky, but it still looks good from the top sky."
> "Think of a player, I'm walking around, I have a gun... not some bullshit where the roof is directly above my head, I'm hitting my head."
> - xQc, Twitch VOD `2954257006` (`05:32:55`) and VOD `2953199074` (`05:45:38`), Dec 2026

> "mass swarm 10,000 headless bots to grief the map until they clip through walls, dupe loot, or crash the server. save every crash as a replay seed and don't stop until all 10,000 pass"
> "have bots play 1,000 matches like the most disgusting rats imaginable. find every degenerate strategy and patch out the boring ones"
> - Lauren Tan (`@poteto`), Dec 12, 2026 Rosetta Stone post

Static code review from "top sky" misses the bugs real users hit when they walk sideways into walls, hammer endpoints out of order, or exploit degenerate paths. **Rat Playtest** drives your public interface like a hostile user across deterministic integer seeds, captures every crash, non-zero exit, or timeout as a versioned replay seed, and locks proven failures into permanent Layer 2 regression tests.

## Why Rat Playtest Exists (Poteto Pyramid v2 + Software Factories)

In **Poteto Pyramid v2**, Layer 3 (Runtime and Formal Verification) is where chaos harnesses, headless fuzzers, Antithesis's Bombadil, and Grok Bot's daily VM release fuzzing find real behavioral bugs. Layer 3 exploration pays off permanently only when every discovered bug rides the elevator up to **Layer 2** as a deterministic replay-seed test that runs at near-zero token cost on every commit.

| Principle (`@poteto`) | Pyramid Layer | Mechanical Enforcer in `scripts/rat_runner.py` |
| :--- | :--- | :--- |
| `principle-prove-it-works` | Layer 3 | Executes real target commands across N seeds; rejects empty/no-op commands with exit `2`. |
| `principle-test-behavior-not-implementation` | Layer 2-3 | Drives public CLI, API, or browser harnesses via `RAT_SEED` and `{seed}` instead of mocking internals. |
| `principle-encode-lessons-in-structure` | Layer 3 -> Layer 2 | `promote` verifies reliable reproduction and generates a standalone `unittest` regression module and manifest. |
| `principle-make-operations-idempotent` | Layer 1 / Layer 3 | Atomic temp-file-then-rename writes for every `.rat-seeds/<seed>.json`, generated test file, and manifest. |
| `principle-build-the-lever` | Layer 2-3 | Single zero-dependency Python CLI replaces ad-hoc manual playtesting and unrepeatable crash notes. |

Read `references/poteto-pyramid-and-release-fuzzing.md` for the full Poteto Pyramid v2 and software factory release-fuzzing breakdown. Read `references/xqc-player-pov-hooks.md` for verified xQc player-POV QA quotes and timestamps.

## Workflow (3 Deterministic Stages)

Run the bundled CLI at `scripts/rat_runner.py`. Exit codes across all subcommands: `0` = all checks passed, `1` = failures/regressions/unreliable seeds detected, `2` = invalid CLI arguments or missing corpus (zero quiet fallbacks).

### Stage 1: Grief the Target (`fuzz`)

Write or point to a player-POV harness (CLI script, API client, property test, or Playwright driver) that reads `RAT_SEED` from the environment or accepts `{seed}` as an argument and exits non-zero whenever an invariant breaks. Then fuzz it across bounded concurrent seeds:

```bash
python3 skills/rat-playtest/scripts/rat_runner.py fuzz \
  --cmd "python3 path/to/rat_harness.py --seed {seed}" \
  --runs 100 \
  --start-seed 1 \
  --concurrency 4 \
  --timeout 15 \
  --corpus .rat-seeds
```

What `fuzz` enforces mechanically:
- Runs deterministic integer seeds `start_seed .. start_seed + runs - 1` with `RAT_SEED=<seed>` and `{seed}` substitution.
- Bounds active worker processes to `--concurrency` and kills hung runs at `--timeout`.
- Classifies every failure (`crash`, `nonzero_exit`, `timeout`, `cmd_error`), normalizes volatile numbers/hex/timestamps into a deduplicated `failure_signature`, and atomically writes `.rat-seeds/<seed>.json` (seed, command, exit code, stderr excerpt, failure signature, and git `HEAD` SHA).
- Exits `1` if any seed fails so release pipelines stop the line automatically.

### Stage 2: Lock Into Layer 2 (`promote`)

Before patching the code, verify that saved corpus seeds reproduce reliably (default `2/2` failures on buggy code) and emit a permanent `unittest` file and optional JSON manifest:

```bash
python3 skills/rat-playtest/scripts/rat_runner.py promote \
  --corpus .rat-seeds \
  --mode repro \
  --repro-runs 2 \
  --out tests/test_rat_regressions.py \
  --manifest .rat-seeds/manifest.json
```

- Rejects corrupt corpus files and flaky/non-reproducing seeds instead of promoting noise into CI.
- Supports `--seed <int>` to promote one targeted seed, `--mode fixed` to lock already-fixed seeds (`2/2` passes), and `--mode integrity` to validate corpus JSON schema without running commands.
- Emits a zero-dependency `unittest` module runnable directly via `python3 -m unittest`.

### Stage 3: Prove the Fix (`replay`)

Fix the root causes behind the deduplicated failure signatures, then replay the entire `.rat-seeds/` corpus until every saved seed passes deterministically:

```bash
python3 skills/rat-playtest/scripts/rat_runner.py replay \
  --corpus .rat-seeds \
  --attempts 2 \
  --concurrency 4
```

- Zero silent skips: missing corpus directories exit `2`, empty directories exit `2` unless `--allow-empty` is passed, and corrupt seed JSON files report `FAIL`.
- Reports clean `PASS` / `FAIL` / `FLAKY` counts (running `--attempts 2` by default so intermittent passes are caught as `FLAKY` and still exit `1`).
- Exits `0` only when 100% of saved seeds pass every attempt. Commit both `.rat-seeds/` and the promoted Layer 2 test file so future swarms can never reintroduce the bug.

## Designing Good Rat Harnesses

A useful rat harness tests observable user behavior (`principle-test-behavior-not-implementation`), not private helper internals:
- Seed every RNG call from `int(os.environ["RAT_SEED"])` so any crash replays identically.
- Drive hostile user sequences: rapid retries, out-of-order requests, boundary sizes, duplicate submissions, tight navigation loops, and concurrent mutations.
- Assert hard user-visible invariants (no crashes, no duped state, no softlocks, no stuck UI, no response past latency budget) and print a clear stderr line naming the broken invariant before exiting non-zero.
