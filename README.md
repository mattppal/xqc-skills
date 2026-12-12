# xqc-skills

Agent Skills that use xQc's December 8 to 12, 2026 live vibe-coding streams (`Rot Run`) as the cultural hook to teach Lauren Tan's (`@poteto`) engineering principles, the **5-layer Poteto Pyramid v2**, and disciplined **software factories**.

xQc's stream is the meme that gets you to click. Deterministic Python guardrails grounded in Lauren Tan's engineering discipline are the payload.

## Install

Install directly into Claude Code, Cursor, Codex, or any Agent Skills compatible tool via [`skills`](https://skills.sh/):

```bash
npx skills add https://github.com/mattppal/xqc-skills --skill megaswarm
npx skills add https://github.com/mattppal/xqc-skills --skill overcook
npx skills add https://github.com/mattppal/xqc-skills --list
```

## Rageprompt Rosetta Stone

Inspired by Lauren Tan's December 12, 2026 post ([`"rageprompt like a super overlord"`](https://x.com/poteto/status/2131783153215766591)), every skill in this repository translates an absurd xQc-energy command into a real engineering loop backed by an executable script:

| xQc-energy rageprompt | Real engineering loop | Poteto Pyramid v2 layer | Structural script | Status |
| :--- | :--- | :--- | :--- | :--- |
| `"spawn a fuckton of agents to megacook 5 versions in parallel, max 4 local so my USBs don't explode, keep the best"` | Bounded multi-wave parallel build, adversarial griefing, synthesis, and replay-seed lock (`megaswarm`) | L1 Architecture, L2 Static gates, L3 Runtime verification | `preflight.py`, `plan_manifest.py`, `aggregate.py`, `replay_gate.py` | **Shipped** |
| `"I asked for 3 cars, why are there 52?! Cut the bloat, delete half the slop, mute 'software factory' until tests exist"` | Measure prose tax, diff overcooking, premise loops, and premature automation before subtracting first (`overcook`) | L4 Prose audit, L2 Static checks, L1 Simplification | `prose_tax.py`, `diff_overcook.py`, `factory_readiness.py` | **Shipped** |
| `"stop telling me 'it works.' I heard the notification AND the boop. Boot the app and prove it empirically"` | Runtime verification receipts bound to `HEAD` so build proxies cannot pass for live behavior (`gameboy-slider`) | L3 Runtime verification | `verify_receipt.py` | Planned |
| `"do the git thing. Checkpoint all departments before anybody edits a stale build"` | Atomic commit checkpoints, clean worktree SHA pinning, and dry-run conflict checks (`do-the-git-thing`) | L1 Isolation, L2 Git gates | `checkpoint_guard.py` | Planned |
| `"mass swarm bots to play like the most disgusting rats imaginable and save every crash as a permanent test"` | Deterministic user-POV fuzzing that promotes reproducible crashes into permanent regression seeds (`rat-playtest`) | L3 Chaos fuzzing -> L2 Regression tests | `rat_runner.py` | Planned |

## Shipped Skills

| Skill | xQc Hook | Lauren Tan (`@poteto`) Principles | Poteto Pyramid v2 Layers | Deterministic Scripts (`stdlib` only) |
| :--- | :--- | :--- | :--- | :--- |
| [`megaswarm`](skills/megaswarm/SKILL.md) | 53 local agents crashing his PC and USB controllers (`"max at four instances"`, `"open things kind of more gradual"`) | `separate-before-serializing-shared-state`, `build-the-lever`, `encode-lessons-in-structure`, `prove-it-works`, `exhaust-the-design-space`, `guard-the-context-window`, `make-operations-idempotent` | L1, L2, L3, L5 | `preflight.py`, `plan_manifest.py`, `aggregate.py`, `replay_gate.py` |
| [`overcook`](skills/overcook/SKILL.md) | Asking for 3 cars and getting 52, getting a mosque instead of a casino, and spending $500 to $1,900/day slopping a game he could no longer play | `subtract-before-you-add`, `laziness-protocol`, `minimize-reader-load`, `encode-lessons-in-structure`, `attack-the-premise`, `fix-root-causes`, `boundary-discipline` | L4 -> L2 -> L1 | `prose_tax.py`, `diff_overcook.py`, `factory_readiness.py` |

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

## Roadmap

Planned next-wave skills following the same rule (real stream hook, zero-dependency enforcement script, behavioral test suite):

- **`gameboy-slider`**: Blocks "it's fixed" claims without a `HEAD`-bound runtime verification receipt.
- **`do-the-git-thing`**: Atomic commit checkpoints, stale-worktree detection, and pre-merge conflict guards.
- **`rat-playtest`**: Adversarial user-POV fuzzing that locks reproducible failures into permanent replay-seed tests.

## Development and Validation

Every pull request and push to `main` runs `tools/validate.py` in GitHub Actions to verify Agent Skills frontmatter, the 250-line `SKILL.md` budget, and all unit tests:

```bash
python3 tools/validate.py
```
