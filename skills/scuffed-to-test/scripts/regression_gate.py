#!/usr/bin/env python3
"""Layer 2 regression proof and PR structural-encoding gate for scuffed-to-test.

Implements Lauren Tan's (@poteto) Encode Lessons in Structure, Test Behavior Not
Implementation, Prove It Works, and Build the Lever:

- `prove`: Runs new/updated regression or property test(s) against the buggy
  baseline commit in an isolated temporary git worktree (proving RED before the
  fix and catching tautological/theater tests), then runs the same test(s)
  against the fixed head commit in a clean worktree (proving GREEN after the
  fix), and writes a structured JSON proof receipt.
- `audit-pr`: Checks a git diff (`<base>...<head>`) to verify code fixes are
  paired with new or updated Layer 2 test/lint files and flags prose-only
  "fixes" in AGENTS.md, CLAUDE.md, SKILL.md, or rule files.

Zero external dependencies (Python 3.10+ stdlib only).
Exit codes: 0 = pass/clean, 1 = gate failure, 2 = invalid inputs or git error.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_BAD_INPUT = 2

SCHEMA_VERSION = 1
MAX_EXCERPT_CHARS = 800

NOOP_CMD_RE = re.compile(
    r"^\s*(?::|true|exit\s+0)\s*(?:;+\s*(?::|true|exit\s+0)\s*)*$",
    re.IGNORECASE,
)

PROSE_RULE_FILENAMES = {
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
}

CODE_EXTS = {
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".rs",
    ".rb",
    ".java",
    ".kt",
    ".kts",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".cs",
    ".swift",
    ".php",
    ".scala",
    ".ex",
    ".exs",
    ".lua",
    ".sh",
    ".sql",
}

TEST_DIR_NAMES = {"tests", "test", "__tests__", "spec", "specs"}

LINT_CONFIG_FILENAMES = {
    "ruff.toml",
    ".ruff.toml",
    "mypy.ini",
    "pyrightconfig.json",
    "tsconfig.json",
    "biome.json",
    "biome.jsonc",
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.json",
    ".eslintrc.yml",
    ".eslintrc.yaml",
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
    "eslint.config.ts",
    ".golangci.yml",
    ".golangci.yaml",
    ".flake8",
    ".pylintrc",
    "clippy.toml",
    ".pre-commit-config.yaml",
    ".stylelintrc",
    ".stylelintrc.json",
    ".shellcheckrc",
}

CHECK_SCRIPT_NAME_RE = re.compile(
    r"(?:check|lint|validate|verify|audit|gate|guard|rule)",
    re.IGNORECASE,
)
CHECK_SCRIPT_DIRS = {"tools", "scripts", "lint", "linters", "checks", "eslint-rules"}

TEST_FILE_PATTERNS = (
    re.compile(r"^test_.+\.py$"),
    re.compile(r"^.+_test\.(?:py|go|rs|rb|ts|js)$"),
    re.compile(r"^.+[._](?:test|spec)\.(?:js|mjs|cjs|ts|tsx|jsx|rb|py)$"),
    re.compile(r"^.+Test\.(?:java|kt|cs|swift)$"),
)


class BadInputError(Exception):
    """Raised when CLI inputs, paths, or git refs are invalid (exit code 2)."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def _resolve_repo_root(repo_arg: str) -> Path:
    candidate = Path(repo_arg)
    if not candidate.exists() or not candidate.is_dir():
        raise BadInputError(f"Repository path does not exist or is not a directory: {repo_arg}")
    proc = _run_git(candidate, ["rev-parse", "--show-toplevel"])
    if proc.returncode != 0 or not proc.stdout.strip():
        raise BadInputError(f"Not a git repository: {repo_arg}")
    return Path(proc.stdout.strip()).resolve()


def _resolve_commit(repo: Path, ref: str, label: str) -> str:
    cleaned = ref.strip()
    if not cleaned:
        raise BadInputError(f"{label} cannot be empty.")
    proc = _run_git(repo, ["rev-parse", "--verify", f"{cleaned}^{{commit}}"])
    if proc.returncode != 0 or not proc.stdout.strip():
        stderr = proc.stderr.strip() or f"unknown ref {cleaned!r}"
        raise BadInputError(f"Invalid {label} {cleaned!r}: {stderr}")
    return proc.stdout.strip()


