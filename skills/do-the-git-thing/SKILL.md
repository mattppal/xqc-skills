---
name: do-the-git-thing
description: Layer 1 and Layer 2 git checkpointing, SHA-pinned worktree fencing, and non-destructive pre-merge conflict guard for multi-agent coding. Anchored in xQc's Dec 2026 "caveman discovers git", "I want what we call a checkpoint", and "wrong version of the game" stream moments to teach Lauren Tan's (@poteto) principles and Poteto Pyramid v2 Layers 1-2 as the prerequisite for megaswarm and software factories. Use whenever preparing a repo for parallel agents or worktrees, verifying clean/fresh worktrees before a wave, cutting an atomic rollback checkpoint, or dry-run checking worker branches for merge conflicts before integrating.
compatibility: Requires Python 3.10+ (stdlib only) and git 2.38+ (for merge-tree --write-tree).
---

# Do the Git Thing

> "Going forward I'm scared that we're getting too much stuff done at the same time. I would like to have what we call a checkpoint."
> "Oh, what is git? What is git? Oh my god, they're all working."
> "But it is the wrong version of the game... I think he's in the wrong instance for it, then."
> (xQc, Twitch VOD `2955176565` at `06:34:30`, VOD `2956082200` at `04:43:33` and `05:57:57`)

Multi-agent runs fail in predictable git ways long before the code logic fails: workers start on a dirty tree, drift onto stale checkouts behind `main`, clobber shared uncommitted files, or commit conflict markers and empty stubs that poison every downstream branch.

**xQc is the hook. Poteto Pyramid v2 Layers 1 and 2 are the payload.** Instructions in prompts are not concurrency control. This skill moves git safety out of Layer 4 prose into deterministic Layer 1 isolation and Layer 2 checks via `scripts/checkpoint_guard.py`.

## Poteto Pyramid v2 Layers 1-2 and Principles

| Pyramid Layer | Principle | Structural Rule Enforced |
| :--- | :--- | :--- |
| **Layer 1: Codebase & State Isolation** | `principle-separate-before-serializing-shared-state` | Give every parallel worker its own branch and git worktree; fail hard when two worktrees carry uncommitted edits to the same file. |
| **Layer 1: Foundational Scaffold** | `principle-foundational-thinking` | Pin exact `HEAD` SHAs and clean git checkpoints before building features or launching `megaswarm` waves. |
| **Layer 2: Deterministic Gates** | `principle-sequence-verifiable-units` | Bracket every unit of work: preflight clean state, edit one slice, verify, cut an atomic checkpoint, drain writers, then check conflicts before merging. |
| **Layer 2: Idempotent Recovery** | `principle-make-operations-idempotent` | Pin deterministic rollback SHAs and tags (`checkpoint/<slug>-<short-sha>`) and run non-destructive conflict checks so retries never corrupt the working tree. |
| **Layer 4 -> Layer 2 Elevator** | `principle-encode-lessons-in-structure` | Enforce cleanliness, staleness, conflict-marker refusal, and dry-run merge checks in `scripts/checkpoint_guard.py` instead of nagging agents in prose. |

Read `references/poteto-pyramid-and-megaswarm.md` for how these gates feed `megaswarm` and software factories. Read `references/xqc-stream-hooks.md` for the verified Dec 2026 VOD timestamps and quotes.

## Prerequisite for Megaswarm and Software Factories

A software factory is a trigger and a verified loop, and `megaswarm` scales that loop across parallel waves. Scaling without isolated worktrees and atomic checkpoints multiplies blast radius instead of throughput:
1. Without a pinned checkpoint commit, a bad wave cannot be rolled back cleanly.
2. Without worktree fencing, concurrent writers collide on shared files or edit a stale instance behind the base branch.
3. Without a dry-run conflict check, integrating worker branches dumps unresolved markers into the main tree.

## Deterministic Workflow (`scripts/checkpoint_guard.py`)

