#!/usr/bin/env python3
"""Layer 2/3 trust gate: verify git checkpoint and falsifiable done-predicate before fan-out.

Prevents the #1 software-factory failure mode: multiplying an unverified inner loop.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    from ._common import HEX_SHA_RE, atomic_write_json, is_noop_command
except ImportError:
    from _common import HEX_SHA_RE, atomic_write_json, is_noop_command


def _run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def run_preflight(
    repo: Path,
    done_cmd: str,
    *,
    expect_exit: int = 0,
    allow_baseline_fail: bool = False,
    allow_dirty: bool = False,
    base_sha: str | None = None,
    timeout_sec: int = 120,
) -> dict[str, Any]:
    """Run deterministic pre-flight checks against a target repository."""
    checks: list[dict[str, Any]] = []
    failures: list[str] = []

    if not repo.is_dir():
        return {
            "ok": False,
            "repo": str(repo),
            "base_sha": None,
            "dirty_files": [],
            "done_cmd": done_cmd,
            "baseline_exit_code": None,
            "duration_ms": 0,
            "checks": [{"name": "repo_exists", "ok": False, "detail": f"directory not found: {repo}"}],
            "failures": [f"repo directory not found: {repo}"],
        }

    rev = _run_git(repo, ["rev-parse", "HEAD"])
    resolved_sha: str | None = None
    if rev.returncode != 0:
        msg = rev.stderr.strip() or "not a git repository with a commit"
        checks.append({"name": "git_checkpoint", "ok": False, "detail": msg})
        failures.append(f"git checkpoint missing: {msg}")
    else:
        resolved_sha = rev.stdout.strip()
        checks.append({"name": "git_checkpoint", "ok": True, "detail": f"HEAD={resolved_sha}"})

    if base_sha is not None:
        if not HEX_SHA_RE.match(base_sha.strip()):
            checks.append({"name": "base_sha_pin", "ok": False, "detail": f"invalid hex SHA: {base_sha}"})
            failures.append(f"invalid --base-sha format: {base_sha}")
        elif resolved_sha is not None:
            verify = _run_git(repo, ["rev-parse", "--verify", f"{base_sha.strip()}^{{commit}}"])
            if verify.returncode != 0:
                checks.append({"name": "base_sha_pin", "ok": False, "detail": f"commit not found: {base_sha}"})
                failures.append(f"--base-sha commit not found in repo: {base_sha}")
            else:
                pinned_full = verify.stdout.strip()
                if pinned_full != resolved_sha:
                    checks.append(
                        {
                            "name": "base_sha_pin",
                            "ok": False,
                            "detail": f"HEAD ({resolved_sha[:12]}) != pinned base_sha ({pinned_full[:12]})",
                        }
                    )
                    failures.append(
                        f"HEAD ({resolved_sha[:12]}) does not match pinned --base-sha ({pinned_full[:12]})"
                    )
                else:
                    checks.append({"name": "base_sha_pin", "ok": True, "detail": f"pinned {pinned_full}"})

    status = _run_git(repo, ["status", "--porcelain"])
    dirty_files: list[str] = []
    if status.returncode == 0:
        dirty_files = [line for line in status.stdout.splitlines() if line.strip()]
        if dirty_files and not allow_dirty:
            checks.append(
                {
                    "name": "clean_worktree",
                    "ok": False,
                    "detail": f"{len(dirty_files)} uncommitted path(s); commit a checkpoint or pass --allow-dirty",
                }
            )
            failures.append(
                f"uncommitted changes in worktree ({len(dirty_files)} path(s)); create a git checkpoint first"
            )
        else:
            detail = "clean" if not dirty_files else f"dirty allowed ({len(dirty_files)} path(s))"
            checks.append({"name": "clean_worktree", "ok": True, "detail": detail})

    baseline_exit: int | None = None
    duration_ms = 0
    stdout_excerpt = ""
    stderr_excerpt = ""
    if is_noop_command(done_cmd):
        checks.append(
            {
                "name": "falsifiable_done_cmd",
                "ok": False,
                "detail": "done-cmd is empty or a literal no-op; supply a real test/build/check command",
            }
        )
        failures.append("done-cmd must be a real falsifiable command, not empty or a no-op")
    else:
        checks.append({"name": "falsifiable_done_cmd", "ok": True, "detail": done_cmd})
        started = time.monotonic()
        try:
            proc = subprocess.run(
                done_cmd,
                cwd=str(repo),
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            duration_ms = int((time.monotonic() - started) * 1000)
            baseline_exit = proc.returncode
            stdout_excerpt = proc.stdout.strip()[:400]
            stderr_excerpt = proc.stderr.strip()[:400]
            if baseline_exit in (126, 127):
                checks.append(
                    {
                        "name": "inner_loop_run",
                        "ok": False,
                        "detail": f"command not executable/found (exit {baseline_exit})",
                    }
                )
                failures.append(f"done-cmd failed to launch (exit {baseline_exit}): {stderr_excerpt or done_cmd}")
            elif allow_baseline_fail:
                checks.append(
                    {
                        "name": "inner_loop_run",
                        "ok": True,
                        "detail": f"ran cleanly in {duration_ms}ms (baseline exit={baseline_exit}, baseline fail allowed)",
                    }
                )
            elif baseline_exit != expect_exit:
                checks.append(
                    {
                        "name": "inner_loop_run",
                        "ok": False,
                        "detail": f"exit {baseline_exit} != expected {expect_exit} ({duration_ms}ms)",
                    }
                )
                failures.append(
                    f"inner-loop done-cmd exited {baseline_exit} (expected {expect_exit}); fix inner loop or pass --allow-baseline-fail"
                )
            else:
                checks.append(
                    {
                        "name": "inner_loop_run",
                        "ok": True,
                        "detail": f"exit {baseline_exit} in {duration_ms}ms",
                    }
                )
        except subprocess.TimeoutExpired:
            duration_ms = int((time.monotonic() - started) * 1000)
            checks.append(
                {
                    "name": "inner_loop_run",
                    "ok": False,
                    "detail": f"timed out after {timeout_sec}s",
                }
            )
            failures.append(f"done-cmd timed out after {timeout_sec}s")

    return {
        "ok": len(failures) == 0,
        "repo": str(repo.resolve()),
        "base_sha": resolved_sha,
        "dirty_files": dirty_files,
        "done_cmd": done_cmd,
        "expect_exit": expect_exit,
        "allow_baseline_fail": allow_baseline_fail,
        "baseline_exit_code": baseline_exit,
        "duration_ms": duration_ms,
        "stdout_excerpt": stdout_excerpt,
        "stderr_excerpt": stderr_excerpt,
        "checks": checks,
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify git checkpoint and falsifiable inner-loop predicate before launching a megaswarm."
    )
    parser.add_argument("--repo", default=".", help="Path to target git repository")
    parser.add_argument("--done-cmd", required=True, help="Falsifiable verification command for the inner loop")
    parser.add_argument("--expect-exit", type=int, default=0, help="Expected baseline exit code (default: 0)")
    parser.add_argument(
        "--allow-baseline-fail",
        action="store_true",
        help="Allow non-zero baseline exit (for red-to-green swarms), still rejecting timeouts and exit 126/127",
    )
    parser.add_argument("--allow-dirty", action="store_true", help="Allow uncommitted files in worktree")
    parser.add_argument("--base-sha", default=None, help="Optional pinned SHA that must match HEAD")
    parser.add_argument("--timeout-sec", type=int, default=120, help="Timeout for done-cmd in seconds")
    parser.add_argument("--out", default=None, help="Optional path to write preflight JSON artifact")
    args = parser.parse_args(argv)

    if args.timeout_sec <= 0:
        print(json.dumps({"ok": False, "failures": ["--timeout-sec must be positive"]}, indent=2))
        return 2

    result = run_preflight(
        Path(args.repo),
        args.done_cmd,
        expect_exit=args.expect_exit,
        allow_baseline_fail=args.allow_baseline_fail,
        allow_dirty=args.allow_dirty,
        base_sha=args.base_sha,
        timeout_sec=args.timeout_sec,
    )
    if args.out:
        atomic_write_json(Path(args.out), result)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
