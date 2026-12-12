# xQc Stream Hooks: Why Git Checkpoints and Worktree Fencing Matter

Every quote below comes from xQc's December 10-11, 2026 live Roblox vibe-coding streams (Twitch archive VODs transcribed locally with `faster-whisper small.en`, with exact VOD-clock timestamps and deep links). Each moment maps directly to a deterministic check in `scripts/checkpoint_guard.py`.

## 1. Re-Inventing Atomic Checkpoints from First Principles

- **Source:** [Twitch VOD `2955176565` at `06:34:30`](https://www.twitch.tv/videos/2955176565?t=6h34m30s) (Dec 10, 2026)
- **Quote:**
  > "Going forward I'm scared that we're getting too much stuff done at the same time. I would like to have what we call a checkpoint. I want to save all departments, the car guys, the biome guys, every chat, I want them to all save, right, and load this up onto one instance so I can see where we're at and so I can start giving some feedback."
- **Failure mode:** Parallel agent sessions ("the car guys", "the biome guys") keep piling edits onto an unsaved state with no known-good snapshot to inspect or roll back to.
- **Structural fix (`checkpoint` + `preflight`):** Seal each verified unit into an atomic tagged commit (`checkpoint/<slug>-<short-sha>`) that refuses empty commits, empty files, and conflict markers, then pin that exact `HEAD` SHA before starting the next wave (`principle-sequence-verifiable-units`, `principle-foundational-thinking`).

## 2. Graceful Drain vs. Hard Kill Before Integration

- **Source:** [Twitch VOD `2955176565` at `06:36:25`](https://www.twitch.tv/videos/2955176565?t=6h36m25s) (Dec 10, 2026)
- **Quote:**
  > "No, I don't mean just stop all your work. I just want them to, whenever they're finished with their current task, just take a pause until we resume. There's a big difference. There's a distinction."
- **Failure mode:** Hard-killing mid-flight writers leaves half-edited files, empty stubs, and corrupt state; conversely, integrating while writers are still mutating the same tree causes silent clobbering.
- **Structural fix (Wave Drain -> `checkpoint` -> `conflict-check`):** Let each worker finish its current bounded unit in its own worktree, seal its output with `checkpoint`, confirm clean state across all worktrees with `preflight`, and run non-destructive `conflict-check` across the finished branches before resuming the next wave (`principle-make-operations-idempotent`).

## 3. `"Caveman Discovers Git"` Mid-Swarm

- **Source:** [Twitch VOD `2956082200` at `04:43:33`](https://www.twitch.tv/videos/2956082200?t=4h43m33s) (Dec 11, 2026; clip: [`caveman discovers git`](https://www.twitch.tv/xqc/clip/RelievedSaltyWormArgieB8-0bLRnTMUeQbITNZ1))
- **Quote:**
  > "Is it in the git [Whisper: 'get'] down on that? Oh, what is git? What is git? Oh my god, they're all working."
- **Failure mode:** Fanning out multiple concurrent agents before putting version control, commit checkpoints, and merge gates in place.
- **Structural fix (`preflight`):** Exits `2` on non-git directories or unborn repositories with zero commits, and exits `1` on dirty working trees unless `--allow-dirty` is explicitly passed (`principle-encode-lessons-in-structure`).

## 4. Editing a Stale Instance / `"Wrong Version of the Game"`

- **Source:** [Twitch VOD `2956082200` at `05:57:57`](https://www.twitch.tv/videos/2956082200?t=5h57m57s) (Dec 11, 2026)
- **Quote:**
  > "But it is the wrong version of the game. Whatever, just have fun with it. I can't give a shit. I think he's in the wrong instance for it, then."
- **Failure mode:** An active worker continues editing or testing against a stale checkout that fell behind the base branch, producing wasted tokens and surprise merge conflicts when someone tries to integrate it later.
- **Structural fix (`preflight` + `conflict-check`):** `preflight` compares every worktree's `HEAD` against `--base` (defaulting to the primary worktree's `HEAD`) via `git rev-list --left-right --count` and fails non-zero whenever any worktree is behind. `conflict-check` dry-runs `git merge-tree --write-tree` across branches to surface exact conflicting file paths before any real merge touches the working tree (`principle-separate-before-serializing-shared-state`).
