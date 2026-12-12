---
name: overcook
description: Diagnose, measure, and cut engineering overcooking in codebases, diffs, pull requests, agent harnesses, and premature software factories. Grounded in Lauren Tan's (@poteto) engineering principles, the 5-layer Poteto Pyramid v2, and deterministic Python scanners that catch scope explosion, prose tax, single-caller wrapper sprawl, quiet fallbacks, multi-fix premise loops, and the premature factory buy-hard trap. Use when a PR or branch feels bloated, an agent "asked for 3 and built 52", AGENTS.md or rules files are growing out of control, a team is tempted to build multi-agent automations before tests and verification work, someone says "we're overcooking this" or "simplify this diff", or you need a deletion-first refactor plan backed by real metrics.
---

# Overcook

> "I asked you to do three. How many did you do? 50? 52?!"
> "I said a casino, not a fucking mosque!"
> "I slopped this AI so badly that I don't know how to play my own game."
> "Overcooking. Overcooking. OVERCOOKING... that was 500 bucks. Scrap the whole project and do a small zone by zone."
> "I wanted to downsize. I made it too big."

In December 2026, xQc vibe-coded a Roblox game live on stream and burned through $500 to $1,900 a day watching AI agents invent mosques instead of casinos, build 52 cars when he asked for 3, and bury him in systems he could no longer understand. That meltdown is not a streamer joke. It is the exact failure mode of AI-assisted engineering when throughput outruns structure and verification.

This skill turns that intuition into a repeatable engineering discipline grounded in Lauren Tan's (`@poteto`) principles, the **5-layer Poteto Pyramid v2**, and **Encode Lessons in Structure**. Measure first with deterministic scripts, cut dead weight before reshaping, and lift repeated prose rules into code.

## Step 1: Measure the Heat First

Never eyeball overcooking from vibes. Run the bundled zero-dependency Python scripts first so every cut is backed by counts and exact `file:line` evidence (`Prove It Works`).

1. **Audit Layer 4 prose tax vs Layers 2-3 checks** (bloated `AGENTS.md`, `CLAUDE.md`, `.cursor/rules`, skill budgets, stale paths, repeated imperative rules):

```bash
python3 skills/overcook/scripts/prose_tax.py .
python3 skills/overcook/scripts/prose_tax.py . --json
```

2. **Audit a branch, working diff, or diff file** (scope explosion, add-vs-delete ratio, single-caller wrappers, quiet fallbacks, compatibility shims, multi-fix premise loops):

```bash
python3 skills/overcook/scripts/diff_overcook.py --repo . --base main --head HEAD
python3 skills/overcook/scripts/diff_overcook.py --repo . --base main --expected-items 3
python3 skills/overcook/scripts/diff_overcook.py --diff-file path/to/changes.diff --json
```

3. **Audit software-factory readiness** (catches the "buy-hard" trap: adding cron/webhook/multi-agent automations before Layers 2-3 verify the inner loop):

```bash
python3 skills/overcook/scripts/factory_readiness.py .
python3 skills/overcook/scripts/factory_readiness.py . --json
```

Exit codes across all three scripts: `0` = clean (`CLEAN`, `AL_DENTE`, `READY`), `1` = overcooked or not ready, `2` = invalid path, missing diff file, or git error (no quiet fallbacks).

## Step 2: Classify Every Finding on the Poteto Pyramid v2

Map every scanner finding into one of four buckets before touching code. Read `references/poteto-pyramid-v2.md` for the full 5-layer model and software-factory prerequisites, and `references/failure-modes.md` for all six overcook failure modes with exact xQc stream citations.

| Bucket | Signal | `@poteto` Principle | Action |
| :--- | :--- | :--- | :--- |
| **Burned (Delete Now)** | Scope explosion ("3 -> 52"), one-caller pass-through wrappers, quiet `except: pass` fallbacks, compat shims, stale prose refs, narrating comments | **Subtract Before You Add**, **Laziness Protocol**, **Minimize Reader Load**, **Fix Root Causes** | Delete first. Collapse forwarding layers. Surface real errors at boundaries instead of swallowing them. |
| **Prose Tax (Lift Up the Pyramid)** | Always-on `AGENTS.md` / rules over token budget, skills over 250 lines, the same imperative rule written 2+ times, or heavy prose with zero linters/tests | **Encode Lessons in Structure**, **Build the Lever** | Convert repeated Layer 4 prose into a Layer 1-2 type, lint, test, or check script, then **delete the prose**. |
| **Wrong Pan (Stop Patching)** | 3+ recent fix commits on the same file, or bolted-on conditionals fighting an existing shape | **Attack the Premise**, **Redesign from First Principles** | Stop writing fix #4. Write the shared premise in one sentence, test it directly, and redesign cleanly from first principles. |
| **Buy-Hard Trap (Mute Factory)** | Multi-agent, webhook, or scheduled automation scaffolding in a repo missing tests, static checks, CI, or Layer 3 verification | **Prove It Works**, **Build the Lever** | Mute the phrase "software factory." Automating a slop inner loop multiplies slop. Build single-command tests, CI, and a real verification check first. |

## Step 3: Cut Before You Polish

Follow a strict subtraction-first sequence (`Subtract Before You Add`, `Sequence Work into Verifiable Units`):

1. **Present the Deletion-First Cut List** from `diff_overcook.py`, `prose_tax.py`, and `factory_readiness.py` ordered by risk:
   - Stop any active premise loop first (write and run the falsifying test before another edit).
   - Remove quiet fallbacks, swallowed errors, and unrequested files outside the original ask.
   - Inline single-caller wrappers and delete dead compatibility shims.
   - Delete stale or duplicated Layer 4 prose and lift recurring rules into Layer 2-3 checks.
2. **Land deletions in their own verifiable unit** before reshaping or adding features. Smaller, verified commits let you bisect instantly and keep the diff legible under a 30-second trace test (`Minimize Reader Load`).
3. **Lock scope on the next slice.** When resetting an overcooked branch, take xQc's hard-won Day 1 lesson: build one small zone at a time, draft cheap, and refine only what earns its keep.

## Step 4: Prove the Cuts Worked

Never report "simplified" or "cleaned up" on faith (`Prove It Works`):

- Re-run the repo's real test, typecheck, and lint commands after every deletion pass.
- Re-run the `overcook` scripts on the updated diff or repo and report exact before/after numbers:
  - Verdict transition (e.g., `CHARRED` -> `AL_DENTE`, `OVERCOOKED` -> `CLEAN`)
  - Net lines removed and files trimmed
  - Always-on prose tokens saved
  - Every rule lifted from Layer 4 prose into a Layer 1-3 check

## References

- `references/failure-modes.md` — Deep breakdown of the 6 overcook failure modes: exact xQc Dec 8-12, 2026 quotes and timestamps, violated `@poteto` principles, Pyramid layer failures, and structural fixes.
- `references/poteto-pyramid-v2.md` — The 5-layer Poteto Pyramid v2, prose-tax economics, software factories ("a trigger and a loop"), the 4 trust prerequisites, and the "buy-hard" trap.