Run all three subcommands at the matching phase boundary. Exit codes are strict across every subcommand: `0` = pass, `1` = guard tripped, `2` = bad arguments, non-git directory, missing ref, unborn `HEAD`, or unsupported git version (zero quiet fallbacks).

### 1. Preflight Before Spawning or Advancing a Wave

Verify clean status, untracked files, exact `HEAD` SHA, active `git worktree list` entries, worktree staleness against the base branch, and shared uncommitted edits across worktrees:

```bash
python3 skills/do-the-git-thing/scripts/checkpoint_guard.py preflight --repo . --base main
python3 skills/do-the-git-thing/scripts/checkpoint_guard.py preflight --repo . --base main --json
```

- Exits `1` if the target tree is dirty (unless `--allow-dirty` is passed explicitly), if any active worktree is behind `--base` (default: primary worktree `HEAD`), if two worktrees share uncommitted edits to the same path, or if unmerged/prunable worktree state exists.
- Pin the reported `head_sha` into every worker brief and `megaswarm` manifest so no worker edits a stale checkout.

### 2. Cut an Atomic Checkpoint After Each Verified Unit

Drain active workers when they finish their current task ("take a pause until we resume", VOD `2955176565` at `06:36:25`), verify the unit, and seal a rollback-ready commit and tag:

```bash
python3 skills/do-the-git-thing/scripts/checkpoint_guard.py checkpoint \
  --repo . \
  --label wave-1 \
  --message "verified car physics slice"
```

- Refuses (exit `1`) before staging or committing if there are zero changes, unmerged index entries, any 0-byte or whitespace-only file, any git conflict markers (`<<<<<<<`, `>>>>>>>`), or an already-existing `--tag`.
- Outputs the pinned 40-char `checkpoint_sha`, tag (`checkpoint/<slug>-<short-sha>` unless `--tag` or `--no-tag`), and exact rollback command (`git reset --hard <sha>`).
- Pass `--paths file1 file2` to checkpoint a narrow slice without sweeping unrelated edits.

### 3. Dry-Run Conflict Check Before Integrating Parallel Branches

Test two or more worker branches (plus optional `--base`) with `git merge-tree --write-tree` before running any real merge or rebase:

```bash
python3 skills/do-the-git-thing/scripts/checkpoint_guard.py conflict-check \
  --repo . \
  --base main \
  worker-cars worker-biomes worker-audio
```

- Checks every pair non-destructively against the git object database without mutating the working tree, index, or `HEAD`.
- Prints every conflicting branch pair and exact conflicting file path, exiting `1` on any conflict.
- Requires git 2.38+ (`git merge-tree --write-tree`); exits `2` with an explicit upgrade message on older git instead of falling back to a mutating merge.

## Multi-Agent Worktree Fencing Recipe

1. Run `preflight --base main` on the main checkout; fix or commit any drift first.
2. Create one isolated branch and worktree per parallel worker from the pinned `HEAD` SHA:

```bash
git worktree add -b worker-cars ../wt-worker-cars <pinned-sha>
git worktree add -b worker-biomes ../wt-worker-biomes <pinned-sha>
```

3. Inside each worktree, bracket every verified slice with `checkpoint --label <slice> --message "<what passed>"`.
4. After draining workers, run `preflight --base main` to confirm no worktree fell behind or shares dirty edits, then run `conflict-check --base main worker-cars worker-biomes`.
5. Only after `conflict-check` exits `0`, integrate the clean branches and remove finished worktrees with `git worktree remove`.

## References

- `references/poteto-pyramid-and-megaswarm.md`: Poteto Pyramid v2 Layers 1-2 mapping, Lauren's principles, and how `do-the-git-thing` serves as the prerequisite to `megaswarm` and software factories.
- `references/xqc-stream-hooks.md`: Verified December 2026 xQc Twitch VOD timestamps, verbatim quotes, and the git failure mode each moment illustrates.
