#!/usr/bin/env python3
"""Deterministic chaos/fuzzing, replay-seed corpus, and Layer 2 promotion runner.

Stdlib-only lever for skills/rat-playtest:
- fuzz:    run a target command across N deterministic seeds with bounded
           concurrency and per-run timeouts, deduplicate failure signatures,
           and persist every failing seed to a versioned corpus directory.
- replay:  replay every saved seed in the corpus deterministically with zero
           silent skips, reporting PASS / FAIL / FLAKY counts cleanly.
- promote: verify saved seeds reproduce reliably (or validate corpus integrity)
           and emit a runnable unittest regression module and/or JSON manifest
           so Layer 3 chaos discoveries lock permanently into Layer 2 CI.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_CORPUS = ".rat-seeds"
MANIFEST_FILENAME = "manifest.json"
DEFAULT_CONCURRENCY = 4
DEFAULT_TIMEOUT_SEC = 30.0
DEFAULT_REPLAY_ATTEMPTS = 2
DEFAULT_REPRO_RUNS = 2
EXCERPT_LIMIT = 1000

NOOP_COMMANDS = frozenset({":", "true", "exit 0", "return 0"})
CRASH_STDERR_MARKERS = (
    "Traceback (most recent call last):",
    "Segmentation fault",
    "AssertionError",
    "RuntimeError",
    "panic:",
    "FATAL",
    "SIGSEGV",
    "SIGABRT",
)
ERROR_LINE_RE = re.compile(
    r"(?:Error|Exception|FATAL|Segmentation fault|panic)\s*:",
    re.IGNORECASE,
)
HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
ISO_TS_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)
PID_RE = re.compile(r"\bpid\s*[=:]\s*\d+\b", re.IGNORECASE)
SEED_KV_RE = re.compile(r"\bseed\s*[=:]\s*-?\d+\b", re.IGNORECASE)
NUMBER_RE = re.compile(r"\b\d+\b")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_text(path: Path, text: str) -> None:
    """Write text to a temp file in the same directory and atomically rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


def is_noop_command(cmd: str) -> bool:
    normalized = " ".join((cmd or "").strip().split()).lower()
    if not normalized:
        return True
    return normalized in NOOP_COMMANDS


def resolve_command(template: str, seed: int) -> str:
    return template.replace("{seed}", str(seed))


