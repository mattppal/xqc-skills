# xqc-skills

Agent Skills that use xQc's December 8 to 12, 2026 live vibe-coding streams (`Rot Run`) as the cultural hook to teach Lauren Tan's (`@poteto`) engineering principles, the **5-layer Poteto Pyramid v2**, and disciplined **software factories**.

xQc's stream is the meme that gets you to click. Deterministic Python guardrails grounded in Lauren Tan's engineering discipline are the payload.

## Install

Install directly into Claude Code, Cursor, Codex, or any Agent Skills compatible tool via [`skills`](https://skills.sh/):

```bash
# List all available skills
npx skills add https://github.com/mattppal/xqc-skills --list

# Install individual skills
npx skills add https://github.com/mattppal/xqc-skills --skill megaswarm
npx skills add https://github.com/mattppal/xqc-skills --skill overcook
npx skills add https://github.com/mattppal/xqc-skills --skill gameboy-slider
npx skills add https://github.com/mattppal/xqc-skills --skill scuffed-to-test
npx skills add https://github.com/mattppal/xqc-skills --skill rat-playtest
npx skills add https://github.com/mattppal/xqc-skills --skill 200-exploding-cars
npx skills add https://github.com/mattppal/xqc-skills --skill do-the-git-thing
```

## Rageprompt Rosetta Stone

Inspired by Lauren Tan's December 12, 2026 post ([`"rageprompt like a super overlord"`](https://x.com/poteto/status/2131783153215766591)) and xQc's stream moments, each rageprompt maps directly to a concrete engineering loop:

| xQc-energy rageprompt | Engineering loop |
| :--- | :--- |
| `"spawn a fuckton of agents to megacook 5 different versions of the game in parallel. keep the best and delete the others"` | Bounded multi-wave parallel build, adversarial griefing, synthesis, and cleanup (`megaswarm`) |
| `"mass swarm 10,000 headless bots to grief the map and play 1,000 matches like the most disgusting rats imaginable. save every crash as a replay seed and don't stop until all pass"` | Seeded user-POV adversarial fuzzing that turns reproducible crashes and degenerate exploits into permanent replay-seed regression checks (`rat-playtest`) |
| `"delete half the codebase without breaking anything"` / `"I asked for 3 cars, why are there 52?!"` | Measure Layer 4 prose tax, diff overcooking, multi-fix premise loops, and premature factory sprawl, then subtract before adding (`overcook`) |
| `"stop telling me 'it works.' i buy tokens for you to know what the problem is. boot the game, verify it empirically"` | Runtime verification receipts bound to `HEAD` so build proxies and self-reports cannot pass for live behavior (`gameboy-slider`) |
| `"turn every scuffed bug into a permanent property test so the next swarm can never reintroduce it"` | Encode every bug or agent slip into a permanent regression or property test with mechanical red-before-fix and green-after-fix proof (`scuffed-to-test`) |
| `"spawn 200 exploding cars downtown, profile until it holds 120fps"` | Benchmark-gated performance hillclimb with multi-run baseline vs candidate measurement, noise floor, and named limiter (`200-exploding-cars`) |
| `"do the git thing. checkpoint all departments before anybody edits a stale build"` | Atomic commit checkpoints, SHA-pinned worktree fencing, stale-lock recovery, and dry-run merge conflict checks (`do-the-git-thing`) |
| `"effort max. find every implicit invariant in the loot and extraction loop (no dupes, no softlocks, no clipping out of bounds). prove them or hand me a counterexample"` | Formal invariant verification with TLA+ or Lean 4 proofs and minimal counterexamples (Layer 3 formal verification, as in `pstack` `/create-formal-verification-skill`) |
| `"some words to yell at the swarm: favor the shooter, coyote time, input buffering, visual weenies, diegetic UI"` | Domain vocabulary reframing that unlocks established engineering patterns in one phrase (`/reframe`; see cheat sheet below) |

## Words to Yell at the Swarm (`/reframe`)

Precise domain vocabulary is a high-leverage prompt reframing tool: naming the canonical pattern unlocks decades of engineering solutions in two words instead of two paragraphs of vague instructions. It lives here as a quick-reference cheat sheet rather than a standalone skill because vocabulary cannot be enforced by a deterministic script; wrapping it in a `SKILL.md` would only add Layer 4 prompt tax to every session.

| Term | Engineering pattern unlocked |
| :--- | :--- |
| `favor the shooter` | Client-side hit registration backed by server-side lag compensation and sanity bounds |
| `coyote time` | Short grace window after leaving a ledge where jump input still registers |
| `input buffering` | Queue player inputs a few frames early so actions fire on the first legal frame |
| `visual weenies` | Unmistakable landmark geometry that guides navigation without HUD arrows |
| `diegetic UI` | State rendered inside the world (weapon ammo counters, heat glow) instead of floating HUD overlays |
| `idempotent` | Derive actions from current state vs goal so retries and mid-flight crashes recover cleanly (atomic write-then-rename, stale lock cleanup) |
| `backpressure` | Bound queues, cap concurrency, and ramp load gradually instead of unbounded fan-out |
| `make illegal states unrepresentable` | Encode domain rules in discriminated unions, state machines, and boundary-parsed types instead of synced booleans |

## Skills

Every skill pairs a concise `SKILL.md` (under 250 lines) with zero-dependency Python 3 stdlib enforcement scripts and unit tests:

| Skill | Pyramid layers | Mechanical enforcement |
| :--- | :--- | :--- |
| `megaswarm` | L1, L2, L3, L5 | Trust preflight, disjoint write-scope manifests, bounded local/cloud concurrency with gradual ramp, SHA/evidence aggregation, and rerun-verified replay gates (`separate-before-serializing-shared-state`, `prove-it-works`, `exhaust-the-design-space`) |
| `overcook` | L4 -> L2 -> L1 | Always-on prose-tax auditing, diff overcook scoring (scope explosion, single-caller wrappers, quiet fallbacks, multi-fix premise loops), and software-factory readiness checks (`subtract-before-you-add`, `laziness-protocol`, `encode-lessons-in-structure`, `attack-the-premise`) |
| `gameboy-slider` | L3 | `HEAD`-bound runtime verification receipts that reject build-only proxies and unverified completion claims (`prove-it-works`, `test-behavior-not-implementation`) |
| `scuffed-to-test` | L2 | Turns bug reports and agent slips into permanent regression or property tests with mechanical red-before-fix and green-after-fix verification (`encode-lessons-in-structure`, `sequence-verifiable-units`) |
| `rat-playtest` | L3 -> L2 | Seeded adversarial user-POV fuzzing that replays failures to filter flakes and locks reproducible crashes into permanent replay seeds (`experience-first`, `prove-it-works`, `encode-lessons-in-structure`) |
| `200-exploding-cars` | L3 | Multi-run baseline vs candidate performance hillclimbing with spread, noise floor, and named limiter before accepting speedups (`explain-the-number`, `prove-it-works`) |
| `do-the-git-thing` | L1, L2 | Atomic commit checkpoints, SHA-pinned worktree fencing against stale-instance edits, stale-lock recovery, and dry-run merge conflict guards (`sequence-verifiable-units`, `separate-before-serializing-shared-state`, `make-operations-idempotent`) |

## The Poteto Pyramid v2 and Software Factories

In Lauren Tan's [Inverse Pyramid of Trusting Agents](https://poteto.fyi/en/prompts/the-inverse-pyramid-of-trusting-agents/), her AI Engineer CODE keynote [*All Code Is Slop (Except Mine)*](https://www.youtube.com/watch?v=O_zcc6Xl12g), and her [December 10 livestream with Matt Palmer](https://www.youtube.com/watch?v=7_kbBlaCQ9k), the trust pyramid is inverted to push invariants from expensive, non-deterministic prose into cheap, deterministic structure:

```text
  WIDEST / HIGHEST LEVERAGE / LOWEST COST PER TURN
  ========================================================================
  [ Layer 1: Codebase and architecture              ]  Deterministic, $0
    [ Layer 2: Static analysis, types, lints, tests ]  Deterministic, ~$0
      [ Layer 3: Runtime and formal verification    ]  Hybrid, medium cost
        [ Layer 4: Prose, skills, AGENTS.md         ]  Non-deterministic, high cost
          [ Layer 5: Human review by sampling       ]  Non-deterministic, highest cost
  ========================================================================
  NARROWEST / HARDEST TO SCALE / HIGHEST COST PER TURN
```

Two rules govern every skill in this repo:

1. **The elevator rule (`principle-encode-lessons-in-structure`):** A skill that ships only markdown advice stays trapped at Layer 4. Every skill here pairs its short `SKILL.md` with zero-dependency Python scripts that enforce the lesson mechanically at Layers 1, 2, or 3.
2. **Earn the factory first:** A software factory is a trigger and a loop. Automating an inner loop that produces slop only produces slop faster. Earn automation by locking down tests, static checks, CI, and empirical runtime verification first.

Credit to **Lauren Tan (`@poteto`)** for the Poteto Pyramid v2, the 24 engineering principles in `pstack`, and the December 12 rageprompt framing that inspired this repo.

## Development and Validation

Every pull request and push to `main` runs `tools/validate.py` in GitHub Actions to verify Agent Skills frontmatter, the 250-line `SKILL.md` budget, and all unit tests:

```bash
python3 tools/validate.py
```