def _normalize_test_paths(
    repo: Path,
    head_sha: str,
    raw_paths: list[str],
) -> tuple[list[str], list[str]]:
    if not raw_paths:
        raise BadInputError("At least one path must be provided to --test-paths.")

    normalized_inputs: list[str] = []
    expanded_files: list[str] = []
    seen_files: set[str] = set()

    for raw in raw_paths:
        item = raw.strip()
        if not item:
            raise BadInputError("--test-paths contains an empty path.")
        path_obj = Path(item)
        if path_obj.is_absolute():
            try:
                rel = path_obj.resolve().relative_to(repo)
            except ValueError as exc:
                raise BadInputError(
                    f"Test path {item!r} is outside repository {repo}."
                ) from exc
        else:
            if ".." in path_obj.parts:
                resolved = (repo / path_obj).resolve()
                try:
                    rel = resolved.relative_to(repo)
                except ValueError as exc:
                    raise BadInputError(
                        f"Test path {item!r} escapes repository root {repo}."
                    ) from exc
            else:
                rel = path_obj

        rel_posix = rel.as_posix().lstrip("./")
        if not rel_posix or rel_posix == ".":
            raise BadInputError(
                f"Test path {item!r} must point to specific test file(s) or test directory, not repo root."
            )

        ls_proc = _run_git(
            repo,
            ["ls-tree", "-r", "--name-only", head_sha, "--", rel_posix],
        )
        if ls_proc.returncode != 0:
            raise BadInputError(
                f"Failed to inspect test path {rel_posix!r} at {head_sha[:12]}: {ls_proc.stderr.strip()}"
            )
        matched = [line.strip() for line in ls_proc.stdout.splitlines() if line.strip()]
        if not matched:
            raise BadInputError(
                f"Test path {rel_posix!r} does not exist in --head-ref ({head_sha[:12]})."
            )

        normalized_inputs.append(rel_posix)
        for file_path in matched:
            if file_path not in seen_files:
                seen_files.add(file_path)
                expanded_files.append(file_path)

    return normalized_inputs, expanded_files


def _validate_test_cmd(test_cmd: str) -> str:
    cleaned = test_cmd.strip()
    if not cleaned:
        raise BadInputError("--test-cmd cannot be empty.")
    if NOOP_CMD_RE.match(cleaned):
        raise BadInputError(
            f"--test-cmd {cleaned!r} is a no-op command and cannot prove a regression."
        )
    return cleaned


def _run_test_command(
    test_cmd: str,
    cwd: Path,
    timeout_sec: int,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            test_cmd,
            cwd=str(cwd),
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        duration_ms = int((time.monotonic() - started) * 1000)
        return {
            "exit_code": proc.returncode,
            "timed_out": False,
            "duration_ms": duration_ms,
            "stdout_excerpt": proc.stdout.strip()[:MAX_EXCERPT_CHARS],
            "stderr_excerpt": proc.stderr.strip()[:MAX_EXCERPT_CHARS],
        }
    except subprocess.TimeoutExpired as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return {
            "exit_code": None,
            "timed_out": True,
            "duration_ms": duration_ms,
            "stdout_excerpt": out.strip()[:MAX_EXCERPT_CHARS],
            "stderr_excerpt": err.strip()[:MAX_EXCERPT_CHARS],
        }


def _add_worktree(repo: Path, dest: Path, commit_sha: str) -> None:
    proc = _run_git(repo, ["worktree", "add", "--detach", str(dest), commit_sha])
    if proc.returncode != 0:
        raise BadInputError(
            f"Failed to create temporary worktree at {commit_sha[:12]}: {proc.stderr.strip()}"
        )


def _remove_worktree(repo: Path, dest: Path) -> None:
    _run_git(repo, ["worktree", "remove", "--force", str(dest)])
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)