def resolve_git_head(cwd: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha if re.fullmatch(r"[0-9a-fA-F]{7,40}", sha) else None


def _coerce_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _excerpt(text: str, limit: int = EXCERPT_LIMIT) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[-limit:]


def classify_failure(exit_code: int | None, timed_out: bool, stderr: str) -> str:
    if timed_out:
        return "timeout"
    if exit_code in (126, 127):
        return "cmd_error"
    if exit_code is not None and (exit_code < 0 or exit_code > 128):
        return "crash"
    if any(marker in stderr for marker in CRASH_STDERR_MARKERS):
        return "crash"
    return "nonzero_exit"


def normalize_stderr_for_signature(stderr: str, seed: int) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return "<empty-stderr>"

    error_lines = [line for line in lines if ERROR_LINE_RE.search(line)]
    if error_lines:
        target = error_lines[-1]
    elif "Traceback (most recent call last):" in stderr:
        target = lines[-1]
    else:
        target = lines[0]

    norm = ISO_TS_RE.sub("<TS>", target)
    norm = HEX_ADDR_RE.sub("<HEX>", norm)
    norm = PID_RE.sub("pid=<PID>", norm)
    norm = SEED_KV_RE.sub("seed=<SEED>", norm)
    norm = re.sub(rf"(?<![\w-]){re.escape(str(seed))}(?![\w-])", "<SEED>", norm)
    norm = NUMBER_RE.sub("<N>", norm)
    norm = " ".join(norm.split()).lower()
    return norm[:200]


def compute_failure_signature(
    failure_class: str,
    exit_code: int | None,
    stderr: str,
    seed: int,
) -> tuple[str, str]:
    norm_err = normalize_stderr_for_signature(stderr, seed)
    sig_key = f"{failure_class}|exit={exit_code}|{norm_err}"
    sig_hash = hashlib.sha256(sig_key.encode("utf-8")).hexdigest()[:12]
    return sig_hash, sig_key


def run_single_seed(
    command: str,
    seed: int,
    cwd: Path,
    timeout_sec: float,
) -> dict[str, Any]:
    resolved = resolve_command(command, seed)
    env = os.environ.copy()
    env["RAT_SEED"] = str(seed)

    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            resolved,
            cwd=str(cwd),
            shell=True,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        exit_code: int | None = proc.returncode
        stdout = _coerce_text(proc.stdout)
        stderr = _coerce_text(proc.stderr)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout = _coerce_text(exc.stdout)
        stderr = _coerce_text(exc.stderr)
        if not stderr.strip():
            stderr = f"timeout after {timeout_sec}s"

    duration_ms = int((time.monotonic() - started) * 1000)
    passed = (not timed_out) and (exit_code == 0)

    if passed:
        return {
            "seed": seed,
            "passed": True,
            "failure_class": None,
            "exit_code": 0,
            "duration_ms": duration_ms,
            "resolved_command": resolved,
            "stdout_excerpt": _excerpt(stdout),
            "stderr_excerpt": _excerpt(stderr),
            "failure_signature": None,
            "signature_key": None,
        }

    failure_class = classify_failure(exit_code, timed_out, stderr)
    sig_hash, sig_key = compute_failure_signature(failure_class, exit_code, stderr, seed)
    return {
        "seed": seed,
        "passed": False,
        "failure_class": failure_class,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "resolved_command": resolved,
        "stdout_excerpt": _excerpt(stdout),
        "stderr_excerpt": _excerpt(stderr),
        "failure_signature": sig_hash,
        "signature_key": sig_key,
    }


def _emit_error(message: str, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": message}, indent=2))
    else:
        print(f"error: {message}", file=sys.stderr)
    return 2


def run_fuzz(
    *,
    command: str,
    runs: int,
    start_seed: int,
    concurrency: int,
    timeout_sec: float,
    corpus: Path,
    cwd: Path,
) -> dict[str, Any]:
    seeds = [start_seed + offset for offset in range(runs)]
    git_head = resolve_git_head(cwd)

    results_by_seed: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        future_map = {
            pool.submit(run_single_seed, command, seed, cwd, timeout_sec): seed
            for seed in seeds
        }
        for fut in as_completed(future_map):
            rec = fut.result()
            results_by_seed[rec["seed"]] = rec

    ordered_results = [results_by_seed[s] for s in seeds]
    counts_by_class = {
        "crash": 0,
        "nonzero_exit": 0,
        "timeout": 0,
        "cmd_error": 0,
    }
    failures: list[dict[str, Any]] = []
    saved_files: list[str] = []
    sig_buckets: dict[str, dict[str, Any]] = {}

    for rec in ordered_results:
        if rec["passed"]:
            continue
        fclass = str(rec["failure_class"])
        counts_by_class[fclass] = counts_by_class.get(fclass, 0) + 1

        seed_payload = {
            "schema_version": SCHEMA_VERSION,
            "seed": rec["seed"],
            "command": command,
            "resolved_command": rec["resolved_command"],
            "failure_class": fclass,
            "exit_code": rec["exit_code"],
            "stderr_excerpt": rec["stderr_excerpt"],
            "stdout_excerpt": rec["stdout_excerpt"],
            "failure_signature": rec["failure_signature"],
            "signature_key": rec["signature_key"],
            "git_head": git_head,
            "timeout_sec": timeout_sec,
            "duration_ms": rec["duration_ms"],
            "recorded_at": utc_now_iso(),
        }
        seed_path = corpus / f"{rec['seed']}.json"
        atomic_write_json(seed_path, seed_payload)
        saved_files.append(str(seed_path))
        failures.append(seed_payload)

        sig = str(rec["failure_signature"])
        bucket = sig_buckets.get(sig)
        if bucket is None:
            sig_buckets[sig] = {
                "failure_signature": sig,
                "signature_key": rec["signature_key"],
                "failure_class": fclass,
                "count": 1,
                "seeds": [rec["seed"]],
                "sample_stderr": rec["stderr_excerpt"][:240],
            }
        else:
            bucket["count"] += 1
            bucket["seeds"].append(rec["seed"])

    signatures = sorted(
        sig_buckets.values(),
        key=lambda item: (-item["count"], item["failure_signature"]),
    )

    passed_count = runs - len(failures)
    return {
        "ok": len(failures) == 0,
        "subcommand": "fuzz",
        "command": command,
        "cwd": str(cwd.resolve()),
        "corpus": str(corpus),
        "git_head": git_head,
        "start_seed": start_seed,
        "runs": runs,
        "concurrency": concurrency,
        "timeout_sec": timeout_sec,
        "passed_count": passed_count,
        "failed_count": len(failures),
        "unique_signature_count": len(signatures),
        "counts_by_class": counts_by_class,
        "saved_seed_files": sorted(saved_files),
        "signatures": signatures,
        "failures": failures,
    }


def _iter_seed_files(corpus: Path) -> list[Path]:
    return sorted(
        p for p in corpus.iterdir()
        if p.is_file()
        and p.suffix == ".json"
        and not p.name.startswith(".")
        and p.name != MANIFEST_FILENAME
    )


def load_corpus_entries(corpus: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load all JSON seed files from corpus without silently skipping corrupt files."""
    files = _iter_seed_files(corpus)
    valid: list[dict[str, Any]] = []
    corrupt: list[dict[str, Any]] = []

    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            corrupt.append({"file": str(path), "error": f"invalid JSON: {exc}"})
            continue

        if not isinstance(raw, dict):
            corrupt.append({"file": str(path), "error": "seed entry must be a JSON object"})
            continue

        seed = raw.get("seed")
        cmd = raw.get("command")
        if isinstance(seed, bool) or not isinstance(seed, int):
            corrupt.append({"file": str(path), "error": "missing or non-integer 'seed'"})
            continue
        if not isinstance(cmd, str) or is_noop_command(cmd):
            corrupt.append({"file": str(path), "error": "missing or no-op 'command'"})
            continue

        timeout_val = raw.get("timeout_sec", DEFAULT_TIMEOUT_SEC)
        if isinstance(timeout_val, bool) or not isinstance(timeout_val, (int, float)) or timeout_val <= 0:
            corrupt.append({"file": str(path), "error": "invalid 'timeout_sec' (must be > 0)"})
            continue

        valid.append({
            "file": str(path),
            "seed": seed,
            "command": cmd,
            "timeout_sec": float(timeout_val),
            "failure_signature": raw.get("failure_signature"),
            "signature_key": raw.get("signature_key"),
            "failure_class": raw.get("failure_class"),
            "git_head": raw.get("git_head"),
            "raw": raw,
        })

    valid.sort(key=lambda item: (item["seed"], item["file"]))
    corrupt.sort(key=lambda item: item["file"])
    return valid, corrupt


def _replay_one_entry(
    entry: dict[str, Any],
    *,
    cmd_override: str | None,
    timeout_override: float | None,
    attempts: int,
    cwd: Path,
) -> dict[str, Any]:
    command = cmd_override if cmd_override is not None else entry["command"]
    timeout_sec = timeout_override if timeout_override is not None else entry["timeout_sec"]
    seed = entry["seed"]

    passed_attempts = 0
    failed_attempts = 0
    exit_codes: list[int | None] = []
    last_failure_class: str | None = None
    last_stderr = ""

    for _ in range(attempts):
        rec = run_single_seed(command, seed, cwd, timeout_sec)
        exit_codes.append(rec["exit_code"])
        if rec["passed"]:
            passed_attempts += 1
        else:
            failed_attempts += 1
            last_failure_class = rec["failure_class"]
            last_stderr = rec["stderr_excerpt"]

    if failed_attempts == 0:
        status = "PASS"
    elif passed_attempts == 0:
        status = "FAIL"
    else:
        status = "FLAKY"

    return {
        "seed": seed,
        "file": entry["file"],
        "command": command,
        "status": status,
        "attempts": attempts,
        "passed_attempts": passed_attempts,
        "failed_attempts": failed_attempts,
        "exit_codes": exit_codes,
        "failure_class": last_failure_class,
        "failure_signature": entry.get("failure_signature"),
        "stderr_excerpt": last_stderr,
        "error": None,
    }


def run_replay(
    *,
    corpus: Path,
    cmd_override: str | None,
    attempts: int,
    concurrency: int,
    timeout_override: float | None,
    cwd: Path,
) -> dict[str, Any]:
    valid, corrupt = load_corpus_entries(corpus)
    git_head = resolve_git_head(cwd)

    results_by_file: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        future_map = {
            pool.submit(
                _replay_one_entry,
                entry,
                cmd_override=cmd_override,
                timeout_override=timeout_override,
                attempts=attempts,
                cwd=cwd,
            ): entry["file"]
            for entry in valid
        }
        for fut in as_completed(future_map):
            rec = fut.result()
            results_by_file[rec["file"]] = rec

    ordered_results: list[dict[str, Any]] = [
        results_by_file[entry["file"]] for entry in valid
    ]
    for bad in corrupt:
        ordered_results.append({
            "seed": None,
            "file": bad["file"],
            "command": None,
            "status": "FAIL",
            "attempts": 0,
            "passed_attempts": 0,
            "failed_attempts": 0,
            "exit_codes": [],
            "failure_class": "corrupt_seed",
            "failure_signature": None,
            "stderr_excerpt": "",
            "error": bad["error"],
        })

    pass_count = sum(1 for r in ordered_results if r["status"] == "PASS")
    fail_count = sum(1 for r in ordered_results if r["status"] == "FAIL")
    flaky_count = sum(1 for r in ordered_results if r["status"] == "FLAKY")

    return {
        "ok": fail_count == 0 and flaky_count == 0,
        "subcommand": "replay",
        "corpus": str(corpus),
        "cwd": str(cwd.resolve()),
        "git_head": git_head,
        "attempts": attempts,
        "total_seeds": len(ordered_results),
        "pass_count": pass_count,
        "fail_count": fail_count,
        "flaky_count": flaky_count,
        "corrupt_count": len(corrupt),
        "results": ordered_results,
    }


def _seed_method_name(seed: int) -> str:
    if seed < 0:
        return f"test_replay_seed_neg_{abs(seed)}"
    return f"test_replay_seed_{seed}"


def render_unittest_module(promoted: list[dict[str, Any]]) -> str:
    """Render a standalone Layer 2 unittest regression module for promoted seeds."""
    lines = [
        '"""Permanent Layer 2 replay-seed regression tests generated by rat_runner.py."""',
        "",
        "from __future__ import annotations",
        "",
        "import os",
        "import subprocess",
        "import unittest",
        "",
        "",
        "def _run_replay_seed(seed: int, command: str, timeout_sec: float) -> subprocess.CompletedProcess:",
        "    resolved = command.replace('{seed}', str(seed))",
        "    env = os.environ.copy()",
        "    env['RAT_SEED'] = str(seed)",
        "    cwd = os.environ.get('RAT_CWD') or None",
        "    return subprocess.run(",
        "        resolved,",
        "        cwd=cwd,",
        "        shell=True,",
        "        env=env,",
        "        capture_output=True,",
        "        text=True,",
        "        timeout=timeout_sec,",
        "        check=False,",
        "    )",
        "",
        "",
        "class TestRatReplaySeeds(unittest.TestCase):",
    ]

    for entry in promoted:
        seed = entry["seed"]
        command = entry["command"]
        timeout_sec = entry["timeout_sec"]
        sig = entry.get("failure_signature") or "unknown"
        fclass = entry.get("failure_class") or "unknown"
        method = _seed_method_name(seed)
        msg_prefix = f"Replay seed {seed} ({fclass}, sig={sig}) regressed with exit "
        lines.extend([
            f"    def {method}(self) -> None:",
            f"        proc = _run_replay_seed({seed!r}, {command!r}, {timeout_sec!r})",
            "        self.assertEqual(",
            "            proc.returncode,",
            "            0,",
            f"            {msg_prefix!r} + f'{{proc.returncode}}:\\n{{proc.stderr}}',",
            "        )",
            "",
        ])

    lines.extend([
        'if __name__ == "__main__":',
        "    unittest.main()",
        "",
    ])
    return "\n".join(lines)


def _update_manifest(manifest_path: Path, promoted: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    existing_by_seed: dict[int, dict[str, Any]] = {}
    if manifest_path.exists():
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("seeds"), list):
            raise ValueError(f"existing manifest is malformed: {manifest_path}")
        for item in raw["seeds"]:
            if isinstance(item, dict) and isinstance(item.get("seed"), int) and not isinstance(item.get("seed"), bool):
                existing_by_seed[item["seed"]] = item

    for entry in promoted:
        existing_by_seed[entry["seed"]] = {
            "seed": entry["seed"],
            "command": entry["command"],
            "timeout_sec": entry["timeout_sec"],
            "failure_class": entry.get("failure_class"),
            "failure_signature": entry.get("failure_signature"),
            "signature_key": entry.get("signature_key"),
            "git_head": entry.get("git_head"),
            "verified_mode": mode,
        }

    ordered = [existing_by_seed[s] for s in sorted(existing_by_seed)]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": utc_now_iso(),
        "count": len(ordered),
        "seeds": ordered,
    }
    atomic_write_json(manifest_path, manifest)
    return manifest


def run_promote(
    *,
    corpus: Path,
    target_seed: int | None,
    mode: str,
    repro_runs: int,
    cmd_override: str | None,
    timeout_override: float | None,
    cwd: Path,
    out_path: Path | None,
    manifest_path: Path | None,
) -> tuple[int, dict[str, Any]]:
    valid, corrupt = load_corpus_entries(corpus)

    if target_seed is not None:
        selected = [e for e in valid if e["seed"] == target_seed]
        if not selected:
            return 2, {
                "ok": False,
                "error": f"seed {target_seed} not found in corpus {corpus}",
            }
        corrupt_to_report: list[dict[str, Any]] = []
    else:
        if not valid and not corrupt:
            return 2, {
                "ok": False,
                "error": f"no replay seed files found in corpus {corpus}",
            }
        selected = valid
        corrupt_to_report = corrupt

    promoted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for bad in corrupt_to_report:
        rejected.append({
            "seed": None,
            "file": bad["file"],
            "reason": f"corrupt corpus entry: {bad['error']}",
        })

    for entry in selected:
        raw = entry["raw"]
        sig = raw.get("failure_signature")
        fclass = raw.get("failure_class")
        if not isinstance(sig, str) or not sig.strip():
            rejected.append({
                "seed": entry["seed"],
                "file": entry["file"],
                "reason": "corpus integrity error: missing non-empty 'failure_signature'",
            })
            continue
        if not isinstance(fclass, str) or not fclass.strip():
            rejected.append({
                "seed": entry["seed"],
                "file": entry["file"],
                "reason": "corpus integrity error: missing non-empty 'failure_class'",
            })
            continue

        command = cmd_override if cmd_override is not None else entry["command"]
        timeout_sec = timeout_override if timeout_override is not None else entry["timeout_sec"]

        if mode == "integrity":
            promoted.append({
                **entry,
                "command": command,
                "timeout_sec": timeout_sec,
                "verification": {"mode": "integrity", "runs": 0, "status": "VALID"},
            })
            continue

        replay_rec = _replay_one_entry(
            entry,
            cmd_override=command,
            timeout_override=timeout_sec,
            attempts=repro_runs,
            cwd=cwd,
        )
        if mode == "repro":
            if replay_rec["status"] == "FAIL" and replay_rec["failed_attempts"] == repro_runs:
                promoted.append({
                    **entry,
                    "command": command,
                    "timeout_sec": timeout_sec,
                    "verification": {
                        "mode": "repro",
                        "runs": repro_runs,
                        "failed_attempts": replay_rec["failed_attempts"],
                        "status": "REPRODUCED",
                    },
                })
            else:
                rejected.append({
                    "seed": entry["seed"],
                    "file": entry["file"],
                    "reason": (
                        f"seed did not reproduce reliably ({replay_rec['failed_attempts']}/{repro_runs} "
                        f"failures, status={replay_rec['status']})"
                    ),
                })
        elif mode == "fixed":
            if replay_rec["status"] == "PASS" and replay_rec["passed_attempts"] == repro_runs:
                promoted.append({
                    **entry,
                    "command": command,
                    "timeout_sec": timeout_sec,
                    "verification": {
                        "mode": "fixed",
                        "runs": repro_runs,
                        "passed_attempts": replay_rec["passed_attempts"],
                        "status": "FIXED",
                    },
                })
            else:
                rejected.append({
                    "seed": entry["seed"],
                    "file": entry["file"],
                    "reason": (
                        f"seed is not reliably fixed ({replay_rec['passed_attempts']}/{repro_runs} "
                        f"passes, status={replay_rec['status']})"
                    ),
                })

    ok = len(rejected) == 0 and len(promoted) > 0
    generated_code = render_unittest_module(promoted) if ok else None

    if ok and out_path is not None and generated_code is not None:
        atomic_write_text(out_path, generated_code)

    manifest_written: str | None = None
    if ok and manifest_path is not None:
        try:
            _update_manifest(manifest_path, promoted, mode)
            manifest_written = str(manifest_path)
        except Exception as exc:
            return 2, {"ok": False, "error": str(exc)}

    report = {
        "ok": ok,
        "subcommand": "promote",
        "mode": mode,
        "corpus": str(corpus),
        "cwd": str(cwd.resolve()),
        "repro_runs": repro_runs if mode != "integrity" else 0,
        "promoted_count": len(promoted),
        "rejected_count": len(rejected),
        "out_file": str(out_path) if (ok and out_path is not None) else None,
        "manifest_file": manifest_written,
        "promoted_seeds": [p["seed"] for p in promoted],
        "rejected": rejected,
        "generated_unittest": generated_code if out_path is None else None,
    }
    return (0 if ok else 1), report


def _format_fuzz_text(report: dict[str, Any]) -> str:
    verdict = "PASS" if report["ok"] else "FAIL"
    lines = [
        f"# Rat Playtest Fuzz: {verdict}",
        f"- Runs: {report['runs']} (seeds {report['start_seed']}..{report['start_seed'] + report['runs'] - 1})",
        f"- Passed: {report['passed_count']} | Failed: {report['failed_count']} | Unique signatures: {report['unique_signature_count']}",
        f"- Classes: crash={report['counts_by_class']['crash']}, nonzero_exit={report['counts_by_class']['nonzero_exit']}, timeout={report['counts_by_class']['timeout']}, cmd_error={report['counts_by_class']['cmd_error']}",
        f"- Corpus: {report['corpus']} | HEAD: {report['git_head'] or 'none'}",
    ]
    if report["signatures"]:
        lines.append("")
        lines.append("## Deduplicated Failure Signatures")
        for sig in report["signatures"]:
            seeds_preview = ", ".join(str(s) for s in sig["seeds"][:10])
            if len(sig["seeds"]) > 10:
                seeds_preview += f", ... (+{len(sig['seeds']) - 10} more)"
            lines.append(
                f"- `{sig['failure_signature']}` [{sig['failure_class']}] x{sig['count']} "
                f"(seeds: {seeds_preview}): {sig['signature_key']}"
            )
    return "\n".join(lines)


def _format_replay_text(report: dict[str, Any]) -> str:
    verdict = "PASS" if report["ok"] else "FAIL"
    lines = [
        f"# Rat Playtest Replay: {verdict}",
        f"- Corpus: {report['corpus']} | Attempts per seed: {report['attempts']} | HEAD: {report['git_head'] or 'none'}",
        f"- Summary: PASS={report['pass_count']} | FAIL={report['fail_count']} | FLAKY={report['flaky_count']} (total={report['total_seeds']}, corrupt={report['corrupt_count']})",
    ]
    for rec in report["results"]:
        if rec["error"]:
            lines.append(f"- [FAIL] {rec['file']}: {rec['error']}")
        else:
            lines.append(
                f"- [{rec['status']}] seed={rec['seed']} "
                f"({rec['passed_attempts']}/{rec['attempts']} passed, exits={rec['exit_codes']})"
            )
    return "\n".join(lines)


def _format_promote_text(report: dict[str, Any]) -> str:
    verdict = "PROMOTED" if report["ok"] else "REJECTED"
    lines = [
        f"# Rat Playtest Promote: {verdict}",
        f"- Mode: {report['mode']} | Promoted: {report['promoted_count']} | Rejected: {report['rejected_count']}",
    ]
    if report["out_file"]:
        lines.append(f"- Generated unittest: {report['out_file']}")
    if report["manifest_file"]:
        lines.append(f"- Updated manifest: {report['manifest_file']}")
    if report["rejected"]:
        lines.append("")
        lines.append("## Rejected Entries")
        for rej in report["rejected"]:
            lines.append(f"- seed={rej['seed']} ({rej['file']}): {rej['reason']}")
    if report.get("generated_unittest"):
        lines.append("")
        lines.append(report["generated_unittest"].rstrip())
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rat_runner.py",
        description="Deterministic chaos/fuzzing and replay-seed regression runner.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_fuzz = sub.add_parser("fuzz", help="Fuzz a target command across N deterministic seeds.")
    p_fuzz.add_argument("--cmd", required=True, help="Target command (supports {seed} and RAT_SEED env var).")
    p_fuzz.add_argument("--runs", type=int, required=True, help="Number of deterministic integer seeds to run.")
    p_fuzz.add_argument("--start-seed", type=int, default=1, help="Starting integer seed (default: 1).")
    p_fuzz.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help=f"Max concurrent worker processes (default: {DEFAULT_CONCURRENCY}).",
    )
    p_fuzz.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SEC,
        help=f"Per-run timeout in seconds (default: {DEFAULT_TIMEOUT_SEC}).",
    )
    p_fuzz.add_argument(
        "--corpus",
        default=DEFAULT_CORPUS,
        help=f"Directory for persisted replay-seed JSON files (default: {DEFAULT_CORPUS}).",
    )
    p_fuzz.add_argument("--cwd", default=".", help="Working directory for target command execution.")
    p_fuzz.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON output.")

    p_replay = sub.add_parser("replay", help="Deterministically replay every saved seed in the corpus.")
    p_replay.add_argument(
        "--corpus",
        default=DEFAULT_CORPUS,
        help=f"Directory containing replay-seed JSON files (default: {DEFAULT_CORPUS}).",
    )
    p_replay.add_argument("--cmd", default=None, help="Optional command template override.")
    p_replay.add_argument(
        "--attempts",
        type=int,
        default=DEFAULT_REPLAY_ATTEMPTS,
        help=f"Executions per seed to detect flakes (default: {DEFAULT_REPLAY_ATTEMPTS}).",
    )
    p_replay.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help=f"Max concurrent seeds replayed in parallel (default: {DEFAULT_CONCURRENCY}).",
    )
    p_replay.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Optional per-run timeout override in seconds.",
    )
    p_replay.add_argument("--cwd", default=".", help="Working directory for target command execution.")
    p_replay.add_argument(
        "--allow-empty",
        action="store_true",
        help="Exit 0 when the corpus directory exists and contains 0 seed files.",
    )
    p_replay.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON output.")

    p_promote = sub.add_parser(
        "promote",
        help="Verify saved seeds and emit a runnable Layer 2 unittest module and/or manifest.",
    )
    p_promote.add_argument(
        "--corpus",
        default=DEFAULT_CORPUS,
        help=f"Directory containing replay-seed JSON files (default: {DEFAULT_CORPUS}).",
    )
    p_promote.add_argument("--seed", type=int, default=None, help="Promote only this specific integer seed.")
    p_promote.add_argument(
        "--mode",
        choices=("repro", "fixed", "integrity"),
        default="repro",
        help="repro: verify reliable failure before fix; fixed: verify reliable pass; integrity: schema check only.",
    )
    p_promote.add_argument(
        "--repro-runs",
        type=int,
        default=DEFAULT_REPRO_RUNS,
        help=f"Verification runs per seed for repro/fixed modes (default: {DEFAULT_REPRO_RUNS}).",
    )
    p_promote.add_argument("--cmd", default=None, help="Optional command template override.")
    p_promote.add_argument("--timeout", type=float, default=None, help="Optional per-run timeout override in seconds.")
    p_promote.add_argument("--cwd", default=".", help="Working directory for target command execution.")
    p_promote.add_argument(
        "--out",
        default=None,
        help="Path to write the generated runnable unittest Python regression file.",
    )
    p_promote.add_argument(
        "--manifest",
        default=None,
        help="Optional JSON manifest path to write or update idempotently.",
    )
    p_promote.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON output.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "as_json", False))

    cwd = Path(args.cwd)
    if not cwd.is_dir():
        return _emit_error(f"--cwd does not exist or is not a directory: {cwd}", as_json)

    if args.subcommand == "fuzz":
        if is_noop_command(args.cmd):
            return _emit_error("--cmd must be a non-empty, non-noop command", as_json)
        if args.runs <= 0:
            return _emit_error("--runs must be a positive integer", as_json)
        if args.concurrency <= 0:
            return _emit_error("--concurrency must be a positive integer", as_json)
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            return _emit_error("--timeout must be a finite number greater than 0", as_json)
        corpus = Path(args.corpus)
        if corpus.exists() and not corpus.is_dir():
            return _emit_error(f"--corpus path exists and is not a directory: {corpus}", as_json)

        report = run_fuzz(
            command=args.cmd,
            runs=args.runs,
            start_seed=args.start_seed,
            concurrency=args.concurrency,
            timeout_sec=args.timeout,
            corpus=corpus,
            cwd=cwd,
        )
        print(json.dumps(report, indent=2) if as_json else _format_fuzz_text(report))
        return 0 if report["ok"] else 1

    if args.subcommand == "replay":
        corpus = Path(args.corpus)
        if not corpus.is_dir():
            return _emit_error(f"corpus directory does not exist: {corpus}", as_json)
        if args.cmd is not None and is_noop_command(args.cmd):
            return _emit_error("--cmd override must not be empty or a no-op", as_json)
        if args.attempts <= 0:
            return _emit_error("--attempts must be a positive integer", as_json)
        if args.concurrency <= 0:
            return _emit_error("--concurrency must be a positive integer", as_json)
        if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
            return _emit_error("--timeout must be a finite number greater than 0", as_json)

        seed_files = _iter_seed_files(corpus)
        if not seed_files and not args.allow_empty:
            return _emit_error(
                f"no replay seed files found in {corpus} (pass --allow-empty to permit an empty corpus)",
                as_json,
            )

        report = run_replay(
            corpus=corpus,
            cmd_override=args.cmd,
            attempts=args.attempts,
            concurrency=args.concurrency,
            timeout_override=args.timeout,
            cwd=cwd,
        )
        print(json.dumps(report, indent=2) if as_json else _format_replay_text(report))
        return 0 if report["ok"] else 1

    if args.subcommand == "promote":
        corpus = Path(args.corpus)
        if not corpus.is_dir():
            return _emit_error(f"corpus directory does not exist: {corpus}", as_json)
        if args.cmd is not None and is_noop_command(args.cmd):
            return _emit_error("--cmd override must not be empty or a no-op", as_json)
        if args.repro_runs <= 0:
            return _emit_error("--repro-runs must be a positive integer", as_json)
        if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
            return _emit_error("--timeout must be a finite number greater than 0", as_json)

        code, report = run_promote(
            corpus=corpus,
            target_seed=args.seed,
            mode=args.mode,
            repro_runs=args.repro_runs,
            cmd_override=args.cmd,
            timeout_override=args.timeout,
            cwd=cwd,
            out_path=Path(args.out) if args.out else None,
            manifest_path=Path(args.manifest) if args.manifest else None,
        )
        if code == 2:
            return _emit_error(str(report.get("error", "invalid arguments")), as_json)
        print(json.dumps(report, indent=2) if as_json else _format_promote_text(report))
        return code

    return _emit_error(f"unknown subcommand: {args.subcommand}", as_json)


if __name__ == "__main__":
    sys.exit(main())
