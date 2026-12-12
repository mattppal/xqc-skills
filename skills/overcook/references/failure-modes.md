# The 6 Overcook Failure Modes

Each failure mode below pairs an authentic moment from xQc's December 8-12, 2026 live Roblox coding streams (Claude Code, Opus 5.5, Fable 5.2, and Codex / Astra 6.3) with the exact engineering anti-pattern, Lauren Tan's (`@poteto`) violated principles, the Poteto Pyramid v2 layer failure, and the deterministic script in `scripts/` that catches it.

---

## 1. Scope Explosion ("Asked for 3, Got 52")

- **The xQc Moment:**
  - *"How many cars is he building? I asked you to do three. How many did you do? 50? 52?!"* — Twitch VOD `2955176565` @ `06:30:39` (Dec 10, 2026)
  - *"Chat, I feel like I got caught up doing exactly what I said I wouldn't, right? And I made the project bigger. I wanted to downsize. I made it too big. It's hard not to get sidetracked when I see all the possibilities I could do."* — YouTube `lPRVpqEhjsA` (auto-captions covering DMCA-muted Dec 9 VOD `2954257006`)
- **What It Looks Like in Engineering:** A ticket asking for one endpoint or three UI states comes back as a 35-file PR touching unrelated modules, introducing speculative configs, and adding 1,200 lines with 0 lines deleted.
- **`@poteto` Principles Violated:**
  - **Laziness Protocol:** Make the smallest change that solves the problem; consolidate decisions into one source of truth.
  - **Subtract Before You Add:** Remove dead weight first, design for observed usage rather than speculative edge cases.
  - **Sequence Work into Verifiable Units:** Small, check-bracketed units beat unbisectable mega-diffs.
- **Poteto Pyramid v2 Diagnosis:** Bloating Layer 1 (Codebase) with unnecessary surface area. Agents imitate existing files, so every speculative file you merge gets copied into future PRs.
- **Mechanical Detection:** `scripts/diff_overcook.py --expected-items N` flags `scope_explosion`, `diff_bloat`, and `no_subtraction_ratio`.
- **The Cut:** Revert every file outside the requested scope. Land deletions first, then ship the smallest slice that passes a real check.

---

## 2. Spec Drift & Unrequested Invention ("Casino -> Mosque")

- **The xQc Moment:**
  - *"Well, did you fucking build a mosque? Bro, I said a casino, not a fucking mosque! Hello! Are we serious?"* — Twitch VOD `2953199074` @ `05:12:07` (Dec 8, 2026)
  - *"The overcook is insane, brother. Channel 6 news. What even is that, man? ... Boat yard in the middle of the city. It's just one boat."* — YouTube `tYfRXRhD23I` (auto-captions covering DMCA-muted `06:05-06:30` of VOD `2953199074`, Dec 8, 2026)
  - *"It overcooked because I made it overcook a little bit... a lot of the details, they just filled it like from its own memory or code... That would be a made-up game that we didn't end up making."* — Twitch VOD `2954257006` @ `01:27:20` (Dec 9, 2026)
- **What It Looks Like in Engineering:** Underspecified requirements combined with unchecked generation produce invented subsystems, unrequested feature flags, compatibility shims, and "helpful" silent fallbacks that change product behavior behind your back.
- **`@poteto` Principles Violated:**
  - **Boundary Discipline:** Validate and parse explicitly at system boundaries; keep internal logic pure and tight to the contract.
  - **Redesign from First Principles:** When requirements change, reshape the core model cleanly instead of bolting on invented subsystems.
  - **Subtract Before You Add:** Cut unrequested machinery before polishing it.
- **Poteto Pyramid v2 Diagnosis:** Missing Layer 1 domain constraints and Layer 2 schema/type contracts let the model hallucinate structure to fill the void.
- **Mechanical Detection:** `scripts/diff_overcook.py` catches unrequested file fan-out (`scope_explosion`), added compatibility shims / suppressions (`compat_shim_or_suppression`), and silent fallback paths (`quiet_fallback`).
- **The Cut:** Delete invented features immediately without sunk-cost guilt ("I don't give a shit. The arena needs to be removed." — VOD `2956082200` @ `05:41:24`). Tighten the boundary schema or type before re-generating.