def run_prove(
    repo_arg: str,
    base_ref: str,
    head_ref: str,
    test_cmd: str,
    test_paths: list[str],
    *,
    timeout_sec: int = 120,
) -> tuple[int, dict[str, Any]]:
    if timeout_sec <= 0:
        raise BadInputError("--timeout must be a positive integer.")

    cleaned_cmd = _validate_test_cmd(test_cmd)
    repo = _resolve_repo_root(repo_arg)
    base_sha = _resolve_commit(repo, base_ref, "--base-ref")
    head_sha = _resolve_commit(repo, head_ref, "--head-ref")

    if base_sha == head_sha:
        raise BadInputError(
            f"--base-ref ({base_ref}) and --head-ref ({head_ref}) resolve to the same commit ({base_sha[:12]}). "
            "Red-before-fix proof requires a buggy baseline distinct from the fixed commit."
        )

    norm_paths, expanded_files = _normalize_test_paths(repo, head_sha, test_paths)

    tmp_root = Path(tempfile.mkdtemp(prefix="scuffed-to-test-"))
    base_wt = tmp_root / "base"
    head_wt = tmp_root / "head"
    created_worktrees: list[Path] = []

    try:
        _add_worktree(repo, base_wt, base_sha)
        created_worktrees.append(base_wt)

        checkout_proc = _run_git(base_wt, ["checkout", head_sha, "--", *expanded_files])
        if checkout_proc.returncode != 0:
            raise BadInputError(
                f"Failed to overlay test paths from {head_sha[:12]} onto base worktree: "
                f"{checkout_proc.stderr.strip()}"
            )

        base_run = _run_test_command(cleaned_cmd, base_wt, timeout_sec)

        _add_worktree(repo, head_wt, head_sha)
        created_worktrees.append(head_wt)

        head_run = _run_test_command(cleaned_cmd, head_wt, timeout_sec)
    finally:
        for wt in reversed(created_worktrees):
            _remove_worktree(repo, wt)
        _run_git(repo, ["worktree", "prune"])
        if tmp_root.exists():
            shutil.rmtree(tmp_root, ignore_errors=True)

    base_cmd_err = base_run["timed_out"] or base_run["exit_code"] in (126, 127)
    head_cmd_err = head_run["timed_out"] or head_run["exit_code"] in (126, 127)
    base_passed = (not base_cmd_err) and base_run["exit_code"] == 0
    base_failed = (not base_cmd_err) and base_run["exit_code"] != 0
    head_passed = (not head_cmd_err) and head_run["exit_code"] == 0

    if base_cmd_err:
        base_run["status"] = "TIMED_OUT" if base_run["timed_out"] else "CMD_NOT_FOUND"
    elif base_passed:
        base_run["status"] = "PASSED_UNEXPECTEDLY"
    else:
        base_run["status"] = "FAILED_AS_EXPECTED"

    if head_cmd_err:
        head_run["status"] = "TIMED_OUT" if head_run["timed_out"] else "CMD_NOT_FOUND"
    elif head_passed:
        head_run["status"] = "PASSED"
    else:
        head_run["status"] = "FAILED"

    if base_cmd_err or head_cmd_err:
        verdict = "REJECTED_CMD_ERROR"
        ok = False
        reason = (
            "Test command failed to launch or timed out "
            f"(base={base_run['status']}, head={head_run['status']}). "
            "Command errors never count as a red regression proof."
        )
    elif base_failed and head_passed:
        verdict = "PROVEN"
        ok = True
        reason = (
            f"Red-before-fix and green-after-fix proven: test failed on buggy baseline "
            f"{base_sha[:12]} (exit {base_run['exit_code']}) and passed on fixed head "
            f"{head_sha[:12]} (exit 0)."
        )
    elif base_passed and head_passed:
        verdict = "REJECTED_TAUTOLOGICAL"
        ok = False
        reason = (
            f"Tautological/theater test detected: test ALREADY PASSED (exit 0) on buggy baseline "
            f"{base_sha[:12]}. Rewrite assertions to observe the actual broken behavior."
        )
    elif base_failed and not head_passed:
        verdict = "REJECTED_STILL_FAILING"
        ok = False
        reason = (
            f"Test failed on buggy baseline {base_sha[:12]} (exit {base_run['exit_code']}) "
            f"and STILL FAILED on fixed head {head_sha[:12]} (exit {head_run['exit_code']})."
        )
    else:
        verdict = "REJECTED_INVERTED"
        ok = False
        reason = (
            f"Inverted result: test passed on baseline {base_sha[:12]} (exit 0) "
            f"but failed on head {head_sha[:12]} (exit {head_run['exit_code']})."
        )

    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "command": "prove",
        "verdict": verdict,
        "ok": ok,
        "timestamp_utc": _utc_now_iso(),
        "repo": str(repo),
        "base_ref": base_ref,
        "base_sha": base_sha,
        "head_ref": head_ref,
        "head_sha": head_sha,
        "test_cmd": cleaned_cmd,
        "test_paths": norm_paths,
        "overlaid_files": expanded_files,
        "base_run": base_run,
        "head_run": head_run,
        "reason": reason,
        "principles": [
            "principle-encode-lessons-in-structure",
            "principle-fix-root-causes",
            "principle-test-behavior-not-implementation",
            "principle-prove-it-works",
            "principle-build-the-lever",
        ],
    }
    return (EXIT_OK if ok else EXIT_FAIL), receipt


