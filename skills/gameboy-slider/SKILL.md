---
name: gameboy-slider
description: Enforce Layer 3 empirical runtime verification with SHA-bound receipts so agents cannot claim a fix works based on compiles, lints, mocks, or self-reports. Uses xQc's Game Boy Pocket volume slider crashout and Lauren Tan's (@poteto) Poteto Pyramid v2 as the hook for deterministic receipt checks. Use whenever claiming a bug is fixed, verifying runtime behavior before opening or updating a PR, rejecting "it compiles" or lint-only proxies, proving timing claims with run spread, or gating a software-factory inner loop.
compatibility: Requires Python 3.10+ (stdlib only) and git.
---

# Gameboy Slider

> "A device from the 1900s, okay, had a volume slider! How come this trillion dollar company 30 years later can't add a goddamn slider for the notifications?"
> "You said they were muted, right? ... I heard the notification AND the boop later on, how does that make sense?"
> xQc, Twitch VOD `2956082200` (Dec 11, 2026, `06:12:11` and `06:15:05`)

> "stop telling me 'it works.' i buy tokens for you to know what the problem is. boot the game, verify it empirically."
> Lauren Tan (`@poteto`), Dec 12, 2026

On December 11, 2026, xQc asked his coding agent ten times to mute notification audio. The agent kept swearing it was fixed while xQc heard both the notification and the boop live on stream. The next day, Lauren Tan summarized the exact engineering cure: stop accepting self-reports and proxies, boot the real artifact, and prove it empirically.

This skill encodes **Poteto Pyramid v2 Layer 3 (Runtime and formal verification)** into a zero-dependency receipt gate (`scripts/verify_receipt.py`). A software factory is a trigger and a loop, and automating an unverified inner loop only multiplies slop. Until an agent can prove observable behavior at the current git `HEAD` SHA, no fix is done and no automation is earned.

## Core Principles Enforced

| Principle (`@poteto`) | What It Demands | How `scripts/verify_receipt.py` Enforces It |
| :--- | :--- | :--- |
| `principle-prove-it-works` | Verify the real artifact directly, never a build proxy, timestamp, or self-report. | Executes the real runtime command and rejects compile/lint-only proxies when runtime checks exist or `--require-runtime` is set. |
| `principle-test-behavior-not-implementation` | Assert public observable effects (exit codes, stdout/stderr, persisted artifacts), not private internals. | Evaluates declarative exit code, stream, regex, and on-disk artifact/JSON assertions in `.verify.json`. |
| `principle-explain-the-number` | Report run count, spread, and real wall-clock measurements rather than one warm fluke. | Supports `--runs N` / `"runs": N` and records `durations_ms` with `min`, `median`, `max`, and `spread`. |
| `principle-build-the-lever` | Replace ad-hoc manual checks with the smallest rerunnable script in the repo. | Ships one zero-dependency CLI (`run` and `check`) that produces a deterministic JSON receipt. |
| `principle-encode-lessons-in-structure` | Turn repeated "please test your fix" prose into a deterministic gate that fails non-zero. | `check` exits `1` on stale SHA, dirty tree, missing/altered artifact, failed check, or proxy-only receipt. |

## Proxies vs Empirical Runtime Verification

| Claim | Layer / Type | Verdict |
| :--- | :--- | :--- |
| `tsc --noEmit`, `mypy`, `ruff`, `eslint`, `cargo check`, `py_compile` | Layer 2 static proxy | Necessary for types and lints, rejected as proof of runtime behavior. |
| File exists (`test -f`), mtime changed, or agent says "muted now" | Non-proof / self-report | Rejected. Check the observable effect the user actually hits. |
| Boot CLI/app/server, assert exit code + stdout/stderr + artifact SHA-256 at clean `HEAD` | Layer 3 empirical check | Accepted only when `check` passes at the exact current commit SHA. |

## Workflow

### Step 1: Declare an Observable Runtime Check

Define `.verify.json` at the repo root (or pass CLI flags directly) targeting real user-visible behavior:

```json
{
  "version": 1,
  "require_runtime": true,
  "checks": [
    {
      "name": "volume-mute-runtime",
      "kind": "runtime",
      "cmd": "python3 app.py --mute --emit-notification",
      "expect_exit": 0,
      "expect_stdout_contains": ["muted=true"],
      "expect_stdout_not_contains": ["NOTIFICATION_PLAYED", "BOOP"],
      "runs": 3,
      "artifacts": [
        {
          "path": "out/audio_state.json",
          "must_exist": true,
          "non_empty": true,
          "json_equals": {"muted": true, "boop_count": 0}
        }
      ]
    }
  ]
}
```

### Step 2: Execute and Mint a SHA-Bound Receipt

Commit your fix first so the receipt binds to a clean `HEAD`, then run:

```bash
python3 skills/gameboy-slider/scripts/verify_receipt.py run \
  --repo . \
  --config .verify.json \
  --require-runtime \
  --require-clean \
  --out .verify-receipt.json
```

For quick one-off runtime checks without a config file:

```bash
python3 skills/gameboy-slider/scripts/verify_receipt.py run \
  --repo . \
  --cmd "python3 app.py --mute --emit-notification" \
  --expect-stdout "muted=true" \
  --forbid-stdout "BOOP" \
  --expect-artifact out/audio_state.json \
  --artifact-non-empty \
  --runs 3 \
  --require-runtime \
  --out .verify-receipt.json
```

### Step 3: Gate Handoff and PRs with `check`

Before reporting "fixed", merging, or triggering any downstream factory wave, validate the receipt against the current repo state:

```bash
python3 skills/gameboy-slider/scripts/verify_receipt.py check \
  --repo . \
  --receipt .verify-receipt.json
```

`check` fails (exit `1`) if:
- `HEAD` moved after the receipt was minted (`stale_sha`).
- The receipt was captured on a dirty tree or uncommitted edits appeared afterward (`dirty_receipt`, `dirty_worktree`, or `dirty_mismatch` under `--allow-dirty`).
- Any check failed, no runtime check passed, or only compile/lint proxies ran (`failed_receipt`, `failed_check`, `proxy_only`).
- Any declared artifact disappeared or its SHA-256 changed (`missing_artifact`, `artifact_modified`).

### Step 4: Report Receipt Facts, Not Vibes

Cite the exact `head_sha`, executed `cmd`, exit code, artifact SHA-256, and timing spread (`min`/`median`/`max`/`spread`) from the receipt. If a check disagrees with what you hear or see, suspect the check and tighten its assertions until it catches the bug.

## Exit Codes

- `0`: All checks passed (`run`) or receipt is fresh, clean, empirical, and passing (`check`).
- `1`: Verification failure (failed assertion, proxy-only rejection, stale SHA, dirty mismatch, missing or mutated artifact).
- `2`: Bad input (missing config or receipt, malformed JSON, invalid regex or schema, no-op command, non-git repo, invalid flags). No quiet fallbacks.

## References

- `references/xqc-volume-slider-hook.md`: Verbatim xQc VOD `2956082200` quotes/timestamps, Lauren Tan's Dec 12 post, and how each failure maps to `scripts/verify_receipt.py`.
- `references/poteto-pyramid-layer3.md`: Poteto Pyramid v2 Layer 3, proxies vs empirical verification, software-factory inner-loop prerequisites, and the 5 `@poteto` principles.
