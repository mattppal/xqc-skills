#!/usr/bin/env python3
"""Rerun-verified evidence gate for gauntlet/megacook findings and replay seeds.

Two modes:
- verify-bug   (Wave 2): reruns every reported repro_cmd; strips unproven/hallucinated findings.
- verify-fixed (Wave 4): reruns every saved replay seed; passes ONLY when 100% of seeds now exit 0.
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
    from ._common import atomic_write_json, is_noop_command, read_json_file
except ImportError:
    from _common import atomic_write_json, is_noop_command, read_json_file


def _extract_findings(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        if isinstance(raw.get("proven"), list):
            items = raw["proven"]
        elif isinstance(raw.get("findings"), list):
            items = raw["findings"]
        elif isinstance(raw.get("replay_seeds"), list):
            items = raw["replay_seeds"]
        else:
            raise ValueError("input JSON must be a list or an object with 'findings', 'proven', or 'replay_seeds'")
    else:
        raise ValueError("input JSON must be a list or object")

    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"finding[{idx}] must be an object")
        out.append(item)
    return out


def run_replay_gate(
    findings: list[dict[str, Any]],
    repo: Path,
    *,
    mode: str = "verify-bug",
    timeout_sec: int = 60,
    filter_only: bool = False,
) -> dict[str, Any]:
    """Rerun every finding's repro_cmd against repo and classify proven vs stripped/still-failing."""
    if mode not in ("verify-bug", "verify-fixed"):
        raise ValueError(f"unsupported mode: {mode}")

    proven: list[dict[str, Any]] = []
    stripped: list[dict[str, Any]] = []
    passed_seeds: list[dict[str, Any]] = []
    still_failing: list[dict[str, Any]] = []
    seen_repros: set[tuple[str, str]] = set()

    for idx, item in enumerate(findings):
        fid = str(item.get("id") or f"F{idx + 1}")
        summary = str(item.get("summary", "")).strip()
        repro_cmd = str(item.get("repro_cmd", "")).strip()
        seed = str(item["seed"]) if item.get("seed") is not None else None
        expected_fail_exit = item.get("expected_fail_exit")

        record: dict[str, Any] = {
            "id": fid,
            "summary": summary,
            "repro_cmd": repro_cmd,
            "seed": seed,
            "worker_id": item.get("worker_id"),
            "severity": item.get("severity", "medium"),
        }

        if not repro_cmd or is_noop_command(repro_cmd):
            record["verdict"] = "UNPROVEN_NO_REPRO" if mode == "verify-bug" else "INVALID_REPLAY_CMD"
            record["exit_code"] = None
            record["detail"] = "missing or no-op repro_cmd"
            (stripped if mode == "verify-bug" else still_failing).append(record)
            continue

        dedupe_key = (repro_cmd, seed or "")
        if dedupe_key in seen_repros:
            continue
        seen_repros.add(dedupe_key)

        started = time.monotonic()
        try:
            proc = subprocess.run(
                repro_cmd,
                cwd=str(repo),
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            duration_ms = int((time.monotonic() - started) * 1000)
            record["exit_code"] = proc.returncode
            record["duration_ms"] = duration_ms
            record["stdout_excerpt"] = proc.stdout.strip()[:300]
            record["stderr_excerpt"] = proc.stderr.strip()[:300]

            if proc.returncode in (126, 127):
                record["verdict"] = "UNPROVEN_CMD_NOT_FOUND" if mode == "verify-bug" else "STILL_FAILING_CMD_ERROR"
                record["detail"] = f"command failed to launch (exit {proc.returncode})"
                (stripped if mode == "verify-bug" else still_failing).append(record)
            elif mode == "verify-bug":
                reproduced = (
                    proc.returncode == expected_fail_exit
                    if isinstance(expected_fail_exit, int) and expected_fail_exit != 0
                    else proc.returncode != 0
                )
                if reproduced:
                    record["verdict"] = "PROVEN"
                    record["detail"] = f"reproduced failure with exit {proc.returncode} in {duration_ms}ms"
                    proven.append(record)
                else:
                    record["verdict"] = "UNPROVEN_DID_NOT_FAIL"
                    record["detail"] = (
                        f"expected non-zero/exit {expected_fail_exit or '!=0'}, got exit {proc.returncode}"
                    )
                    stripped.append(record)
            else:
                if proc.returncode == 0:
                    record["verdict"] = "FIXED"
                    record["detail"] = f"replay seed passed (exit 0) in {duration_ms}ms"
                    passed_seeds.append(record)
                else:
                    record["verdict"] = "REGRESSION_STILL_FAILING"
                    record["detail"] = f"replay seed still fails with exit {proc.returncode}"
                    still_failing.append(record)
        except subprocess.TimeoutExpired:
            record["exit_code"] = None
            record["duration_ms"] = int((time.monotonic() - started) * 1000)
            record["verdict"] = "UNPROVEN_TIMEOUT" if mode == "verify-bug" else "REGRESSION_TIMEOUT"
            record["detail"] = f"timed out after {timeout_sec}s"
            (stripped if mode == "verify-bug" else still_failing).append(record)

    if mode == "verify-bug":
        ok = (len(stripped) == 0) if not filter_only else True
        return {
            "ok": ok,
            "mode": mode,
            "repo": str(repo.resolve()),
            "total_evaluated": len(proven) + len(stripped),
            "proven_count": len(proven),
            "stripped_count": len(stripped),
            "proven": proven,
            "stripped": stripped,
            "replay_seeds": [
                {"id": p["id"], "seed": p["seed"], "repro_cmd": p["repro_cmd"], "summary": p["summary"]}
                for p in proven
            ],
        }

    return {
        "ok": len(still_failing) == 0,
        "mode": mode,
        "repo": str(repo.resolve()),
        "total_seeds": len(passed_seeds) + len(still_failing),
        "fixed_count": len(passed_seeds),
        "still_failing_count": len(still_failing),
        "fixed": passed_seeds,
        "still_failing": still_failing,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rerun reported repro commands/replay seeds to prove bugs (Wave 2) or prove fixes (Wave 4)."
    )
    parser.add_argument(
        "--findings",
        required=True,
        help="Path to JSON file containing findings list, aggregate scorecard, or prior replay-gate report",
    )
    parser.add_argument("--repo", default=".", help="Repository path to execute repro commands in")
    parser.add_argument(
        "--mode",
        choices=("verify-bug", "verify-fixed"),
        default="verify-bug",
        help="verify-bug drops unproven claims; verify-fixed requires 100%% of replay seeds to exit 0",
    )
    parser.add_argument("--timeout-sec", type=int, default=60, help="Per-command timeout in seconds")
    parser.add_argument(
        "--filter-only",
        action="store_true",
        help="In verify-bug mode, exit 0 even when unproven claims were stripped so callers can consume proven[]",
    )
    parser.add_argument("--out", default=None, help="Optional path to write replay report JSON")
    args = parser.parse_args(argv)

    if args.timeout_sec <= 0:
        print(json.dumps({"ok": False, "error": "--timeout-sec must be positive"}, indent=2))
        return 2

    repo = Path(args.repo)
    if not repo.is_dir():
        print(json.dumps({"ok": False, "error": f"repo directory not found: {repo}"}, indent=2))
        return 2

    try:
        findings = _extract_findings(read_json_file(Path(args.findings)))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"failed to read findings: {exc}"}, indent=2))
        return 2

    report = run_replay_gate(
        findings,
        repo,
        mode=args.mode,
        timeout_sec=args.timeout_sec,
        filter_only=args.filter_only,
    )
    if args.out:
        atomic_write_json(Path(args.out), report)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