def _classify_diff_path(rel_posix: str) -> str:
    path = Path(rel_posix)
    name = path.name
    parts = path.parts
    suffix = path.suffix.lower()

    if name in PROSE_RULE_FILENAMES or rel_posix == ".github/copilot-instructions.md":
        return "prose_rule"
    if (
        (rel_posix.startswith(".cursor/rules/") or rel_posix.startswith(".claude/rules/"))
        and suffix in {".md", ".mdc"}
    ):
        return "prose_rule"
    if name == "SKILL.md":
        return "prose_rule"

    if any(pattern.match(name) for pattern in TEST_FILE_PATTERNS):
        return "test_or_lint"
    if suffix in CODE_EXTS and any(part in TEST_DIR_NAMES for part in parts[:-1]):
        return "test_or_lint"
    if name in LINT_CONFIG_FILENAMES:
        return "test_or_lint"
    if (
        rel_posix.startswith(".github/workflows/") and suffix in {".yml", ".yaml"}
    ) or rel_posix == ".gitlab-ci.yml":
        return "test_or_lint"
    if (
        suffix in {".py", ".sh", ".mjs", ".cjs", ".js", ".ts"}
        and any(part in CHECK_SCRIPT_DIRS for part in parts[:-1])
        and CHECK_SCRIPT_NAME_RE.search(name)
    ):
        return "test_or_lint"

    if suffix in CODE_EXTS:
        return "production_code"

    return "other"


def _parse_numstat(output: str) -> dict[str, tuple[int, int]]:
    stats: dict[str, tuple[int, int]] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_raw, del_raw = parts[0], parts[1]
        added = int(add_raw) if add_raw.isdigit() else 0
        deleted = int(del_raw) if del_raw.isdigit() else 0
        file_path = parts[-1]
        if " => " in file_path:
            # Handle rename notation like dir/{old => new}/file or old => new
            file_path = re.sub(r"\{[^{}]* => ([^{}]*)\}", r"\1", file_path)
            if " => " in file_path:
                file_path = file_path.split(" => ", 1)[1]
        stats[file_path] = (added, deleted)
    return stats