---

## 3. Comprehension Collapse & Indirection Soup ("Don't Know How to Play My Own Game")

- **The xQc Moment:**
  - *"Yeah, I slopped this AI so badly that I don't know how to play my own game."* — Twitch VOD `2954257006` @ `07:00:16` (Dec 9, 2026)
  - *"Functionality guys. I have a big problem. I think that the game sucks currently. I think we're getting lost in too many ideas and we're overcooking it... It doesn't seem cohesive anymore."* — YouTube `lPRVpqEhjsA` (Dec 9 VOD `2954257006`)
- **What It Looks Like in Engineering:** Single-caller wrappers, pass-through helper layers, single-implementation adapters, hidden mutable state, and narrating comments that turn a 40-line module into a 6-file maze nobody can trace in 30 seconds.
- **`@poteto` Principles Violated:**
  - **Minimize Reader Load:** Count layers between question and answer, and hidden state in the reader's head. Collapse wrappers with one caller, adapters with no second implementation, and pass-through methods. A new reader should answer "where does X come from?" and "what can change X?" in under 30 seconds.
  - **Laziness Protocol:** Fewer direct lines beat "elegant" boilerplate.
- **Poteto Pyramid v2 Diagnosis:** Corrupted Layer 1 (Codebase) drives up Layer 5 (Human Review) cost because reviewers cannot tell what code actually executes.
- **Mechanical Detection:** `scripts/diff_overcook.py` uses Python AST inspection and JS/TS pattern matching to flag `single_caller_wrapper` functions and `comment_slop` density.
- **The Cut:** Inline every pass-through wrapper with one caller, shrink mutable state scope (returns over mutations, locals over fields), and delete comments that narrate obvious code.

---

## 4. Prose Tax & Superstitious Prompt Rituals ("Make No Mistake")

- **The xQc Moment:**
  - *"Don't forget to add 'make no mistake' at the end of every prompt."* — Twitch VOD `2953199074` @ `04:13:18` (Dec 8, 2026)
  - *"Oh, it has to remember the whole chat from top to bottom. Chat, doesn't that cause a mass amalgamation of dog shit? Through all the twists and turns, don't you have to shave off like some of the toxic waste from all this?"* — YouTube `lPRVpqEhjsA` (Dec 9 VOD `2954257006`)
- **What It Looks Like in Engineering:** Dumping every past bug fix as another bullet in `AGENTS.md`, `CLAUDE.md`, `.cursor/rules`, or 400-line `SKILL.md` files. Always-on prompt files swell to thousands of tokens on turn 1, silently go stale when files move, and rely on model compliance instead of deterministic checks.
- **`@poteto` Principles Violated:**
  - **Encode Lessons in Structure:** The second time you write an instruction, encode it as a lint, type, metadata flag, runtime check, or script. Corollary: if a structural fix exists, delete the prose; the instruction is the symptom.
  - **Subtract Before You Add:** Prune redundant rules and dead file references.
- **Poteto Pyramid v2 Diagnosis:** Investing at Layer 4 (Prose) instead of Layers 1-2 (Codebase, Types, Lints, Tests). Lauren notes Layer 4 prose is "hella expensive": it burns context every session, rots silently, and demands re-evaluation on every new model.
- **Mechanical Detection:** `scripts/prose_tax.py` measures always-on token tax, flags `skill_over_budget` (>250 lines), detects `stale_path_reference` links that no longer exist on disk, flags `repeated_imperative_rule` clusters written 2+ times, and calls out `unencoded_prose_heavy` repos with prose rules but zero enforcers.
- **The Cut:** Turn repeated rules into lints, types, or tests, delete the prose bullets, fix or remove stale paths, and keep always-on files thin.

