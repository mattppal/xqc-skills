#!/usr/bin/env python3
"""Deterministic git checkpointing, SHA-pinned worktree fencing, and dry-run conflict guard.

Zero external dependencies (Python 3.10+ stdlib only).
Encodes Layer 1 and Layer 2 Poteto Pyramid v2 invariants as executable git gates:
  - preflight:      clean/dirty status, untracked files, HEAD SHA, worktree staleness,
                    and shared uncommitted edit detection across active worktrees.
  - checkpoint:     atomic labeled/tagged checkpoint commit refusing empty commits,
                    empty files, unmerged entries, and conflict markers.
  - conflict-check: non-destructive dry-run merge conflict check across 2+ refs via
                    `git merge-tree --write-tree` without mutating the working tree.

Exit codes:
  0 = pass / clean / checkpoint created / no conflicts
  1 = guard tripped (dirty, stale worktree, shared edits, empty/marker refusal, conflicts)
  2 = invalid CLI arguments, non-git directory, missing ref, unborn HEAD, or git < 2.38
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


MIN_MERGE_TREE_VERSION = (2, 38)
CONFLICT_START_RE = re.compile(rb"^<{7}(?:[ \t].*)?$")
CONFLICT_END_RE = re.compile(rb"^>{7}(?:[ \t].*)?$")
CONFLICT_DIFF3_RE = re.compile(rb"^\|{7}(?:[ \t].*)?$")
CONFLICT_SEP_RE = re.compile(rb"^={7}$")
GIT_VERSION_RE = re.compile(r"git version (\d+)\.(\d+)(?:\.(\d+))?")
SLUG_BAD_RE = re.compile(r"[^a-z0-9._-]+")
UNMERGED_CODES = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}


class GuardUsageError(Exception):
    """Raised for invalid arguments, non-git paths, missing refs, or unsupported git."""


def run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def parse_git_version(version_output: str) -> tuple[int, int, int] | None:
    match = GIT_VERSION_RE.search(version_output)
    if not match:
        return None
    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3)) if match.group(3) is not None else 0
    return (major, minor, patch)


def get_git_version(repo: Path) -> tuple[int, int, int]:
    proc = run_git(repo, ["--version"])
    if proc.returncode != 0:
        raise GuardUsageError(f"failed to run git --version: {proc.stderr.strip()}")
    parsed = parse_git_version(proc.stdout)
    if parsed is None:
        raise GuardUsageError(f"unable to parse git version from: {proc.stdout.strip()!r}")
    return parsed


def ensure_git_repo(repo_arg: str) -> Path:
    repo = Path(repo_arg).expanduser()
    if not repo.exists():
        raise GuardUsageError(f"path does not exist: {repo_arg}")
    if not repo.is_dir():
        raise GuardUsageError(f"path is not a directory: {repo_arg}")
    probe = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if probe.returncode != 0 or probe.stdout.strip().lower() != "true":
        detail = probe.stderr.strip() or "not inside a git working tree"
        raise GuardUsageError(f"{repo_arg}: {detail}")
    top = run_git(repo, ["rev-parse", "--show-toplevel"])
    if top.returncode != 0 or not top.stdout.strip():
        raise GuardUsageError(f"{repo_arg}: failed to resolve git repository root")
    return Path(top.stdout.strip()).resolve()


def resolve_commit_sha(repo: Path, ref: str) -> str:
    proc = run_git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"cannot resolve ref {ref!r} to a commit"
        raise GuardUsageError(f"invalid ref {ref!r}: {detail}")
    return proc.stdout.strip()


def current_branch_name(repo: Path) -> str:
    proc = run_git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return "DETACHED"


def parse_porcelain_status(raw: str) -> dict[str, list[str]]:
    """Parse `git status --porcelain=v1 -z -uall` output into path buckets."""
    dirty_files: list[str] = []
    untracked_files: list[str] = []
    unmerged_files: list[str] = []
    deleted_files: list[str] = []
    staged_files: list[str] = []

    entries = raw.split("\x00")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        if len(entry) < 4 or entry[2] != " ":
            continue
        code = entry[:2]
        x_code, y_code = code[0], code[1]
        path = entry[3:]

        if x_code in {"R", "C"} or y_code in {"R", "C"}:
            # Next NUL-delimited field is the source path for renames/copies.
            if i < len(entries):
                i += 1

        if code == "??":
            untracked_files.append(path)
            continue

        if code in UNMERGED_CODES or x_code == "U" or y_code == "U":
            unmerged_files.append(path)
            dirty_files.append(path)
            continue

        dirty_files.append(path)
        if x_code not in {" ", "?"}:
            staged_files.append(path)
        if y_code == "D" or (x_code == "D" and y_code == " "):
            deleted_files.append(path)

    return {
        "dirty_files": sorted(set(dirty_files)),
        "untracked_files": sorted(set(untracked_files)),
        "unmerged_files": sorted(set(unmerged_files)),
        "deleted_files": sorted(set(deleted_files)),
        "staged_files": sorted(set(staged_files)),
    }


def inspect_worktree_status(wt_path: Path) -> dict[str, list[str]]:
    proc = run_git(wt_path, ["status", "--porcelain=v1", "-z", "-uall"])
    if proc.returncode != 0:
        raise GuardUsageError(
            f"git status failed in {wt_path}: {proc.stderr.strip() or 'unknown error'}"
        )
    return parse_porcelain_status(proc.stdout)


def parse_worktree_list(raw: str) -> list[dict[str, Any]]:
    worktrees: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            worktrees.append(current)
            current = None

    for line in raw.splitlines():
        if not line.strip():
            flush()
            continue
        if line.startswith("worktree "):
            flush()
            wt_path = Path(line[len("worktree ") :].strip())
            current = {
                "path": str(wt_path.resolve()) if wt_path.exists() else str(wt_path),
                "head_sha": None,
                "branch": "DETACHED",
                "is_bare": False,
                "locked": False,
                "prunable": False,
            }
        elif current is not None:
            if line.startswith("HEAD "):
                sha = line[len("HEAD ") :].strip()
                current["head_sha"] = None if set(sha) == {"0"} else sha
            elif line.startswith("branch "):
                ref = line[len("branch ") :].strip()
                prefix = "refs/heads/"
                current["branch"] = ref[len(prefix) :] if ref.startswith(prefix) else ref
            elif line == "bare":
                current["is_bare"] = True
                current["branch"] = "BARE"
            elif line == "detached":
                current["branch"] = "DETACHED"
            elif line.startswith("locked"):
                current["locked"] = True
            elif line.startswith("prunable"):
                current["prunable"] = True
    flush()
    return worktrees


def compute_behind_ahead(repo: Path, base_sha: str, head_sha: str) -> tuple[int, int]:
    proc = run_git(repo, ["rev-list", "--left-right", "--count", f"{base_sha}...{head_sha}"])
    if proc.returncode != 0:
        raise GuardUsageError(
            f"failed to compare {base_sha[:12]}...{head_sha[:12]}: {proc.stderr.strip()}"
        )
    parts = proc.stdout.strip().split()
    if len(parts) != 2:
        raise GuardUsageError(f"unexpected rev-list --count output: {proc.stdout!r}")
    behind = int(parts[0])
    ahead = int(parts[1])
    return behind, ahead


def run_preflight(
    repo_arg: str,
    *,
    base_ref: str | None = None,
    allow_dirty: bool = False,
) -> tuple[int, dict[str, Any]]:
    repo = ensure_git_repo(repo_arg)
    head_sha = resolve_commit_sha(repo, "HEAD")
    branch = current_branch_name(repo)

    wt_proc = run_git(repo, ["worktree", "list", "--porcelain"])
    if wt_proc.returncode != 0:
        raise GuardUsageError(f"git worktree list failed: {wt_proc.stderr.strip()}")
    raw_worktrees = parse_worktree_list(wt_proc.stdout)

    if base_ref is not None:
        resolved_base_ref = base_ref
        base_sha = resolve_commit_sha(repo, base_ref)
    else:
        primary = next((wt for wt in raw_worktrees if not wt["is_bare"] and wt["head_sha"]), None)
        if primary is not None:
            resolved_base_ref = (
                primary["branch"]
                if primary["branch"] not in {"DETACHED", "BARE"}
                else primary["head_sha"][:12]
            )
            base_sha = primary["head_sha"]
        else:
            resolved_base_ref = branch if branch != "DETACHED" else head_sha[:12]
            base_sha = head_sha

    target_status = inspect_worktree_status(repo)
    is_dirty = bool(target_status["dirty_files"] or target_status["untracked_files"])

    enriched_worktrees: list[dict[str, Any]] = []
    uncommitted_owners: dict[str, list[str]] = defaultdict(list)
    stale_worktrees: list[dict[str, Any]] = []
    prunable_worktrees: list[str] = []
    unmerged_worktrees: list[dict[str, Any]] = []

    repo_resolved = str(repo.resolve())

    for wt in raw_worktrees:
        wt_path = Path(wt["path"])
        exists = wt_path.is_dir()
        is_current = str(wt_path.resolve()) == repo_resolved if exists else False

        wt_dirty_files: list[str] = []
        wt_untracked: list[str] = []
        wt_unmerged: list[str] = []
        wt_dirty = False
        behind = 0
        ahead = 0
        stale = False

        if not wt["is_bare"]:
            if not exists or wt["prunable"]:
                prunable_worktrees.append(wt["path"])
            else:
                st = target_status if is_current else inspect_worktree_status(wt_path)
                wt_dirty_files = st["dirty_files"]
                wt_untracked = st["untracked_files"]
                wt_unmerged = st["unmerged_files"]
                wt_dirty = bool(wt_dirty_files or wt_untracked)
                for rel_path in sorted(set(wt_dirty_files) | set(wt_untracked)):
                    uncommitted_owners[rel_path].append(wt["path"])
                if wt_unmerged:
                    unmerged_worktrees.append({"path": wt["path"], "files": wt_unmerged})

            if wt["head_sha"] is not None:
                behind, ahead = compute_behind_ahead(repo, base_sha, wt["head_sha"])
                stale = behind > 0

        entry = {
            "path": wt["path"],
            "head_sha": wt["head_sha"],
            "branch": wt["branch"],
            "is_current": is_current,
            "is_bare": wt["is_bare"],
            "exists": exists,
            "prunable": wt["prunable"],
            "dirty": wt_dirty,
            "dirty_files": wt_dirty_files,
            "untracked_files": wt_untracked,
            "unmerged_files": wt_unmerged,
            "behind_base": behind,
            "ahead_base": ahead,
            "stale": stale,
        }
        enriched_worktrees.append(entry)
        if stale:
            stale_worktrees.append(
                {
                    "path": wt["path"],
                    "branch": wt["branch"],
                    "head_sha": wt["head_sha"],
                    "behind_base": behind,
                }
            )

    shared_uncommitted = {
        rel_path: owners
        for rel_path, owners in sorted(uncommitted_owners.items())
        if len(owners) >= 2
    }

    failures: list[str] = []
    if is_dirty and not allow_dirty:
        failures.append(
            f"working tree is dirty ({len(target_status['dirty_files'])} tracked, "
            f"{len(target_status['untracked_files'])} untracked); commit a checkpoint or pass --allow-dirty"
        )
    if stale_worktrees:
        stale_desc = ", ".join(
            f"{w['path']} ({w['branch']}, behind {resolved_base_ref} by {w['behind_base']})"
            for w in stale_worktrees
        )
        failures.append(f"stale worktree(s) behind {resolved_base_ref}: {stale_desc}")
    if shared_uncommitted:
        shared_desc = ", ".join(
            f"{rel} ({len(owners)} worktrees)" for rel, owners in shared_uncommitted.items()
        )
        failures.append(f"shared uncommitted edits across worktrees: {shared_desc}")
    if unmerged_worktrees:
        unmerged_desc = ", ".join(
            f"{u['path']} ({', '.join(u['files'])})" for u in unmerged_worktrees
        )
        failures.append(f"unmerged conflict entries present: {unmerged_desc}")
    if prunable_worktrees:
        failures.append(
            f"prunable/missing worktree registration(s): {', '.join(prunable_worktrees)} "
            "(run `git worktree prune`)"
        )

    ok = len(failures) == 0
    report: dict[str, Any] = {
        "command": "preflight",
        "ok": ok,
        "status": "CLEAN" if (ok and not is_dirty) else ("DIRTY_ALLOWED" if ok else "FAIL"),
        "repo": repo_resolved,
        "branch": branch,
        "head_sha": head_sha,
        "base_ref": resolved_base_ref,
        "base_sha": base_sha,
        "is_dirty": is_dirty,
        "allow_dirty": allow_dirty,
        "dirty_files": target_status["dirty_files"],
        "untracked_files": target_status["untracked_files"],
        "unmerged_files": target_status["unmerged_files"],
        "worktrees": enriched_worktrees,
        "stale_worktrees": stale_worktrees,
        "shared_uncommitted_edits": shared_uncommitted,
        "prunable_worktrees": prunable_worktrees,
        "failures": failures,
    }
    return (0 if ok else 1), report


def slugify_label(text: str) -> str:
    lowered = text.strip().lower()
    slug = SLUG_BAD_RE.sub("-", lowered).strip("-.")
    return slug[:48] if slug else "snap"


def inspect_file_for_hazards(file_path: Path) -> tuple[bool, list[int]]:
    """Return (is_empty, conflict_marker_line_numbers) for an on-disk file."""
    raw = file_path.read_bytes()
    if len(raw) == 0:
        return True, []

    # Treat files with NUL bytes as binary: non-empty binary files have no text markers.
    if b"\x00" in raw:
        return False, []

    if not raw.strip():
        return True, []

    marker_lines: list[int] = []
    has_start_or_end = False
    diff3_lines: list[int] = []
    sep_lines: list[int] = []

    for lineno, line in enumerate(raw.splitlines(), start=1):
        stripped_cr = line.rstrip(b"\r")
        if CONFLICT_START_RE.match(stripped_cr) or CONFLICT_END_RE.match(stripped_cr):
            marker_lines.append(lineno)
            has_start_or_end = True
        elif CONFLICT_DIFF3_RE.match(stripped_cr):
            diff3_lines.append(lineno)
        elif CONFLICT_SEP_RE.match(stripped_cr):
            sep_lines.append(lineno)

    if has_start_or_end:
        marker_lines.extend(diff3_lines)
        marker_lines.extend(sep_lines)
        marker_lines = sorted(set(marker_lines))

    return False, marker_lines


def run_checkpoint(
    repo_arg: str,
    *,
    label: str | None = None,
    message: str | None = None,
    tag_name: str | None = None,
    no_tag: bool = False,
    paths: list[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    repo = ensure_git_repo(repo_arg)
    # Require at least one commit so HEAD exists cleanly for checkpoint chains.
    parent_sha = resolve_commit_sha(repo, "HEAD")
    branch = current_branch_name(repo)

    label_clean = label.strip() if label is not None else ""
    message_clean = message.strip() if message is not None else ""
    if not label_clean and not message_clean:
        raise GuardUsageError("checkpoint requires --label and/or --message")

    slug = slugify_label(label_clean or message_clean)
    if label_clean and message_clean:
        commit_msg = f"checkpoint({slug}): {message_clean}"
    elif label_clean:
        commit_msg = f"checkpoint({slug})"
    elif message_clean.lower().startswith("checkpoint"):
        commit_msg = message_clean
    else:
        commit_msg = f"checkpoint: {message_clean}"

    if tag_name is not None and no_tag:
        raise GuardUsageError("cannot combine --tag with --no-tag")

    if tag_name is not None:
        tag_clean = tag_name.strip()
        if not tag_clean:
            raise GuardUsageError("--tag cannot be empty")
        fmt_check = run_git(repo, ["check-ref-format", f"refs/tags/{tag_clean}"])
        if fmt_check.returncode != 0:
            raise GuardUsageError(f"invalid git tag name: {tag_clean!r}")
        exists_check = run_git(repo, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag_clean}"])
        if exists_check.returncode == 0:
            return 1, {
                "command": "checkpoint",
                "ok": False,
                "repo": str(repo),
                "branch": branch,
                "parent_sha": parent_sha,
                "checkpoint_sha": None,
                "tag": tag_clean,
                "failures": [
                    f"tag {tag_clean!r} already exists at {exists_check.stdout.strip()[:12]}; "
                    "choose a new tag name instead of overwriting history"
                ],
            }
    else:
        tag_clean = None

    status = inspect_worktree_status(repo)
    failures: list[str] = []

    if status["unmerged_files"]:
        failures.append(
            f"unmerged conflict entries in index: {', '.join(status['unmerged_files'])}"
        )

    candidate_paths: list[str] = []
    if paths:
        normalized_paths: list[str] = []
        for raw_p in paths:
            if not raw_p.strip():
                raise GuardUsageError("--paths entries cannot be empty")
            p_obj = Path(raw_p)
            resolved = (repo / p_obj).resolve() if not p_obj.is_absolute() else p_obj.resolve()
            try:
                rel = resolved.relative_to(repo).as_posix()
            except ValueError as exc:
                raise GuardUsageError(f"path {raw_p!r} is outside repository {repo}") from exc
            if not resolved.exists() and rel not in set(status["dirty_files"]):
                raise GuardUsageError(f"path does not exist in repo or working diff: {raw_p!r}")
            normalized_paths.append(rel)

        changed_pool = set(status["dirty_files"]) | set(status["untracked_files"])
        candidate_paths = sorted(
            (set(normalized_paths) & changed_pool) | set(status["staged_files"])
        )
        # Include any directory arguments by matching changed files underneath them.
        for rel in normalized_paths:
            prefix = f"{rel}/"
            for item in changed_pool:
                if item.startswith(prefix):
                    candidate_paths.append(item)
        candidate_paths = sorted(set(candidate_paths))
    else:
        candidate_paths = sorted(set(status["dirty_files"]) | set(status["untracked_files"]))

    if not candidate_paths:
        failures.append("nothing to commit; refusing empty checkpoint commit")

    empty_files: list[str] = []
    conflict_files: dict[str, list[int]] = {}
    deleted_set = set(status["deleted_files"])

    for rel in candidate_paths:
        full_path = repo / rel
        if not full_path.exists():
            if rel in deleted_set:
                continue
            continue
        if full_path.is_dir() or full_path.is_symlink():
            continue
        is_empty, marker_lines = inspect_file_for_hazards(full_path)
        if is_empty:
            empty_files.append(rel)
        if marker_lines:
            conflict_files[rel] = marker_lines

    if empty_files:
        failures.append(f"refusing empty file(s) in checkpoint: {', '.join(empty_files)}")
    if conflict_files:
        detail = ", ".join(
            f"{rel} (line(s) {', '.join(str(n) for n in lines)})"
            for rel, lines in sorted(conflict_files.items())
        )
        failures.append(f"conflict markers detected before commit: {detail}")

    if failures:
        return 1, {
            "command": "checkpoint",
            "ok": False,
            "repo": str(repo),
            "branch": branch,
            "parent_sha": parent_sha,
            "checkpoint_sha": None,
            "tag": tag_clean,
            "empty_files": empty_files,
            "conflict_marker_files": conflict_files,
            "failures": failures,
        }

    # Stage candidate paths atomically only after every pre-commit check passed.
    if paths:
        stage_proc = run_git(repo, ["add", "--", *paths])
    else:
        stage_proc = run_git(repo, ["add", "-A"])
    if stage_proc.returncode != 0:
        raise GuardUsageError(f"git add failed: {stage_proc.stderr.strip()}")

    # Verify staged diff is genuinely non-empty (e.g. mode/CRLF-only no-op).
    diff_check = run_git(repo, ["diff", "--cached", "--quiet"])
    if diff_check.returncode == 0:
        return 1, {
            "command": "checkpoint",
            "ok": False,
            "repo": str(repo),
            "branch": branch,
            "parent_sha": parent_sha,
            "checkpoint_sha": None,
            "tag": tag_clean,
            "empty_files": [],
            "conflict_marker_files": {},
            "failures": ["staged diff is empty; refusing empty checkpoint commit"],
        }

    commit_proc = run_git(repo, ["commit", "-m", commit_msg])
    if commit_proc.returncode != 0:
        detail = commit_proc.stderr.strip() or commit_proc.stdout.strip() or "git commit failed"
        return 1, {
            "command": "checkpoint",
            "ok": False,
            "repo": str(repo),
            "branch": branch,
            "parent_sha": parent_sha,
            "checkpoint_sha": None,
            "tag": tag_clean,
            "empty_files": [],
            "conflict_marker_files": {},
            "failures": [f"git commit failed: {detail}"],
        }

    checkpoint_sha = resolve_commit_sha(repo, "HEAD")

    created_tag: str | None = None
    if not no_tag:
        created_tag = tag_clean or f"checkpoint/{slug}-{checkpoint_sha[:8]}"
        tag_proc = run_git(repo, ["tag", created_tag, checkpoint_sha])
        if tag_proc.returncode != 0:
            detail = tag_proc.stderr.strip() or f"failed to create tag {created_tag!r}"
            return 1, {
                "command": "checkpoint",
                "ok": False,
                "repo": str(repo),
                "branch": branch,
                "parent_sha": parent_sha,
                "checkpoint_sha": checkpoint_sha,
                "tag": created_tag,
                "failures": [f"commit created at {checkpoint_sha}, but git tag failed: {detail}"],
            }

    committed_proc = run_git(
        repo, ["diff-tree", "--no-commit-id", "--name-only", "-r", checkpoint_sha]
    )
    committed_files = (
        sorted(line.strip() for line in committed_proc.stdout.splitlines() if line.strip())
        if committed_proc.returncode == 0
        else candidate_paths
    )

    return 0, {
        "command": "checkpoint",
        "ok": True,
        "repo": str(repo),
        "branch": branch,
        "parent_sha": parent_sha,
        "checkpoint_sha": checkpoint_sha,
        "tag": created_tag,
        "message": commit_msg,
        "files_committed": committed_files,
        "rollback_cmd": f"git reset --hard {checkpoint_sha}",
        "failures": [],
    }


def check_merge_tree_pair(
    repo: Path,
    ref_a: str,
    sha_a: str,
    ref_b: str,
    sha_b: str,
) -> dict[str, Any]:
    proc = run_git(
        repo,
        ["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", ref_a, ref_b],
    )
    if proc.returncode == 0:
        tokens = [tok for tok in proc.stdout.split("\x00") if tok]
        tree_sha = tokens[0] if tokens else None
        return {
            "ref_a": ref_a,
            "sha_a": sha_a,
            "ref_b": ref_b,
            "sha_b": sha_b,
            "clean": True,
            "tree_sha": tree_sha,
            "conflicting_files": [],
        }

    if proc.returncode == 1:
        tokens = [tok for tok in proc.stdout.split("\x00") if tok]
        tree_sha = tokens[0] if tokens else None
        conflicts = sorted(set(tokens[1:]))
        return {
            "ref_a": ref_a,
            "sha_a": sha_a,
            "ref_b": ref_b,
            "sha_b": sha_b,
            "clean": False,
            "tree_sha": tree_sha,
            "conflicting_files": conflicts,
        }

    stderr = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
    lowered = stderr.lower()
    if "unknown option" in lowered or "usage: git merge-tree" in lowered:
        raise GuardUsageError(
            "git merge-tree --write-tree is unsupported by this git binary "
            "(requires git 2.38+); refusing to fall back to a mutating merge"
        )
    raise GuardUsageError(f"git merge-tree failed for ({ref_a}, {ref_b}): {stderr}")


def run_conflict_check(
    repo_arg: str,
    refs: list[str],
    *,
    base_ref: str | None = None,
) -> tuple[int, dict[str, Any]]:
    if len(refs) < 2 and base_ref is None:
        raise GuardUsageError("conflict-check requires at least two branches/refs")

    repo = ensure_git_repo(repo_arg)
    git_version = get_git_version(repo)
    if git_version[:2] < MIN_MERGE_TREE_VERSION:
        ver_str = ".".join(str(part) for part in git_version)
        req_str = ".".join(str(part) for part in MIN_MERGE_TREE_VERSION)
        raise GuardUsageError(
            f"git {ver_str} detected; conflict-check requires git {req_str}+ for "
            "`git merge-tree --write-tree` (no mutating fallback)"
        )

    ordered_refs: list[str] = []
    seen_refs: set[str] = set()
    for raw_ref in ([base_ref] if base_ref is not None else []) + list(refs):
        cleaned = raw_ref.strip()
        if not cleaned:
            raise GuardUsageError("empty ref argument is not allowed")
        if cleaned not in seen_refs:
            seen_refs.add(cleaned)
            ordered_refs.append(cleaned)

    if len(ordered_refs) < 2:
        raise GuardUsageError("conflict-check requires at least two distinct branches/refs")

    resolved_map = {ref: resolve_commit_sha(repo, ref) for ref in ordered_refs}

    pair_results: list[dict[str, Any]] = []
    all_conflicts: set[str] = set()
    conflicting_pairs: list[dict[str, Any]] = []

    for i in range(len(ordered_refs)):
        for j in range(i + 1, len(ordered_refs)):
            ref_a = ordered_refs[i]
            ref_b = ordered_refs[j]
            result = check_merge_tree_pair(
                repo, ref_a, resolved_map[ref_a], ref_b, resolved_map[ref_b]
            )
            pair_results.append(result)
            if not result["clean"]:
                conflicting_pairs.append(result)
                all_conflicts.update(result["conflicting_files"])

    sorted_conflicts = sorted(all_conflicts)
    ok = len(conflicting_pairs) == 0

    return (0 if ok else 1), {
        "command": "conflict-check",
        "ok": ok,
        "status": "CLEAN" if ok else "CONFLICT",
        "repo": str(repo),
        "git_version": ".".join(str(part) for part in git_version),
        "refs": [{"ref": r, "sha": resolved_map[r]} for r in ordered_refs],
        "pairs_checked": len(pair_results),
        "pair_results": pair_results,
        "conflicting_files": sorted_conflicts,
        "failures": [
            f"{p['ref_a']} <-> {p['ref_b']}: {', '.join(p['conflicting_files'])}"
            for p in conflicting_pairs
        ],
    }


def format_preflight_text(report: dict[str, Any]) -> str:
    lines = [
        f"PREFLIGHT: {report['status']}",
        f"Repo:      {report['repo']}",
        f"Branch:    {report['branch']}",
        f"HEAD:      {report['head_sha']}",
        f"Base:      {report['base_ref']} ({report['base_sha'][:12]})",
        f"Dirty:     {'yes' if report['is_dirty'] else 'no'} "
        f"(tracked={len(report['dirty_files'])}, untracked={len(report['untracked_files'])})",
    ]
    if report["dirty_files"]:
        lines.append("Dirty files:")
        for path in report["dirty_files"]:
            lines.append(f"  - {path}")
    if report["untracked_files"]:
        lines.append("Untracked files:")
        for path in report["untracked_files"]:
            lines.append(f"  - {path}")

    lines.append(f"Worktrees ({len(report['worktrees'])}):")
    for wt in report["worktrees"]:
        marker = "*" if wt["is_current"] else " "
        sha_short = wt["head_sha"][:12] if wt["head_sha"] else "UNBORN"
        flags: list[str] = []
        if wt["is_bare"]:
            flags.append("bare")
        if wt["prunable"] or not wt["exists"]:
            flags.append("prunable")
        if wt["stale"]:
            flags.append(f"STALE(-{wt['behind_base']})")
        elif wt["ahead_base"] > 0:
            flags.append(f"ahead(+{wt['ahead_base']})")
        if wt["dirty"]:
            flags.append(
                f"dirty({len(wt['dirty_files'])}t/{len(wt['untracked_files'])}u)"
            )
        flag_str = f" [{', '.join(flags)}]" if flags else " [clean]"
        lines.append(f"  {marker} {wt['path']}  {wt['branch']}  {sha_short}{flag_str}")

    if report["shared_uncommitted_edits"]:
        lines.append("Shared uncommitted edits:")
        for rel, owners in report["shared_uncommitted_edits"].items():
            lines.append(f"  - {rel}: {', '.join(owners)}")

    if report["failures"]:
        lines.append("Failures:")
        for failure in report["failures"]:
            lines.append(f"  - {failure}")
    return "\n".join(lines)


def format_checkpoint_text(report: dict[str, Any]) -> str:
    if not report["ok"]:
        lines = [
            "CHECKPOINT: REFUSED",
            f"Repo:   {report['repo']}",
            f"Branch: {report['branch']}",
            f"HEAD:   {report['parent_sha']}",
            "Failures:",
        ]
        for failure in report["failures"]:
            lines.append(f"  - {failure}")
        return "\n".join(lines)

    lines = [
        "CHECKPOINT: CREATED",
        f"Repo:     {report['repo']}",
        f"Branch:   {report['branch']}",
        f"SHA:      {report['checkpoint_sha']}",
        f"Tag:      {report['tag'] or '(none)'}",
        f"Message:  {report['message']}",
        f"Files:    {len(report['files_committed'])}",
        f"Rollback: {report['rollback_cmd']}",
    ]
    return "\n".join(lines)


def format_conflict_text(report: dict[str, Any]) -> str:
    lines = [
        f"CONFLICT-CHECK: {report['status']}",
        f"Repo:          {report['repo']}",
        f"Pairs checked: {report['pairs_checked']}",
    ]
    for pair in report["pair_results"]:
        verdict = "CLEAN" if pair["clean"] else "CONFLICT"
        lines.append(
            f"  - {pair['ref_a']} ({pair['sha_a'][:12]}) <-> "
            f"{pair['ref_b']} ({pair['sha_b'][:12]}): {verdict}"
        )
        for path in pair["conflicting_files"]:
            lines.append(f"      conflict: {path}")

    if report["conflicting_files"]:
        lines.append("Conflicting files:")
        for path in report["conflicting_files"]:
            lines.append(f"  - {path}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="checkpoint_guard.py",
        description=(
            "Deterministic git preflight, atomic checkpointing, and non-destructive "
            "multi-branch conflict checking."
        ),
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    preflight_p = subparsers.add_parser(
        "preflight",
        help="Inspect repo cleanliness, HEAD SHA, worktree staleness, and shared edits.",
    )
    preflight_p.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    preflight_p.add_argument(
        "--base",
        default=None,
        help="Base branch or ref for worktree staleness checks (default: primary worktree HEAD)",
    )
    preflight_p.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Do not fail when the target working tree has uncommitted edits",
    )
    preflight_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    checkpoint_p = subparsers.add_parser(
        "checkpoint",
        help="Create a tagged/labeled atomic checkpoint commit after hazard checks.",
    )
    checkpoint_p.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    checkpoint_p.add_argument(
        "--label",
        default=None,
        help="Short checkpoint label used in commit header and default tag (e.g. wave-1)",
    )
    checkpoint_p.add_argument(
        "-m",
        "--message",
        default=None,
        help="Checkpoint description (at least one of --label or --message is required)",
    )
    checkpoint_p.add_argument(
        "--tag",
        default=None,
        help="Explicit git tag name (default: checkpoint/<slug>-<short-sha>)",
    )
    checkpoint_p.add_argument(
        "--no-tag",
        action="store_true",
        help="Skip creating a git tag on the checkpoint commit",
    )
    checkpoint_p.add_argument(
        "--paths",
        nargs="+",
        default=None,
        help="Optional subset of paths to include in the checkpoint commit",
    )
    checkpoint_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    conflict_p = subparsers.add_parser(
        "conflict-check",
        help="Non-destructive dry-run merge conflict check across 2+ branches/refs.",
    )
    conflict_p.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    conflict_p.add_argument(
        "--base",
        default=None,
        help="Optional base ref to include in pairwise conflict checks",
    )
    conflict_p.add_argument(
        "refs",
        nargs="+",
        help="Two or more branches, tags, or commit SHAs to test for merge conflicts",
    )
    conflict_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.subcommand == "preflight":
            code, report = run_preflight(
                args.repo,
                base_ref=args.base,
                allow_dirty=args.allow_dirty,
            )
            formatter = format_preflight_text
        elif args.subcommand == "checkpoint":
            code, report = run_checkpoint(
                args.repo,
                label=args.label,
                message=args.message,
                tag_name=args.tag,
                no_tag=args.no_tag,
                paths=args.paths,
            )
            formatter = format_checkpoint_text
        elif args.subcommand == "conflict-check":
            code, report = run_conflict_check(
                args.repo,
                args.refs,
                base_ref=args.base,
            )
            formatter = format_conflict_text
        else:
            raise GuardUsageError(f"unknown subcommand: {args.subcommand}")
    except GuardUsageError as exc:
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "command": getattr(args, "subcommand", None),
                        "ok": False,
                        "error": str(exc),
                    },
                    indent=2,
                )
            )
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(formatter(report))
    return code


if __name__ == "__main__":
    sys.exit(main())