def run_audit_pr(
    repo_arg: str,
    base_ref: str,
    head_ref: str,
) -> tuple[int, dict[str, Any]]:
    repo = _resolve_repo_root(repo_arg)
    base_sha = _resolve_commit(repo, base_ref, "--base-ref")
    head_sha = _resolve_commit(repo, head_ref, "--head-ref")

    if base_sha == head_sha:
        raise BadInputError(
            f"--base-ref ({base_ref}) and --head-ref ({head_ref}) resolve to the same commit ({base_sha[:12]})."
        )

    diff_range = f"{base_sha}...{head_sha}"
    status_proc = _run_git(repo, ["diff", "--name-status", diff_range])
    if status_proc.returncode != 0:
        raise BadInputError(f"git diff failed for {diff_range}: {status_proc.stderr.strip()}")

    numstat_proc = _run_git(repo, ["diff", "--numstat", diff_range])
    if numstat_proc.returncode != 0:
        raise BadInputError(f"git diff --numstat failed for {diff_range}: {numstat_proc.stderr.strip()}")
    numstat = _parse_numstat(numstat_proc.stdout)

    categorized: dict[str, list[dict[str, Any]]] = {
        "production_code": [],
        "test_or_lint": [],
        "prose_rule": [],
        "other": [],
    }

    for line in status_proc.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        raw_status = fields[0]
        status_code = raw_status[0]
        file_path = fields[2] if status_code in {"R", "C"} and len(fields) >= 3 else fields[1]
        added, deleted = numstat.get(file_path, (0, 0))
        category = _classify_diff_path(file_path)
        categorized[category].append(
            {
                "path": file_path,
                "status": status_code,
                "added_lines": added,
                "deleted_lines": deleted,
            }
        )

    active_tests_or_lints = [
        item
        for item in categorized["test_or_lint"]
        if item["status"] != "D" and item["added_lines"] > 0
    ]
    prose_additions = [
        item
        for item in categorized["prose_rule"]
        if item["status"] != "D" and item["added_lines"] > 0
    ]
    prod_changes = categorized["production_code"]

    findings: list[dict[str, Any]] = []

    if prose_additions and not active_tests_or_lints and not prod_changes:
        verdict = "PROSE_ONLY_FIX"
        ok = False
        findings.append(
            {
                "kind": "prose_only_fix",
                "severity": "high",
                "files": [item["path"] for item in prose_additions],
                "message": (
                    "Diff adds Layer 4 prose rules (AGENTS.md / SKILL.md / rules) with zero "
                    "paired Layer 2 test or lint additions. Encode the lesson in a permanent test "
                    "or lint rule instead of adding prompt text."
                ),
                "principle": "principle-encode-lessons-in-structure",
                "pyramid_layer": "Layer 4 -> Layer 2",
            }
        )
    elif prod_changes and not active_tests_or_lints:
        verdict = "CODE_AND_PROSE_WITHOUT_TEST" if prose_additions else "CODE_WITHOUT_TEST"
        ok = False
        extra = (
            f" Also modified prose rule file(s): {', '.join(item['path'] for item in prose_additions)}."
            if prose_additions
            else ""
        )
        findings.append(
            {
                "kind": verdict.lower(),
                "severity": "high",
                "files": [item["path"] for item in prod_changes],
                "message": (
                    "Production code changed without any new or updated Layer 2 test or lint file."
                    f"{extra} Pair every fix with a regression/property test and verify it with "
                    "`regression_gate.py prove`."
                ),
                "principle": "principle-encode-lessons-in-structure / principle-prove-it-works",
                "pyramid_layer": "Layer 1 -> Layer 2",
            }
        )
    else:
        verdict = "CLEAN"
        ok = True

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "command": "audit-pr",
        "verdict": verdict,
        "ok": ok,
        "timestamp_utc": _utc_now_iso(),
        "repo": str(repo),
        "base_ref": base_ref,
        "base_sha": base_sha,
        "head_ref": head_ref,
        "head_sha": head_sha,
        "diff_range": diff_range,
        "summary": {
            "production_code_files": len(prod_changes),
            "test_or_lint_files": len(active_tests_or_lints),
            "prose_rule_addition_files": len(prose_additions),
            "other_files": len(categorized["other"]),
            "finding_count": len(findings),
        },
        "files": categorized,
        "findings": findings,
    }
    return (EXIT_OK if ok else EXIT_FAIL), report