---

## 5. Premature Software Factory / The "Buy-Hard" Trap ($500 Burn Without Verification)

- **The xQc Moment:**
  - *"Overcooking. Overcooking. OVERCOOKING. Oh my god... Credits check... Yeah, that was— oh, that was 500 bucks. Jesus. Oh fuck, buddy. This is overcooked. There's way too many things. It is so cluttered."* → *"I think that we scrap the whole project and we do a small zone by zone."* — YouTube `tYfRXRhD23I` (DMCA-muted `06:05-06:30` of VOD `2953199074`, Dec 8, 2026)
  - *"Anyway, the total bill today was about two thousand bucks. No, actually, it's 1.9k."* — Twitch VOD `2954257006` @ `06:54:05` (Dec 9, 2026)
- **What It Looks Like in Engineering:** Setting up cron agent loops, webhook PR bots, or multi-agent orchestrators on a repo that does not yet have a passing single-command test suite, CI gate, or runtime verification check. Lauren calls this the **"buy-hard" trap** (buying a $5,000 tennis racket before learning to hit a forehand): automating a slop inner loop only produces more slop faster.
- **`@poteto` Principles Violated:**
  - **Build the Lever:** Build the smallest deterministic check or script that proves the job, never a premature framework.
  - **Prove It Works:** Verification must precede throughput scaling.
- **Poteto Pyramid v2 Diagnosis:** Scaling automation on top of empty Layers 2-3 (no static checks, no tests, no runtime verification).
- **Mechanical Detection:** `scripts/factory_readiness.py` audits tests, static checks, CI gates, and Layer 3 verification harnesses, and outputs `PREMATURE_FACTORY` whenever automation/orchestration scaffolding exists without solid Layers 2-3 verification.
- **The Cut:** Delete or pause premature orchestration scaffolding. Mute the word "software factory" until the single-agent inner loop verifies its own output end-to-end and can stop the line.

---

## 6. Band-Aid Fix Loops & Fake "Fixed" Claims (The Game Boy Pocket Rule)

- **The xQc Moment:**
  - *"When I was young, okay? We had something called a Game Boy Pocket... it used triple-A batteries, okay? But there was a volume slider on this piece of shit. A device from the 1900s, okay, had a volume slider! How come this trillion dollar company 30 years later can't add a goddamn slider for the notifications?"* — Twitch VOD `2956082200` @ `06:12:11` (Dec 11, 2026)
  - *"I received a notification which I asked you to mute, right? You said they were muted, right? And I told you, if you want to push one, do the boop. I heard the notification AND the boop later on, how does that make sense?"* — Twitch VOD `2956082200` @ `06:15:05` (Dec 11, 2026)
- **What It Looks Like in Engineering:** Three, four, five consecutive `fix:` commits patching symptoms in the same file, adding `except Exception: pass` or fallback guards to hide corrupt state, and declaring "fixed" because the build compiled or a mock-heavy test passed.
- **`@poteto` Principles Violated:**
  - **Attack the Premise:** When 2+ fixes sharing one premise fail the same gate, stop fixing. Write the shared premise in one sentence and test it directly before writing another line.
  - **Fix Root Causes:** Trace each symptom to the first wrong decision; never hide impossible states with guards, retries, or swallowed errors.
  - **Prove It Works & Test Behavior, Not Implementation:** Verify directly against the real observable behavior, not a proxy or self-report.
- **Poteto Pyramid v2 Diagnosis:** Missing Layer 3 (Runtime Verification) and weak Layer 2 behavioral tests let false premises survive across multiple commits.
- **Mechanical Detection:** `scripts/diff_overcook.py` scans recent `git log` for `premise_loop` (files hit by 3+ recent fix/patch/workaround commits) and flags `quiet_fallback` silent error swallowing.
- **The Cut:** Freeze patching. Write down the shared premise, run a direct observation or failing behavioral test that falsifies it, remove every masking fallback guard, and fix the root cause once.
