#!/usr/bin/env python3
"""Deterministic Layer 3 runtime verification runner and receipt checker (stdlib only).

Executes declarative verification checks (.verify.json or CLI flags), rejects
compile/lint-only proxies when runtime checks are registered or required, and
writes a structured receipt bound to the exact git HEAD SHA, worktree state,
wall-clock duration, and observed output/artifact hashes.

Exit codes:
  0  Verification passed (run) or receipt is fresh, clean, empirical, and passing (check).
  1  Verification failure (assertion failed, proxy-only rejected, stale SHA, dirty tree, etc.).
  2  Bad input (invalid CLI args, bad config/receipt schema, missing files, non-git repo).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

SCHEMA_VERSION = 1
MAX_EXCERPT_CHARS = 1200
NOOP_COMMANDS = frozenset({":", "true", "exit 0", "return 0"})

WRAPPER_PREFIXES = frozenset({"env", "time", "nice", "nohup"})
RUNNER_PREFIXES = frozenset({"npx", "pnpx", "bunx", "uvx"})

SINGLE_TOKEN_PROXIES = frozenset(
    {
        "tsc",
        "mypy",
        "pyright",
        "basedpyright",
        "pyre",
        "flake8",
        "pylint",
        "ruff",
        "eslint",
        "tslint",
        "biome",
        "prettier",
        "black",
        "isort",
        "autopep8",
        "yapf",
        "bandit",
        "shellcheck",
        "hadolint",
        "yamllint",
        "stylelint",
        "markdownlint",
        "oxlint",
        "rustc",
        "javac",
        "gcc",
        "g++",
        "clang",
        "clang++",
        "gofmt",
        "golint",
        "staticcheck",
        "golangci-lint",
        "rustfmt",
        "ktlint",
        "rubocop",
        "phpstan",
        "psalm",
        "stat",
        "ls",
        "test",
        "[",
    }
)

PYTHON_PROXY_MODULES = frozenset(
    {
        "py_compile",
        "compileall",
        "mypy",
        "ruff",
        "flake8",
        "pylint",
        "black",
        "isort",
        "pyright",
        "bandit",
    }
)

SUBCOMMAND_PROXIES: dict[str, frozenset[str]] = {
    "cargo": frozenset({"check", "build", "clippy", "fmt", "doc"}),
    "go": frozenset({"build", "vet", "fmt"}),
    "dotnet": frozenset({"build", "format"}),
    "mvn": frozenset({"compile", "test-compile", "checkstyle", "spotbugs"}),
    "gradle": frozenset({"compile", "compilejava", "checkstylemain", "spotbugsmain"}),
    "gradlew": frozenset({"compile", "compilejava", "checkstylemain", "spotbugsmain"}),
    "make": frozenset({"build", "compile", "lint", "typecheck", "fmt", "format"}),
    "git": frozenset({"status", "diff", "log", "rev-parse", "show"}),
}

JS_PM_TOOLS = frozenset({"npm", "pnpm", "yarn", "bun"})
JS_PROXY_SCRIPTS = frozenset(
    {
        "lint",
        "typecheck",
        "type-check",
        "types",
        "check",
        "format",
        "format:check",
        "build",
        "compile",
    }
)


class BadInputError(Exception):
    """Raised on invalid CLI arguments, malformed configs, or unusable repo paths."""


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write formatted JSON using temp file + fsync + rename."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
        )
    except OSError as exc:
        raise BadInputError(f"cannot write receipt to {path}: {exc}") from exc

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError as exc:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise BadInputError(f"failed writing receipt to {path}: {exc}") from exc


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
            size += len(chunk)
    return hasher.hexdigest(), size


def is_noop_command(cmd: str) -> bool:
    normalized = " ".join((cmd or "").strip().split()).lower()
    if not normalized:
        return True
    return normalized in NOOP_COMMANDS


def _split_shell_segments(cmd: str) -> list[list[str]]:
    """Split a shell command into logical command segments across &&, ||, ;, |."""
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = cmd.split()

    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok in {"&&", "||", ";", "|"}:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments


def _strip_leading_wrappers(tokens: list[str]) -> list[str]:
    """Strip env assignments and command runner prefixes to expose the underlying tool."""
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if "=" in tok and not tok.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        base = Path(tok).name.lower()
        if base in WRAPPER_PREFIXES:
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                idx += 1
            continue
        if base in RUNNER_PREFIXES:
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                idx += 1
            continue
        if base in {"uv", "poetry", "pipenv"} and idx + 1 < n and tokens[idx + 1] == "run":
            idx += 2
            while idx < n and tokens[idx].startswith("-"):
                if tokens[idx] in {"--with", "--python", "-p"} and idx + 1 < n:
                    idx += 2
                else:
                    idx += 1
            continue
        if base == "pnpm" and idx + 1 < n and tokens[idx + 1] == "exec":
            idx += 2
            continue
        break
    return tokens[idx:]


def _is_proxy_segment(raw_tokens: list[str]) -> bool:
    tokens = _strip_leading_wrappers(raw_tokens)
    if not tokens:
        return True

    exe = Path(tokens[0]).name.lower()
    args = tokens[1:]

    if exe in SINGLE_TOKEN_PROXIES:
        return True

    if exe == "python" or exe.startswith("python3"):
        for idx, arg in enumerate(args):
            if arg == "-m" and idx + 1 < len(args):
                mod = args[idx + 1].split(".")[0].lower()
                return mod in PYTHON_PROXY_MODULES
            if arg in {"-c", "--version", "-V"}:
                return arg in {"--version", "-V"}
            if not arg.startswith("-"):
                return False
        return False

    if exe in SUBCOMMAND_PROXIES:
        for arg in args:
            if not arg.startswith("-"):
                return arg.lower() in SUBCOMMAND_PROXIES[exe]
        return False

    if exe in JS_PM_TOOLS:
        non_flags = [a.lower() for a in args if not a.startswith("-")]
        if not non_flags:
            return False
        if non_flags[0] == "run" and len(non_flags) >= 2:
            return non_flags[1] in JS_PROXY_SCRIPTS
        return non_flags[0] in JS_PROXY_SCRIPTS

    return False


def classify_command_kind(cmd: str) -> str:
    """Classify a command as 'proxy' (compile/lint/typecheck/stat only) or 'runtime'."""
    segments = _split_shell_segments(cmd)
    if not segments:
        return "proxy"
    if all(_is_proxy_segment(seg) for seg in segments):
        return "proxy"
    return "runtime"


def _run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )


def _normalize_repo_rel(repo: Path, target: Path) -> str | None:
    try:
        rel = target.resolve().relative_to(repo.resolve())
    except ValueError:
        return None
    return rel.as_posix()


def _parse_porcelain_z(raw: bytes) -> list[tuple[str, str]]:
    """Parse `git status --porcelain -z -uall` into (xy_code, path) tuples."""
    entries: list[tuple[str, str]] = []
    parts = raw.split(b"\0")
    i = 0
    while i < len(parts):
        item = parts[i]
        i += 1
        if not item:
            continue
        text = item.decode("utf-8", errors="replace")
        if len(text) < 4:
            continue
        xy = text[:2]
        path = text[3:]
        entries.append((xy, path))
        if xy[0] in {"R", "C"} and i < len(parts):
            i += 1
    return entries


def inspect_git_state(
    repo: Path,
    *,
    ignore_untracked_paths: set[str] | None = None,
) -> dict[str, Any]:
    """Read current HEAD SHA, branch, dirty files, and deterministic worktree fingerprint."""
    if not repo.is_dir():
        raise BadInputError(f"repository directory does not exist: {repo}")

    rev = _run_git(repo, ["rev-parse", "HEAD"])
    if rev.returncode != 0:
        detail = rev.stderr.decode("utf-8", errors="replace").strip() or "not a git repo with a commit"
        raise BadInputError(f"git HEAD unavailable in {repo}: {detail}")
    head_sha = rev.stdout.decode("utf-8", errors="replace").strip()

    branch_proc = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_proc.stdout.decode("utf-8", errors="replace").strip() if branch_proc.returncode == 0 else "HEAD"

    status_proc = _run_git(repo, ["status", "--porcelain", "-z", "-uall"])
    if status_proc.returncode != 0:
        detail = status_proc.stderr.decode("utf-8", errors="replace").strip()
        raise BadInputError(f"git status failed in {repo}: {detail}")

    ignored = {p.strip("/") for p in (ignore_untracked_paths or set()) if p}
    dirty_entries: list[tuple[str, str]] = []
    for xy, rel_path in _parse_porcelain_z(status_proc.stdout):
        norm = rel_path.strip("/")
        if xy == "??" and norm in ignored:
            continue
        dirty_entries.append((xy, norm))

    dirty_entries.sort(key=lambda item: (item[1], item[0]))
    dirty_files = [f"{xy} {path}" for xy, path in dirty_entries]

    fp = hashlib.sha256()
    fp.update(f"head:{head_sha}\n".encode("utf-8"))
    for xy, rel_path in dirty_entries:
        fp.update(f"entry:{xy}:{rel_path}\n".encode("utf-8"))
        if xy == "??":
            abs_p = repo / rel_path
            if abs_p.is_file():
                digest, size = sha256_file(abs_p)
                fp.update(f"untracked:{size}:{digest}\n".encode("utf-8"))
            else:
                fp.update(b"untracked:nonfile\n")

    diff_proc = _run_git(repo, ["diff", "HEAD"])
    if diff_proc.returncode == 0:
        fp.update(b"diff:\n")
        fp.update(diff_proc.stdout)

    return {
        "head_sha": head_sha,
        "branch": branch,
        "dirty": len(dirty_files) > 0,
        "dirty_files": dirty_files,
        "worktree_fingerprint": f"sha256:{fp.hexdigest()}",
    }


def _require_str_list(obj: dict[str, Any], key: str, context: str) -> list[str]:
    val = obj.get(key)
    if val is None:
        return []
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise BadInputError(f"{context}: '{key}' must be a list of strings")
    return list(val)


def _validate_regex_list(patterns: list[str], key: str, context: str) -> list[str]:
    for pat in patterns:
        try:
            re.compile(pat)
        except re.error as exc:
            raise BadInputError(f"{context}: invalid regex in '{key}' ({pat!r}): {exc}") from exc
    return patterns


def _parse_artifact_spec(raw: Any, context: str) -> dict[str, Any]:
    if isinstance(raw, str):
        path = raw.strip()
        if not path:
            raise BadInputError(f"{context}: artifact path must be non-empty")
        return {
            "path": path,
            "must_exist": True,
            "non_empty": False,
            "contains": [],
            "not_contains": [],
            "regex": [],
            "has_json_equals": False,
            "json_equals": None,
        }

    if not isinstance(raw, dict):
        raise BadInputError(f"{context}: artifact entry must be a string path or object")

    path = raw.get("path")
    if not isinstance(path, str) or not path.strip():
        raise BadInputError(f"{context}: artifact missing non-empty string 'path'")

    must_exist = raw.get("must_exist", True)
    non_empty = raw.get("non_empty", False)
    if not isinstance(must_exist, bool):
        raise BadInputError(f"{context}: artifact 'must_exist' must be boolean")
    if not isinstance(non_empty, bool):
        raise BadInputError(f"{context}: artifact 'non_empty' must be boolean")

    contains = _require_str_list(raw, "contains", context)
    not_contains = _require_str_list(raw, "not_contains", context)
    regex_list = _validate_regex_list(_require_str_list(raw, "regex", context), "regex", context)
    has_json_equals = "json_equals" in raw

    return {
        "path": path.strip(),
        "must_exist": must_exist,
        "non_empty": non_empty,
        "contains": contains,
        "not_contains": not_contains,
        "regex": regex_list,
        "has_json_equals": has_json_equals,
        "json_equals": raw.get("json_equals"),
    }


def _normalize_check(raw: Any, index: int, repo: Path) -> dict[str, Any]:
    ctx = f"checks[{index}]"
    if not isinstance(raw, dict):
        raise BadInputError(f"{ctx}: must be a JSON object")

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise BadInputError(f"{ctx}: missing non-empty string 'name'")
    name = name.strip()
    ctx = f"check '{name}'"

    cmd = raw.get("cmd")
    if not isinstance(cmd, str) or is_noop_command(cmd):
        raise BadInputError(f"{ctx}: 'cmd' must be a non-empty, non-noop shell command")

    declared_kind = raw.get("kind")
    if declared_kind is not None and declared_kind not in {"runtime", "proxy"}:
        raise BadInputError(f"{ctx}: 'kind' must be 'runtime' or 'proxy', got {declared_kind!r}")

    classified_kind = classify_command_kind(cmd)
    if declared_kind == "proxy":
        effective_kind = "proxy"
    elif classified_kind == "proxy":
        effective_kind = "proxy"
    else:
        effective_kind = declared_kind or classified_kind

    cwd_raw = raw.get("cwd", ".")
    if not isinstance(cwd_raw, str) or not cwd_raw.strip():
        raise BadInputError(f"{ctx}: 'cwd' must be a non-empty string")
    cwd_path = Path(cwd_raw)
    resolved_cwd = cwd_path.resolve() if cwd_path.is_absolute() else (repo / cwd_path).resolve()
    if not resolved_cwd.is_dir():
        raise BadInputError(f"{ctx}: cwd does not exist or is not a directory: {cwd_raw}")

    expect_exit = raw.get("expect_exit", 0)
    if isinstance(expect_exit, bool) or not isinstance(expect_exit, int):
        raise BadInputError(f"{ctx}: 'expect_exit' must be an integer")

    timeout_sec = raw.get("timeout_sec", 60.0)
    if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or timeout_sec <= 0:
        raise BadInputError(f"{ctx}: 'timeout_sec' must be a positive number")

    runs = raw.get("runs", 1)
    if isinstance(runs, bool) or not isinstance(runs, int) or runs < 1:
        raise BadInputError(f"{ctx}: 'runs' must be an integer >= 1")

    artifacts_raw = raw.get("artifacts", [])
    if not isinstance(artifacts_raw, list):
        raise BadInputError(f"{ctx}: 'artifacts' must be a list")
    artifacts = [_parse_artifact_spec(item, ctx) for item in artifacts_raw]

    return {
        "name": name,
        "declared_kind": declared_kind,
        "classified_kind": classified_kind,
        "kind": effective_kind,
        "cmd": cmd,
        "cwd": cwd_raw,
        "resolved_cwd": resolved_cwd,
        "expect_exit": expect_exit,
        "timeout_sec": float(timeout_sec),
        "runs": runs,
        "expect_stdout_contains": _require_str_list(raw, "expect_stdout_contains", ctx),
        "expect_stdout_not_contains": _require_str_list(raw, "expect_stdout_not_contains", ctx),
        "expect_stdout_regex": _validate_regex_list(
            _require_str_list(raw, "expect_stdout_regex", ctx),
            "expect_stdout_regex",
            ctx,
        ),
        "expect_stderr_contains": _require_str_list(raw, "expect_stderr_contains", ctx),
        "expect_stderr_not_contains": _require_str_list(raw, "expect_stderr_not_contains", ctx),
        "expect_stderr_regex": _validate_regex_list(
            _require_str_list(raw, "expect_stderr_regex", ctx),
            "expect_stderr_regex",
            ctx,
        ),
        "artifacts": artifacts,
    }


def load_config(config_path: Path, repo: Path) -> dict[str, Any]:
    if not config_path.is_file():
        raise BadInputError(f"verification config not found: {config_path}")
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BadInputError(f"failed to parse verification config {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise BadInputError(f"{config_path}: root must be a JSON object")

    version = raw.get("version", 1)
    if version != 1:
        raise BadInputError(f"{config_path}: unsupported config version {version!r} (expected 1)")

    require_runtime = raw.get("require_runtime", False)
    if not isinstance(require_runtime, bool):
        raise BadInputError(f"{config_path}: 'require_runtime' must be boolean")

    checks_raw = raw.get("checks")
    if not isinstance(checks_raw, list) or not checks_raw:
        raise BadInputError(f"{config_path}: 'checks' must be a non-empty list")

    checks: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(checks_raw):
        normalized = _normalize_check(item, idx, repo)
        if normalized["name"] in seen_names:
            raise BadInputError(f"{config_path}: duplicate check name '{normalized['name']}'")
        seen_names.add(normalized["name"])
        checks.append(normalized)

    return {
        "version": version,
        "require_runtime": require_runtime,
        "checks": checks,
    }


def _excerpt(text: str) -> str:
    if len(text) <= MAX_EXCERPT_CHARS:
        return text
    return text[:MAX_EXCERPT_CHARS] + f"\n...[truncated {len(text) - MAX_EXCERPT_CHARS} chars]"


def _evaluate_stream_assertions(
    stream_name: str,
    text: str,
    contains: list[str],
    not_contains: list[str],
    regex_patterns: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    assertions: list[dict[str, Any]] = []
    failures: list[str] = []

    for needle in contains:
        ok = needle in text
        assertions.append(
            {"kind": f"{stream_name}_contains", "expected": needle, "passed": ok}
        )
        if not ok:
            failures.append(f"{stream_name} missing expected substring: {needle!r}")

    for needle in not_contains:
        ok = needle not in text
        assertions.append(
            {"kind": f"{stream_name}_not_contains", "forbidden": needle, "passed": ok}
        )
        if not ok:
            failures.append(f"{stream_name} contained forbidden substring: {needle!r}")

    for pattern in regex_patterns:
        ok = re.search(pattern, text, re.MULTILINE) is not None
        assertions.append(
            {"kind": f"{stream_name}_regex", "pattern": pattern, "passed": ok}
        )
        if not ok:
            failures.append(f"{stream_name} did not match regex: {pattern!r}")

    return assertions, failures


def _evaluate_artifact(repo: Path, spec: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    raw_path = spec["path"]
    p = Path(raw_path)
    abs_path = p.resolve() if p.is_absolute() else (repo / p).resolve()
    stored_path = _normalize_repo_rel(repo, abs_path) or str(abs_path)

    exists = abs_path.is_file()
    failures: list[str] = []
    digest: str | None = None
    size_bytes: int | None = None

    if spec["must_exist"] and not exists:
        failures.append(f"artifact missing: {stored_path}")
    elif exists:
        digest, size_bytes = sha256_file(abs_path)
        if spec["non_empty"] and size_bytes == 0:
            failures.append(f"artifact is empty: {stored_path}")

        need_text = bool(spec["contains"] or spec["not_contains"] or spec["regex"] or spec["has_json_equals"])
        if need_text:
            content = abs_path.read_text(encoding="utf-8", errors="replace")
            for needle in spec["contains"]:
                if needle not in content:
                    failures.append(f"artifact {stored_path} missing expected substring: {needle!r}")
            for needle in spec["not_contains"]:
                if needle in content:
                    failures.append(f"artifact {stored_path} contained forbidden substring: {needle!r}")
            for pattern in spec["regex"]:
                if re.search(pattern, content, re.MULTILINE) is None:
                    failures.append(f"artifact {stored_path} did not match regex: {pattern!r}")
            if spec["has_json_equals"]:
                try:
                    parsed = json.loads(content)
                except ValueError as exc:
                    failures.append(f"artifact {stored_path} is not valid JSON: {exc}")
                else:
                    if parsed != spec["json_equals"]:
                        failures.append(
                            f"artifact {stored_path} JSON mismatch: expected {spec['json_equals']!r}, got {parsed!r}"
                        )

    record = {
        "path": stored_path,
        "must_exist": spec["must_exist"],
        "exists": exists,
        "size_bytes": size_bytes,
        "sha256": digest,
        "passed": len(failures) == 0,
        "failures": failures,
    }
    return record, failures


def execute_check(repo: Path, check: dict[str, Any]) -> dict[str, Any]:
    durations_ms: list[float] = []
    last_stdout = ""
    last_stderr = ""
    last_exit: int | None = None
    timed_out = False
    assertions: list[dict[str, Any]] = []
    failures: list[str] = []

    for run_idx in range(1, check["runs"] + 1):
        start = time.perf_counter()
        try:
            proc = subprocess.run(
                check["cmd"],
                shell=True,
                cwd=str(check["resolved_cwd"]),
                capture_output=True,
                text=True,
                timeout=check["timeout_sec"],
                check=False,
            )
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            durations_ms.append(elapsed_ms)
            last_stdout = proc.stdout
            last_stderr = proc.stderr
            last_exit = proc.returncode
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            durations_ms.append(elapsed_ms)
            timed_out = True
            last_stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", errors="replace")
            last_stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", errors="replace")
            last_exit = None
            failures.append(f"run {run_idx}/{check['runs']} timed out after {check['timeout_sec']}s")
            break

        exit_ok = last_exit == check["expect_exit"]
        if run_idx == check["runs"] or not exit_ok:
            assertions.append(
                {
                    "kind": "exit_code",
                    "run": run_idx,
                    "expected": check["expect_exit"],
                    "observed": last_exit,
                    "passed": exit_ok,
                }
            )
        if not exit_ok:
            failures.append(
                f"run {run_idx}/{check['runs']} exit code mismatch: expected {check['expect_exit']}, got {last_exit}"
            )
            break

        out_asserts, out_fails = _evaluate_stream_assertions(
            "stdout",
            last_stdout,
            check["expect_stdout_contains"],
            check["expect_stdout_not_contains"],
            check["expect_stdout_regex"],
        )
        err_asserts, err_fails = _evaluate_stream_assertions(
            "stderr",
            last_stderr,
            check["expect_stderr_contains"],
            check["expect_stderr_not_contains"],
            check["expect_stderr_regex"],
        )
        if run_idx == check["runs"] or out_fails or err_fails:
            assertions.extend(out_asserts)
            assertions.extend(err_asserts)
        if out_fails or err_fails:
            prefix = f"run {run_idx}/{check['runs']}: " if check["runs"] > 1 else ""
            failures.extend(f"{prefix}{msg}" for msg in out_fails + err_fails)
            break

    artifact_records: list[dict[str, Any]] = []
    for art_spec in check["artifacts"]:
        rec, art_fails = _evaluate_artifact(repo, art_spec)
        artifact_records.append(rec)
        failures.extend(art_fails)

    if check["declared_kind"] == "runtime" and check["classified_kind"] == "proxy":
        failures.append(
            f"command {check['cmd']!r} is a compile/lint/stat proxy and cannot be labeled 'runtime'"
        )

    min_ms = min(durations_ms) if durations_ms else 0.0
    max_ms = max(durations_ms) if durations_ms else 0.0
    med_ms = round(statistics.median(durations_ms), 2) if durations_ms else 0.0
    spread_ms = round(max_ms - min_ms, 2)

    return {
        "name": check["name"],
        "kind": check["kind"],
        "classified_kind": check["classified_kind"],
        "cmd": check["cmd"],
        "cwd": check["cwd"],
        "expect_exit": check["expect_exit"],
        "exit_code": last_exit,
        "timed_out": timed_out,
        "runs": check["runs"],
        "runs_completed": len(durations_ms),
        "duration_ms": round(sum(durations_ms), 2),
        "durations_ms": durations_ms,
        "duration_stats_ms": {
            "min": min_ms,
            "median": med_ms,
            "max": max_ms,
            "spread": spread_ms,
        },
        "passed": len(failures) == 0,
        "stdout_sha256": sha256_bytes(last_stdout.encode("utf-8")),
        "stderr_sha256": sha256_bytes(last_stderr.encode("utf-8")),
        "stdout_excerpt": _excerpt(last_stdout),
        "stderr_excerpt": _excerpt(last_stderr),
        "assertions": assertions,
        "artifacts": artifact_records,
        "failures": failures,
    }


def run_verification(
    repo: Path,
    all_checks: list[dict[str, Any]],
    *,
    only_names: list[str] | None = None,
    require_runtime: bool = False,
    require_clean: bool = False,
    config_label: str | None = None,
    out_path: Path,
) -> tuple[dict[str, Any], int]:
    """Execute selected checks, enforce proxy/clean gates, and write receipt.json."""
    if only_names:
        by_name = {c["name"]: c for c in all_checks}
        unknown = [n for n in only_names if n not in by_name]
        if unknown:
            raise BadInputError(f"unknown check name(s) in --only: {', '.join(unknown)}")
        selected_checks = [by_name[n] for n in only_names]
    else:
        selected_checks = list(all_checks)

    registered_runtime_names = [c["name"] for c in all_checks if c["kind"] == "runtime"]
    selected_runtime_names = [c["name"] for c in selected_checks if c["kind"] == "runtime"]
    proxy_only = len(selected_runtime_names) == 0

    receipt_rel = _normalize_repo_rel(repo, out_path)
    artifact_rels: set[str] = set()
    for check in selected_checks:
        for art in check["artifacts"]:
            p = Path(art["path"])
            abs_p = p.resolve() if p.is_absolute() else (repo / p).resolve()
            rel = _normalize_repo_rel(repo, abs_p)
            if rel:
                artifact_rels.add(rel)

    ignore_before = {receipt_rel} if receipt_rel else set()
    git_before = inspect_git_state(repo, ignore_untracked_paths=ignore_before)

    violations: list[dict[str, str]] = []
    if proxy_only and (registered_runtime_names or require_runtime):
        if registered_runtime_names:
            detail = (
                "selected checks are compile/lint proxies only while runtime checks are registered "
                f"({', '.join(registered_runtime_names)}); run empirical runtime checks"
            )
        else:
            detail = (
                "no runtime check selected while --require-runtime is active; "
                "compile/lint proxies do not prove runtime behavior"
            )
        violations.append({"code": "proxy_only_rejected", "message": detail})

    if require_clean and git_before["dirty"]:
        violations.append(
            {
                "code": "dirty_worktree",
                "message": (
                    f"working tree has {len(git_before['dirty_files'])} uncommitted path(s); "
                    "commit before verifying with --require-clean"
                ),
            }
        )

    results: list[dict[str, Any]] = []
    for check in selected_checks:
        results.append(execute_check(repo, check))

    ignore_after = set(artifact_rels)
    if receipt_rel:
        ignore_after.add(receipt_rel)
    git_after = inspect_git_state(repo, ignore_untracked_paths=ignore_after)

    checks_passed = sum(1 for r in results if r["passed"])
    checks_failed = len(results) - checks_passed
    runtime_total = sum(1 for r in results if r["kind"] == "runtime")
    runtime_passed = sum(1 for r in results if r["kind"] == "runtime" and r["passed"])
    proxy_total = sum(1 for r in results if r["kind"] == "proxy")
    total_duration_ms = round(sum(r["duration_ms"] for r in results), 2)

    if checks_failed > 0:
        failed_names = [r["name"] for r in results if not r["passed"]]
        violations.append(
            {
                "code": "check_failed",
                "message": f"{checks_failed} check(s) failed: {', '.join(failed_names)}",
            }
        )

    if git_after["head_sha"] != git_before["head_sha"]:
        violations.append(
            {
                "code": "head_moved_during_run",
                "message": (
                    f"git HEAD changed during verification "
                    f"({git_before['head_sha'][:12]} -> {git_after['head_sha'][:12]})"
                ),
            }
        )

    passed = len(violations) == 0
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "repo": str(repo.resolve()),
        "config_path": config_label,
        "require_runtime": bool(require_runtime or bool(registered_runtime_names)),
        "passed": passed,
        "proxy_only": proxy_only,
        "git": git_after,
        "summary": {
            "checks_total": len(results),
            "checks_passed": checks_passed,
            "checks_failed": checks_failed,
            "runtime_checks_total": runtime_total,
            "runtime_checks_passed": runtime_passed,
            "proxy_checks_total": proxy_total,
            "total_duration_ms": total_duration_ms,
        },
        "violations": violations,
        "checks": results,
    }

    atomic_write_json(out_path, receipt)
    return receipt, (0 if passed else 1)


def check_receipt(
    repo: Path,
    receipt_path: Path,
    *,
    allow_dirty: bool = False,
    max_age_sec: float | None = None,
) -> tuple[dict[str, Any], int]:
    """Verify an existing receipt is fresh at current HEAD, clean, empirical, and passing."""
    if not receipt_path.is_file():
        raise BadInputError(f"receipt file not found: {receipt_path}")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BadInputError(f"failed to parse receipt {receipt_path}: {exc}") from exc

    if not isinstance(receipt, dict):
        raise BadInputError(f"{receipt_path}: receipt root must be a JSON object")
    if receipt.get("schema_version") != SCHEMA_VERSION:
        raise BadInputError(
            f"{receipt_path}: unsupported schema_version {receipt.get('schema_version')!r}"
        )

    git_meta = receipt.get("git")
    checks = receipt.get("checks")
    if not isinstance(git_meta, dict) or not isinstance(git_meta.get("head_sha"), str):
        raise BadInputError(f"{receipt_path}: missing 'git.head_sha'")
    if not isinstance(checks, list):
        raise BadInputError(f"{receipt_path}: missing 'checks' list")

    receipt_rel = _normalize_repo_rel(repo, receipt_path)
    artifact_rels: set[str] = set()
    for check in checks:
        if isinstance(check, dict) and isinstance(check.get("artifacts"), list):
            for art in check["artifacts"]:
                if isinstance(art, dict) and isinstance(art.get("path"), str):
                    p = Path(art["path"])
                    abs_p = p.resolve() if p.is_absolute() else (repo / p).resolve()
                    rel = _normalize_repo_rel(repo, abs_p)
                    if rel:
                        artifact_rels.add(rel)

    ignore_untracked = set(artifact_rels)
    if receipt_rel:
        ignore_untracked.add(receipt_rel)
    current_git = inspect_git_state(repo, ignore_untracked_paths=ignore_untracked)

    failures: list[dict[str, str]] = []

    recorded_sha = git_meta["head_sha"].strip()
    if recorded_sha != current_git["head_sha"]:
        failures.append(
            {
                "code": "stale_sha",
                "message": (
                    f"receipt HEAD ({recorded_sha[:12]}) != current HEAD ({current_git['head_sha'][:12]}); "
                    "re-run verification at current HEAD"
                ),
            }
        )

    recorded_dirty = bool(git_meta.get("dirty", False))
    recorded_fp = git_meta.get("worktree_fingerprint")
    if not allow_dirty:
        if recorded_dirty:
            failures.append(
                {
                    "code": "dirty_receipt",
                    "message": "receipt was recorded on a dirty working tree; commit changes and re-verify",
                }
            )
        if current_git["dirty"]:
            failures.append(
                {
                    "code": "dirty_worktree",
                    "message": (
                        f"working tree is dirty ({len(current_git['dirty_files'])} path(s)); "
                        "commit changes and re-verify"
                    ),
                }
            )
    elif recorded_fp != current_git["worktree_fingerprint"]:
        failures.append(
            {
                "code": "dirty_mismatch",
                "message": (
                    "working tree state changed since receipt was recorded; "
                    "re-run verification on the current tree"
                ),
            }
        )

    if max_age_sec is not None:
        created_raw = receipt.get("created_at_utc")
        if not isinstance(created_raw, str):
            failures.append(
                {"code": "missing_timestamp", "message": "receipt missing valid 'created_at_utc'"}
            )
        else:
            try:
                created_dt = datetime.fromisoformat(created_raw)
                if created_dt.tzinfo is None:
                    created_dt = created_dt.replace(tzinfo=timezone.utc)
                age_sec = (datetime.now(timezone.utc) - created_dt).total_seconds()
                if age_sec > max_age_sec:
                    failures.append(
                        {
                            "code": "receipt_expired",
                            "message": f"receipt is {round(age_sec, 1)}s old (max allowed: {max_age_sec}s)",
                        }
                    )
            except ValueError:
                failures.append(
                    {"code": "invalid_timestamp", "message": f"unparseable created_at_utc: {created_raw!r}"}
                )

    if receipt.get("passed") is not True:
        failures.append(
            {"code": "failed_receipt", "message": "receipt recorded a failing verification run"}
        )

    if not checks:
        failures.append({"code": "no_checks", "message": "receipt contains zero executed checks"})

    runtime_passed = 0
    for idx, check in enumerate(checks):
        if not isinstance(check, dict):
            failures.append({"code": "malformed_check", "message": f"checks[{idx}] is not an object"})
            continue
        name = str(check.get("name", f"check-{idx}"))
        cmd = str(check.get("cmd", ""))
        declared_kind = check.get("kind")
        classified_kind = classify_command_kind(cmd) if cmd else "proxy"
        effective_kind = "proxy" if (declared_kind == "proxy" or classified_kind == "proxy") else "runtime"

        if check.get("passed") is not True:
            failures.append(
                {"code": "failed_check", "message": f"check '{name}' did not pass"}
            )
        elif effective_kind == "runtime":
            runtime_passed += 1

        artifacts = check.get("artifacts", [])
        if isinstance(artifacts, list):
            for art in artifacts:
                if not isinstance(art, dict) or not isinstance(art.get("path"), str):
                    continue
                if not art.get("must_exist", True):
                    continue
                art_path = Path(art["path"])
                abs_art = art_path.resolve() if art_path.is_absolute() else (repo / art_path).resolve()
                if not abs_art.is_file():
                    failures.append(
                        {
                            "code": "missing_artifact",
                            "message": f"artifact for check '{name}' no longer exists: {art['path']}",
                        }
                    )
                    continue
                expected_sha = art.get("sha256")
                if isinstance(expected_sha, str) and expected_sha:
                    current_sha, _ = sha256_file(abs_art)
                    if current_sha != expected_sha:
                        failures.append(
                            {
                                "code": "artifact_modified",
                                "message": (
                                    f"artifact '{art['path']}' changed since verification "
                                    f"({expected_sha[:12]} -> {current_sha[:12]})"
                                ),
                            }
                        )

    if receipt.get("proxy_only") is True or runtime_passed == 0:
        failures.append(
            {
                "code": "proxy_only",
                "message": (
                    "receipt contains no passing runtime verification check; "
                    "compile/lint proxies do not satisfy Layer 3 verification"
                ),
            }
        )

    ok = len(failures) == 0
    report = {
        "ok": ok,
        "verdict": "VALID" if ok else "INVALID",
        "repo": str(repo.resolve()),
        "receipt": str(receipt_path.resolve()),
        "head_sha": current_git["head_sha"],
        "receipt_head_sha": recorded_sha,
        "runtime_checks_passed": runtime_passed,
        "failures": failures,
    }
    return report, (0 if ok else 1)


def format_run_report(receipt: dict[str, Any], out_path: Path) -> str:
    verdict = "PASS" if receipt["passed"] else "FAIL"
    s = receipt["summary"]
    g = receipt["git"]
    lines = [
        f"# Verification Receipt: {verdict}",
        f"- Receipt: `{out_path}`",
        f"- Repo HEAD: `{g['head_sha'][:12]}` (branch `{g['branch']}`, dirty: `{g['dirty']}`)",
        (
            f"- Checks: {s['checks_passed']}/{s['checks_total']} passed "
            f"(runtime: {s['runtime_checks_passed']}/{s['runtime_checks_total']}, "
            f"proxy: {s['proxy_checks_total']}, duration: {s['total_duration_ms']}ms)"
        ),
    ]
    if receipt["proxy_only"] and receipt["passed"]:
        lines.append(
            "- Warning: proxy-only run recorded; `check` will reject this receipt until a runtime check passes."
        )
    if receipt["violations"]:
        lines.append("")
        lines.append("## Violations")
        for v in receipt["violations"]:
            lines.append(f"- [{v['code']}] {v['message']}")

    lines.append("")
    lines.append("## Checks")
    for c in receipt["checks"]:
        status = "PASS" if c["passed"] else "FAIL"
        stats = c["duration_stats_ms"]
        timing = (
            f"{c['duration_ms']}ms"
            if c["runs"] == 1
            else f"{c['runs_completed']}/{c['runs']} runs, median {stats['median']}ms, spread {stats['spread']}ms"
        )
        lines.append(f"- [{status}] `{c['name']}` ({c['kind']}, exit={c['exit_code']}, {timing}): `{c['cmd']}`")
        for fail in c["failures"]:
            lines.append(f"  - {fail}")
        for art in c["artifacts"]:
            art_sha = art["sha256"][:12] if art["sha256"] else "missing"
            lines.append(f"  - artifact `{art['path']}` (exists={art['exists']}, sha256={art_sha})")
    return "\n".join(lines)


def format_check_report(report: dict[str, Any]) -> str:
    lines = [
        f"# Receipt Check: {report['verdict']}",
        f"- Receipt: `{report['receipt']}`",
        f"- Current HEAD: `{report['head_sha'][:12]}` (receipt HEAD: `{report['receipt_head_sha'][:12]}`)",
        f"- Passing runtime checks: {report['runtime_checks_passed']}",
    ]
    if report["failures"]:
        lines.append("")
        lines.append("## Failures")
        for f in report["failures"]:
            lines.append(f"- [{f['code']}] {f['message']}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_receipt.py",
        description="Run empirical Layer 3 verification checks and validate SHA-bound receipts.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_run = sub.add_parser("run", help="Run verification checks and write a SHA-bound receipt.")
    p_run.add_argument("--repo", default=".", help="Git repository root (default: '.').")
    p_run.add_argument("--config", default=None, help="Path to .verify.json config.")
    p_run.add_argument("--cmd", default=None, help="Single shell command to run without .verify.json.")
    p_run.add_argument("--name", default="cli-check", help="Check name when using --cmd.")
    p_run.add_argument("--kind", choices=["runtime", "proxy"], default=None, help="Check kind when using --cmd.")
    p_run.add_argument("--cwd", default=".", help="Working directory relative to --repo when using --cmd.")
    p_run.add_argument("--expect-exit", type=int, default=None, help="Expected exit code when using --cmd (default: 0).")
    p_run.add_argument("--expect-stdout", action="append", default=[], help="Required stdout substring (repeatable, --cmd only).")
    p_run.add_argument("--forbid-stdout", action="append", default=[], help="Forbidden stdout substring (repeatable, --cmd only).")
    p_run.add_argument("--expect-stdout-regex", action="append", default=[], help="Required stdout regex (repeatable, --cmd only).")
    p_run.add_argument("--expect-stderr", action="append", default=[], help="Required stderr substring (repeatable, --cmd only).")
    p_run.add_argument("--forbid-stderr", action="append", default=[], help="Forbidden stderr substring (repeatable, --cmd only).")
    p_run.add_argument("--expect-stderr-regex", action="append", default=[], help="Required stderr regex (repeatable, --cmd only).")
    p_run.add_argument("--expect-artifact", action="append", default=[], help="Required output file path (repeatable, --cmd only).")
    p_run.add_argument("--artifact-non-empty", action="store_true", help="Require --expect-artifact files to be non-empty.")
    p_run.add_argument("--runs", type=int, default=None, help="Number of executions for timing spread (--cmd only, default: 1).")
    p_run.add_argument("--timeout", type=float, default=None, help="Timeout in seconds (--cmd only, default: 60).")
    p_run.add_argument("--only", action="append", default=[], help="Run only named check(s) from config (repeatable).")
    p_run.add_argument("--require-runtime", action="store_true", help="Fail if zero runtime checks execute.")
    p_run.add_argument("--require-clean", action="store_true", help="Fail if the git working tree is dirty.")
    p_run.add_argument("--out", default=None, help="Receipt output path (default: <repo>/.verify-receipt.json).")
    p_run.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    p_check = sub.add_parser("check", help="Validate an existing receipt against current git HEAD and artifacts.")
    p_check.add_argument("--repo", default=".", help="Git repository root (default: '.').")
    p_check.add_argument("--receipt", default=None, help="Path to receipt JSON (default: <repo>/.verify-receipt.json).")
    p_check.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow dirty trees only if worktree fingerprint matches the receipt exactly.",
    )
    p_check.add_argument(
        "--max-age-sec",
        type=float,
        default=None,
        help="Maximum allowed receipt age in seconds (must be > 0).",
    )
    p_check.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    return parser


def _cmd_only_flags_used(args: argparse.Namespace) -> list[str]:
    used: list[str] = []
    if args.name != "cli-check":
        used.append("--name")
    if args.kind is not None:
        used.append("--kind")
    if args.cwd != ".":
        used.append("--cwd")
    if args.expect_exit is not None:
        used.append("--expect-exit")
    if args.expect_stdout:
        used.append("--expect-stdout")
    if args.forbid_stdout:
        used.append("--forbid-stdout")
    if args.expect_stdout_regex:
        used.append("--expect-stdout-regex")
    if args.expect_stderr:
        used.append("--expect-stderr")
    if args.forbid_stderr:
        used.append("--forbid-stderr")
    if args.expect_stderr_regex:
        used.append("--expect-stderr-regex")
    if args.expect_artifact:
        used.append("--expect-artifact")
    if args.artifact_non_empty:
        used.append("--artifact-non-empty")
    if args.runs is not None:
        used.append("--runs")
    if args.timeout is not None:
        used.append("--timeout")
    return used


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        repo = Path(args.repo).resolve()
        if args.subcommand == "run":
            if args.config is not None and args.cmd is not None:
                raise BadInputError("pass either --config or --cmd, not both")

            out_path = Path(args.out).resolve() if args.out else (repo / ".verify-receipt.json")

            if args.cmd is not None:
                if args.only:
                    raise BadInputError("--only cannot be used with --cmd")
                raw_check: dict[str, Any] = {
                    "name": args.name,
                    "cmd": args.cmd,
                    "cwd": args.cwd,
                    "expect_exit": 0 if args.expect_exit is None else args.expect_exit,
                    "timeout_sec": 60.0 if args.timeout is None else args.timeout,
                    "runs": 1 if args.runs is None else args.runs,
                    "expect_stdout_contains": args.expect_stdout,
                    "expect_stdout_not_contains": args.forbid_stdout,
                    "expect_stdout_regex": args.expect_stdout_regex,
                    "expect_stderr_contains": args.expect_stderr,
                    "expect_stderr_not_contains": args.forbid_stderr,
                    "expect_stderr_regex": args.expect_stderr_regex,
                    "artifacts": [
                        {"path": p, "must_exist": True, "non_empty": args.artifact_non_empty}
                        for p in args.expect_artifact
                    ],
                }
                if args.kind is not None:
                    raw_check["kind"] = args.kind
                checks = [_normalize_check(raw_check, 0, repo)]
                require_runtime = bool(args.require_runtime)
                config_label = None
            else:
                extra_flags = _cmd_only_flags_used(args)
                if extra_flags:
                    raise BadInputError(
                        f"CLI check flag(s) {', '.join(extra_flags)} require --cmd"
                    )
                config_path = Path(args.config).resolve() if args.config else (repo / ".verify.json")
                cfg = load_config(config_path, repo)
                checks = cfg["checks"]
                require_runtime = bool(args.require_runtime or cfg["require_runtime"])
                config_label = _normalize_repo_rel(repo, config_path) or str(config_path)

            receipt, exit_code = run_verification(
                repo,
                checks,
                only_names=args.only or None,
                require_runtime=require_runtime,
                require_clean=args.require_clean,
                config_label=config_label,
                out_path=out_path,
            )
            if args.as_json:
                print(json.dumps(receipt, indent=2, sort_keys=True))
            else:
                print(format_run_report(receipt, out_path))
            return exit_code

        if args.subcommand == "check":
            if args.max_age_sec is not None and args.max_age_sec <= 0:
                raise BadInputError("--max-age-sec must be > 0")
            receipt_path = (
                Path(args.receipt).resolve()
                if args.receipt
                else (repo / ".verify-receipt.json")
            )
            report, exit_code = check_receipt(
                repo,
                receipt_path,
                allow_dirty=args.allow_dirty,
                max_age_sec=args.max_age_sec,
            )
            if args.as_json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print(format_check_report(report))
            return exit_code

        raise BadInputError(f"unknown subcommand: {args.subcommand}")
    except BadInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