def _format_prove_text(receipt: dict[str, Any]) -> str:
    base_run = receipt["base_run"]
    head_run = receipt["head_run"]
    lines = [
        f"# Regression Gate Proof: {receipt['verdict']}",
        f"Repo: {receipt['repo']}",
        f"Base (buggy): {receipt['base_ref']} ({receipt['base_sha'][:12]})",
        f"Head (fixed): {receipt['head_ref']} ({receipt['head_sha'][:12]})",
        f"Command: `{receipt['test_cmd']}`",
        f"Overlaid test files: {', '.join(receipt['overlaid_files'])}",
        "",
        "## Phase Results",
        f"- Base run: {base_run['status']} (exit={base_run['exit_code']}, {base_run['duration_ms']}ms)",
        f"- Head run: {head_run['status']} (exit={head_run['exit_code']}, {head_run['duration_ms']}ms)",
        "",
        f"Result: {receipt['reason']}",
    ]
    return "\n".join(lines)


def _format_audit_text(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"# PR Structural Encoding Audit: {report['verdict']}",
        f"Repo: {report['repo']}",
        f"Range: {report['base_ref']} ({report['base_sha'][:12]}) ... {report['head_ref']} ({report['head_sha'][:12]})",
        "",
        "## Summary",
        f"- Production code files changed: {s['production_code_files']}",
        f"- Active test/lint files added or updated: {s['test_or_lint_files']}",
        f"- Prose rule files with additions: {s['prose_rule_addition_files']}",
        f"- Other files changed: {s['other_files']}",
    ]
    if report["findings"]:
        lines.append("")
        lines.append("## Findings")
        for finding in report["findings"]:
            lines.append(
                f"- [{finding['severity'].upper()}] ({finding['kind']}): {finding['message']} "
                f"[{finding['principle']} | {finding['pyramid_layer']}]"
            )
    else:
        lines.append("")
        lines.append("All code or rule changes are backed by Layer 2 structure.")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Enforce red-before-fix / green-after-fix regression proofs and audit PRs "
            "against Layer 4 prose-only fixes."
        )
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    prove_parser = subparsers.add_parser(
        "prove",
        help="Prove a new regression/property test fails on --base-ref and passes on --head-ref.",
    )
    prove_parser.add_argument("--repo", default=".", help="Path to git repository (default: .).")
    prove_parser.add_argument(
        "--base-ref",
        required=True,
        help="Buggy baseline git ref (commit, branch, or tag).",
    )
    prove_parser.add_argument(
        "--head-ref",
        default="HEAD",
        help="Fixed git ref to verify (default: HEAD).",
    )
    prove_parser.add_argument(
        "--test-cmd",
        required=True,
        help="Command to execute the regression/property test(s).",
    )
    prove_parser.add_argument(
        "--test-paths",
        required=True,
        nargs="+",
        action="extend",
        help="Test file(s) or test directory path(s) from --head-ref to overlay onto --base-ref.",
    )
    prove_parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Per-phase command timeout in seconds (default: 120).",
    )
    prove_parser.add_argument(
        "--out",
        help="Optional path to write the structured JSON proof receipt.",
    )
    prove_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON receipt to stdout.",
    )

    audit_parser = subparsers.add_parser(
        "audit-pr",
        help="Check <base>...<head> diff to require Layer 2 tests/lints and flag prose-only fixes.",
    )
    audit_parser.add_argument("--repo", default=".", help="Path to git repository (default: .).")
    audit_parser.add_argument(
        "--base-ref",
        default="main",
        help="Base git ref for the PR diff (default: main).",
    )
    audit_parser.add_argument(
        "--head-ref",
        default="HEAD",
        help="Head git ref for the PR diff (default: HEAD).",
    )
    audit_parser.add_argument(
        "--out",
        help="Optional path to write the JSON audit report.",
    )
    audit_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON report to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.subcommand == "prove":
            code, payload = run_prove(
                args.repo,
                args.base_ref,
                args.head_ref,
                args.test_cmd,
                args.test_paths,
                timeout_sec=args.timeout,
            )
            formatter = _format_prove_text
        elif args.subcommand == "audit-pr":
            code, payload = run_audit_pr(
                args.repo,
                args.base_ref,
                args.head_ref,
            )
            formatter = _format_audit_text
        else:
            raise BadInputError(f"Unsupported subcommand: {args.subcommand}")
    except BadInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT

    if args.out:
        _atomic_write_json(Path(args.out), payload)

    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(formatter(payload))
    return code


if __name__ == "__main__":
    sys.exit(main())
