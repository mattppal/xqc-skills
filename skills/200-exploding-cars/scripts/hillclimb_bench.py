#!/usr/bin/env python3
"""Deterministic benchmark runner and statistical comparator for performance hillclimbing.

Encodes Lauren Tan's (@poteto) Explain the Number, benchmark-checklist, Prove It Works,
and Subtract Before You Add principles into zero-dependency Python 3 stdlib tooling:
  - measure: run a workload with discarded warmups + N measured runs, compute robust
    statistics (median, p95, min, max, Q1, Q3, IQR, relative spread), bind git HEAD SHA
    and host metadata, and fail when variance exceeds --max-spread.
  - compare: compare baseline.json and candidate.json, verify matching workload/unit,
    reject noisy or overlapping-IQR claims, enforce optional --target and
    --min-improvement-pct thresholds, and emit a deterministic verdict.
  - interleave: alternate baseline and candidate commands (A, B, A, B, ...) to cancel
    thermal/load drift and run the same statistical comparison.

Exit codes:
  0: measurement within spread budget, or comparison passed its gate
  1: measurement exceeded spread budget (NOISY), or comparison gate failed
  2: invalid CLI input, failed workload run, missing metric/work match, or mismatched reports
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_RUNS = 5
MIN_STRICT_RUNS = 3
DEFAULT_WARMUP = 1
DEFAULT_MAX_SPREAD = 0.15
DEFAULT_TIMEOUT_SEC = 60.0


def percentile(sorted_values: list[float], p: float) -> float:
    """Compute linear-interpolated percentile (R-7 / NumPy default) on sorted values."""
    if not sorted_values:
        raise ValueError("Cannot compute percentile of empty sample list")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (len(sorted_values) - 1) * (p / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    frac = pos - lo
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac)


def compute_stats(samples: list[float]) -> dict[str, Any]:
    if not samples:
        raise ValueError("samples must be non-empty")
    ordered = sorted(float(v) for v in samples)
    med = percentile(ordered, 50.0)
    q1 = percentile(ordered, 25.0)
    q3 = percentile(ordered, 75.0)
    p95 = percentile(ordered, 95.0)
    iqr = q3 - q1
    mean = sum(ordered) / len(ordered)

    if abs(med) > 0.0:
        rel_spread: float | None = iqr / abs(med)
    elif iqr == 0.0:
        rel_spread = 0.0
    else:
        rel_spread = None

    return {
        "count": len(ordered),
        "min": round(ordered[0], 6),
        "q1": round(q1, 6),
        "median": round(med, 6),
        "q3": round(q3, 6),
        "p95": round(p95, 6),
        "max": round(ordered[-1], 6),
        "mean": round(mean, 6),
        "iqr": round(iqr, 6),
        "relative_spread": round(rel_spread, 6) if rel_spread is not None else None,
        "relative_spread_pct": round(rel_spread * 100.0, 2) if rel_spread is not None else None,
    }


def _git_cmd(cwd: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def collect_git_metadata(cwd: Path) -> dict[str, Any]:
    head_sha = _git_cmd(cwd, ["rev-parse", "HEAD"])
    if head_sha is None:
        return {
            "in_git_repo": False,
            "head_sha": None,
            "branch": None,
            "dirty": None,
        }
    branch = _git_cmd(cwd, ["rev-parse", "--abbrev-ref", "HEAD"])
    status_out = _git_cmd(cwd, ["status", "--porcelain"])
    return {
        "in_git_repo": True,
        "head_sha": head_sha,
        "branch": branch,
        "dirty": bool(status_out) if status_out is not None else None,
    }


def collect_env_metadata() -> dict[str, Any]:
    load_avg: list[float] | None = None
    if hasattr(os, "getloadavg"):
        try:
            load_avg = [round(v, 3) for v in os.getloadavg()]
        except OSError:
            load_avg = None
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "load_avg": load_avg,
    }


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def compile_regex(pattern: str | None, flag_name: str) -> re.Pattern[str] | None:
    if pattern is None:
        return None
    try:
        return re.compile(pattern, re.MULTILINE)
    except re.error as exc:
        raise ValueError(f"invalid {flag_name} regex {pattern!r}: {exc}") from exc


def extract_numeric(pattern: re.Pattern[str], text: str, label: str) -> float:
    match = pattern.search(text)
    if not match:
        raise RuntimeError(f"{label} regex {pattern.pattern!r} did not match stdout")
    raw = match.group(1) if match.lastindex and match.lastindex >= 1 else match.group(0)
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise RuntimeError(
            f"{label} regex {pattern.pattern!r} matched non-numeric token {raw!r}"
        ) from exc
    if not math.isfinite(value):
        raise RuntimeError(f"{label} extracted non-finite value {value!r}")
    return value


def run_once(
    cmd: str,
    *,
    cwd: Path,
    timeout: float,
    metric_re: re.Pattern[str] | None,
    work_re: re.Pattern[str] | None,
) -> tuple[float, float, float | None]:
    """Execute workload command once and return (metric_value, wall_ms, work_count)."""
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"workload command timed out after {timeout}s: {cmd}") from exc
    except OSError as exc:
        raise RuntimeError(f"failed to launch workload command: {exc}") from exc
    wall_ms = (time.perf_counter() - start) * 1000.0

    if proc.returncode != 0:
        stderr_snippet = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = stderr_snippet[-1][:200] if stderr_snippet else "no output"
        raise RuntimeError(
            f"workload command failed with exit code {proc.returncode}: {detail}"
        )

    work_count: float | None = None
    if work_re is not None:
        work_count = extract_numeric(work_re, proc.stdout, "work-regex")
        if work_count <= 0:
            raise RuntimeError(
                f"work-regex reported non-positive work count ({work_count}); work did not happen"
            )

    if metric_re is not None:
        value = extract_numeric(metric_re, proc.stdout, "metric-regex")
    else:
        value = wall_ms

    return value, wall_ms, work_count


def validate_run_params(
    *,
    cmd: str,
    runs: int,
    allow_low_n: bool,
    warmup: int,
    max_spread: float,
    timeout: float,
    cwd: Path,
) -> None:
    if not cmd or not cmd.strip():
        raise ValueError("--cmd must be a non-empty command")
    if runs < 1:
        raise ValueError(f"--runs must be >= 1 (got {runs})")
    if runs < MIN_STRICT_RUNS and not allow_low_n:
        raise ValueError(
            f"--runs {runs} is below minimum {MIN_STRICT_RUNS}; single or 2-run benchmarks "
            "cannot separate signal from noise (pass --allow-low-n to override explicitly)"
        )
    if warmup < 0:
        raise ValueError(f"--warmup must be >= 0 (got {warmup})")
    if not math.isfinite(max_spread) or max_spread < 0.0:
        raise ValueError(f"--max-spread must be a finite number >= 0 (got {max_spread})")
    if not math.isfinite(timeout) or timeout <= 0.0:
        raise ValueError(f"--timeout must be a finite number > 0 (got {timeout})")
    if not cwd.is_dir():
        raise ValueError(f"--cwd does not exist or is not a directory: {cwd}")


def build_measurement_report(
    *,
    cmd: str,
    cwd: Path,
    metric_name: str,
    metric_regex: str | None,
    work_regex: str | None,
    unit: str,
    direction: str,
    warmup: int,
    runs: int,
    max_spread: float,
    measurement_mode: str,
    limiter: str | None,
    samples: list[float],
    wall_ms_samples: list[float],
    work_counts: list[float],
    git_meta: dict[str, Any],
    env_meta: dict[str, Any],
) -> dict[str, Any]:
    stats = compute_stats(samples)
    rel_spread = stats["relative_spread"]
    exceeds_spread = rel_spread is None or rel_spread > max_spread
    status = "NOISY" if exceeds_spread else "OK"
    warnings: list[str] = []
    if exceeds_spread:
        if rel_spread is None:
            warnings.append(
                f"Relative spread is undefined (median=0, IQR={stats['iqr']}) "
                f"and exceeds --max-spread {max_spread:.4f}."
            )
        else:
            warnings.append(
                f"Relative spread {rel_spread:.4f} ({rel_spread * 100.0:.2f}%) exceeds "
                f"--max-spread {max_spread:.4f} ({max_spread * 100.0:.2f}%). "
                "Stabilize the machine or workload before claiming a result."
            )
    if git_meta.get("dirty"):
        warnings.append("Git working tree has uncommitted changes; record diff with this report.")

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "measurement",
        "status": status,
        "max_spread": max_spread,
        "exceeds_max_spread": exceeds_spread,
        "limiter": limiter,
        "workload": {
            "cmd": cmd,
            "cwd": str(cwd.resolve()),
            "metric_name": metric_name,
            "metric_regex": metric_regex,
            "work_regex": work_regex,
            "unit": unit,
            "direction": direction,
            "warmup": warmup,
            "runs": runs,
            "measurement_mode": measurement_mode,
        },
        "stats": stats,
        "samples": [round(v, 6) for v in samples],
        "wall_ms_samples": [round(v, 6) for v in wall_ms_samples],
        "work_counts": [round(v, 6) for v in work_counts] if work_counts else None,
        "git": git_meta,
        "environment": env_meta,
        "warnings": warnings,
    }


def format_measure_text(report: dict[str, Any]) -> str:
    w = report["workload"]
    s = report["stats"]
    g = report["git"]
    spread_str = (
        f"{s['relative_spread_pct']:.2f}%"
        if s["relative_spread_pct"] is not None
        else "undefined (median=0)"
    )
    lines = [
        f"# Hillclimb Benchmark Measurement: {report['status']}",
        f"- Metric: `{w['metric_name']}` ({w['unit']}, {w['direction']} is better)",
        f"- Command: `{w['cmd']}`",
        f"- Runs: {s['count']} measured (warmup: {w['warmup']} discarded, mode: {w['measurement_mode']})",
        (
            f"- Stats: median={s['median']} {w['unit']} | p95={s['p95']} | "
            f"min={s['min']} | max={s['max']} | IQR={s['iqr']} (spread={spread_str}, "
            f"limit={report['max_spread'] * 100.0:.2f}%)"
        ),
        f"- Git HEAD: `{g['head_sha'] or 'none'}` (dirty={g['dirty']})",
    ]
    if report.get("limiter"):
        lines.append(f"- Limiter: {report['limiter']}")
    if report.get("work_counts"):
        lines.append(f"- Work verified: min={min(report['work_counts'])}, max={max(report['work_counts'])}")
    for warn in report["warnings"]:
        lines.append(f"- WARNING: {warn}")
    return "\n".join(lines)


def _validate_report_shape(data: Any, label: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError(f"{label} report must be a JSON object")
    for key in ("workload", "stats", "samples"):
        if key not in data:
            raise ValueError(f"{label} report missing required key {key!r}")
    workload = data["workload"]
    samples = data["samples"]
    if not isinstance(workload, dict):
        raise ValueError(f"{label} report 'workload' must be an object")
    for wkey in ("cmd", "unit", "direction"):
        if wkey not in workload or not isinstance(workload[wkey], str) or not workload[wkey]:
            raise ValueError(f"{label} report workload missing non-empty string {wkey!r}")
    if workload["direction"] not in {"lower", "higher"}:
        raise ValueError(f"{label} report direction must be 'lower' or 'higher'")
    if not isinstance(samples, list) or not samples:
        raise ValueError(f"{label} report 'samples' must be a non-empty list")
    try:
        numeric = [float(x) for x in samples]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} report 'samples' contains non-numeric value") from exc
    if any(not math.isfinite(x) for x in numeric):
        raise ValueError(f"{label} report 'samples' contains non-finite value")
    return data


def compare_reports(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    target: float | None = None,
    min_improvement_pct: float = 0.0,
    max_spread_override: float | None = None,
    hold: bool = False,
    require_same_cmd: bool = True,
) -> dict[str, Any]:
    _validate_report_shape(baseline, "baseline")
    _validate_report_shape(candidate, "candidate")

    if not math.isfinite(min_improvement_pct) or min_improvement_pct < 0.0:
        raise ValueError(f"--min-improvement-pct must be >= 0 (got {min_improvement_pct})")
    if max_spread_override is not None and (
        not math.isfinite(max_spread_override) or max_spread_override < 0.0
    ):
        raise ValueError(f"--max-spread must be >= 0 (got {max_spread_override})")
    if target is not None and not math.isfinite(target):
        raise ValueError(f"--target must be finite (got {target})")

    bw = baseline["workload"]
    cw = candidate["workload"]
    if require_same_cmd and bw["cmd"] != cw["cmd"]:
        raise ValueError(
            f"workload command mismatch: baseline={bw['cmd']!r} vs candidate={cw['cmd']!r}"
        )
    if bw["unit"] != cw["unit"]:
        raise ValueError(f"metric unit mismatch: baseline={bw['unit']!r} vs candidate={cw['unit']!r}")
    if bw["direction"] != cw["direction"]:
        raise ValueError(
            f"metric direction mismatch: baseline={bw['direction']!r} vs candidate={cw['direction']!r}"
        )
    if bw.get("metric_regex") != cw.get("metric_regex"):
        raise ValueError(
            f"metric regex mismatch: baseline={bw.get('metric_regex')!r} "
            f"vs candidate={cw.get('metric_regex')!r}"
        )

    b_stats = compute_stats([float(v) for v in baseline["samples"]])
    c_stats = compute_stats([float(v) for v in candidate["samples"]])

    direction = bw["direction"]
    unit = bw["unit"]
    max_spread = (
        max_spread_override
        if max_spread_override is not None
        else float(
            min(
                baseline.get("max_spread", DEFAULT_MAX_SPREAD),
                candidate.get("max_spread", DEFAULT_MAX_SPREAD),
            )
        )
    )

    b_med = b_stats["median"]
    c_med = c_stats["median"]
    delta = c_med - b_med
    signed_gain = (b_med - c_med) if direction == "lower" else (c_med - b_med)

    if abs(b_med) > 0.0:
        improvement_pct = (signed_gain / abs(b_med)) * 100.0
    elif signed_gain == 0.0:
        improvement_pct = 0.0
    else:
        improvement_pct = 100.0 if signed_gain > 0.0 else -100.0

    speedup_ratio: float | None = None
    if b_med > 0.0 and c_med > 0.0:
        speedup_ratio = round((b_med / c_med) if direction == "lower" else (c_med / b_med), 4)

    b_spread = b_stats["relative_spread"]
    c_spread = c_stats["relative_spread"]
    baseline_noisy = b_spread is None or b_spread > max_spread
    candidate_noisy = c_spread is None or c_spread > max_spread
    side_spread_noisy = baseline_noisy or candidate_noisy

    b_q1, b_q3, b_iqr = b_stats["q1"], b_stats["q3"], b_stats["iqr"]
    c_q1, c_q3, c_iqr = c_stats["q1"], c_stats["q3"], c_stats["iqr"]

    iqr_overlaps = not (c_q3 < b_q1 or b_q3 < c_q1)
    noise_floor = max(b_iqr, c_iqr)
    clears_noise_floor = abs(signed_gain) > noise_floor
    clears_noise_band = (not iqr_overlaps) and clears_noise_floor

    target_met: bool | None = None
    if target is not None:
        target_met = (c_med <= target) if direction == "lower" else (c_med >= target)

    min_improvement_met = improvement_pct >= min_improvement_pct

    reasons: list[str] = []
    if signed_gain < 0.0 and clears_noise_band:
        verdict = "REGRESSED"
        reasons.append(
            f"Candidate regressed by {abs(improvement_pct):.2f}% "
            f"({b_med} -> {c_med} {unit}) outside the noise band."
        )
    elif side_spread_noisy:
        verdict = "NOISY"
        if baseline_noisy:
            reasons.append(
                f"Baseline relative spread ({b_stats['relative_spread_pct']}%) "
                f"exceeds max_spread ({max_spread * 100.0:.2f}%)."
            )
        if candidate_noisy:
            reasons.append(
                f"Candidate relative spread ({c_stats['relative_spread_pct']}%) "
                f"exceeds max_spread ({max_spread * 100.0:.2f}%)."
            )
    elif signed_gain == 0.0:
        verdict = "UNCHANGED"
        reasons.append(f"Median unchanged ({b_med} -> {c_med} {unit}).")
    elif not clears_noise_band:
        verdict = "NOISY"
        if iqr_overlaps:
            reasons.append(
                f"IQR intervals overlap (baseline [{b_q1}, {b_q3}] vs candidate [{c_q1}, {c_q3}]); "
                "cannot separate delta from run-to-run noise."
            )
        if not clears_noise_floor:
            reasons.append(
                f"Effect size ({abs(signed_gain):.6g} {unit}) does not exceed "
                f"noise floor (max IQR = {noise_floor:.6g} {unit})."
            )
    elif signed_gain > 0.0:
        if not min_improvement_met:
            verdict = "UNCHANGED"
            reasons.append(
                f"Real improvement ({improvement_pct:.2f}%) is below "
                f"--min-improvement-pct ({min_improvement_pct:.2f}%)."
            )
        else:
            verdict = "IMPROVED"
            reasons.append(
                f"Candidate improved by {improvement_pct:.2f}% ({b_med} -> {c_med} {unit}) "
                "with non-overlapping IQRs and low spread."
            )
    else:
        verdict = "NOISY"
        reasons.append("Delta fell inside noise band.")

    if target is not None:
        if target_met:
            reasons.append(f"Target met ({c_med} {unit} satisfies target {target} {unit}).")
        else:
            reasons.append(f"Target NOT met ({c_med} {unit} fails target {target} {unit}).")

    if hold:
        gate_passed = verdict in {"IMPROVED", "UNCHANGED"} and (target_met is not False)
    else:
        gate_passed = verdict == "IMPROVED" and (target_met is not False)

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "comparison",
        "verdict": verdict,
        "gate_passed": gate_passed,
        "hold_mode": hold,
        "workload": {
            "baseline_cmd": bw["cmd"],
            "candidate_cmd": cw["cmd"],
            "metric_name": bw.get("metric_name", "metric"),
            "unit": unit,
            "direction": direction,
        },
        "baseline": {
            "git_sha": (baseline.get("git") or {}).get("head_sha"),
            "stats": b_stats,
            "limiter": baseline.get("limiter"),
        },
        "candidate": {
            "git_sha": (candidate.get("git") or {}).get("head_sha"),
            "stats": c_stats,
            "limiter": candidate.get("limiter"),
        },
        "comparison": {
            "delta": round(delta, 6),
            "signed_gain": round(signed_gain, 6),
            "improvement_pct": round(improvement_pct, 2),
            "speedup_ratio": speedup_ratio,
            "iqr_overlaps": iqr_overlaps,
            "noise_floor": round(noise_floor, 6),
            "clears_noise_floor": clears_noise_floor,
            "clears_noise_band": clears_noise_band,
            "max_spread": max_spread,
            "side_spread_noisy": side_spread_noisy,
            "min_improvement_pct": min_improvement_pct,
            "min_improvement_met": min_improvement_met,
            "target": target,
            "target_met": target_met,
        },
        "reasons": reasons,
    }


def format_compare_text(result: dict[str, Any]) -> str:
    w = result["workload"]
    b = result["baseline"]["stats"]
    c = result["candidate"]["stats"]
    comp = result["comparison"]
    gate_label = "PASS" if result["gate_passed"] else "FAIL"
    lines = [
        f"# Hillclimb Benchmark Comparison: {result['verdict']} (gate: {gate_label})",
        f"- Metric: `{w['metric_name']}` ({w['unit']}, {w['direction']} is better)",
        (
            f"- Median: {b['median']} -> {c['median']} {w['unit']} "
            f"({comp['improvement_pct']:+.2f}% improvement)"
        ),
        (
            f"- Baseline ({b['count']} runs): median={b['median']}, "
            f"IQR=[{b['q1']}, {b['q3']}] (spread={b['relative_spread_pct']}%), "
            f"sha={result['baseline']['git_sha'] or 'none'}"
        ),
        (
            f"- Candidate ({c['count']} runs): median={c['median']}, "
            f"IQR=[{c['q1']}, {c['q3']}] (spread={c['relative_spread_pct']}%), "
            f"sha={result['candidate']['git_sha'] or 'none'}"
        ),
        (
            f"- Noise check: iqr_overlaps={comp['iqr_overlaps']}, "
            f"noise_floor={comp['noise_floor']}, side_spread_noisy={comp['side_spread_noisy']}"
        ),
    ]
    if comp["target"] is not None:
        lines.append(f"- Target: {comp['target']} {w['unit']} (met={comp['target_met']})")
    for reason in result["reasons"]:
        lines.append(f"- Note: {reason}")
    return "\n".join(lines)


def handle_measure(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd)
    try:
        validate_run_params(
            cmd=args.cmd,
            runs=args.runs,
            allow_low_n=args.allow_low_n,
            warmup=args.warmup,
            max_spread=args.max_spread,
            timeout=args.timeout,
            cwd=cwd,
        )
        metric_re = compile_regex(args.metric_regex, "--metric-regex")
        work_re = compile_regex(args.work_regex, "--work-regex")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    metric_name = args.metric_name or ("metric" if metric_re else "wall_time")
    unit = args.unit or ("unit" if metric_re else "ms")

    try:
        for _ in range(args.warmup):
            run_once(
                args.cmd,
                cwd=cwd,
                timeout=args.timeout,
                metric_re=metric_re,
                work_re=work_re,
            )

        samples: list[float] = []
        wall_ms_samples: list[float] = []
        work_counts: list[float] = []
        for _ in range(args.runs):
            val, wall_ms, work = run_once(
                args.cmd,
                cwd=cwd,
                timeout=args.timeout,
                metric_re=metric_re,
                work_re=work_re,
            )
            samples.append(val)
            wall_ms_samples.append(wall_ms)
            if work is not None:
                work_counts.append(work)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    report = build_measurement_report(
        cmd=args.cmd,
        cwd=cwd,
        metric_name=metric_name,
        metric_regex=args.metric_regex,
        work_regex=args.work_regex,
        unit=unit,
        direction=args.direction,
        warmup=args.warmup,
        runs=args.runs,
        max_spread=args.max_spread,
        measurement_mode="repeated",
        limiter=args.limiter,
        samples=samples,
        wall_ms_samples=wall_ms_samples,
        work_counts=work_counts,
        git_meta=collect_git_metadata(cwd),
        env_meta=collect_env_metadata(),
    )

    if args.out:
        try:
            write_json_atomic(Path(args.out), report)
        except OSError as exc:
            print(f"error: failed to write {args.out}: {exc}", file=sys.stderr)
            return 2

    if args.as_json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(format_measure_text(report))

    if report["exceeds_max_spread"]:
        if args.warn_only:
            print("warning: measurement variance exceeded --max-spread", file=sys.stderr)
            return 0
        return 1
    return 0


def handle_compare(args: argparse.Namespace) -> int:
    try:
        baseline_path = Path(args.baseline)
        candidate_path = Path(args.candidate)
        if not baseline_path.is_file():
            raise ValueError(f"baseline file not found: {baseline_path}")
        if not candidate_path.is_file():
            raise ValueError(f"candidate file not found: {candidate_path}")
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
        result = compare_reports(
            baseline,
            candidate,
            target=args.target,
            min_improvement_pct=args.min_improvement_pct,
            max_spread_override=args.max_spread,
            hold=args.hold,
            require_same_cmd=True,
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.out:
        try:
            write_json_atomic(Path(args.out), result)
        except OSError as exc:
            print(f"error: failed to write {args.out}: {exc}", file=sys.stderr)
            return 2

    if args.as_json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        print(format_compare_text(result))

    return 0 if result["gate_passed"] else 1


def handle_interleave(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd)
    try:
        validate_run_params(
            cmd=args.baseline_cmd,
            runs=args.runs,
            allow_low_n=args.allow_low_n,
            warmup=args.warmup,
            max_spread=args.max_spread,
            timeout=args.timeout,
            cwd=cwd,
        )
        validate_run_params(
            cmd=args.candidate_cmd,
            runs=args.runs,
            allow_low_n=args.allow_low_n,
            warmup=args.warmup,
            max_spread=args.max_spread,
            timeout=args.timeout,
            cwd=cwd,
        )
        metric_re = compile_regex(args.metric_regex, "--metric-regex")
        work_re = compile_regex(args.work_regex, "--work-regex")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    metric_name = args.metric_name or ("metric" if metric_re else "wall_time")
    unit = args.unit or ("unit" if metric_re else "ms")

    try:
        for _ in range(args.warmup):
            run_once(
                args.baseline_cmd,
                cwd=cwd,
                timeout=args.timeout,
                metric_re=metric_re,
                work_re=work_re,
            )
            run_once(
                args.candidate_cmd,
                cwd=cwd,
                timeout=args.timeout,
                metric_re=metric_re,
                work_re=work_re,
            )

        b_samples: list[float] = []
        b_walls: list[float] = []
        b_works: list[float] = []
        c_samples: list[float] = []
        c_walls: list[float] = []
        c_works: list[float] = []

        for idx in range(args.runs):
            # Alternate order across pairs (A-B, B-A, ...) to cancel drift.
            order = ("baseline", "candidate") if idx % 2 == 0 else ("candidate", "baseline")
            for side in order:
                cmd = args.baseline_cmd if side == "baseline" else args.candidate_cmd
                val, wall_ms, work = run_once(
                    cmd,
                    cwd=cwd,
                    timeout=args.timeout,
                    metric_re=metric_re,
                    work_re=work_re,
                )
                if side == "baseline":
                    b_samples.append(val)
                    b_walls.append(wall_ms)
                    if work is not None:
                        b_works.append(work)
                else:
                    c_samples.append(val)
                    c_walls.append(wall_ms)
                    if work is not None:
                        c_works.append(work)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    git_meta = collect_git_metadata(cwd)
    env_meta = collect_env_metadata()

    baseline_report = build_measurement_report(
        cmd=args.baseline_cmd,
        cwd=cwd,
        metric_name=metric_name,
        metric_regex=args.metric_regex,
        work_regex=args.work_regex,
        unit=unit,
        direction=args.direction,
        warmup=args.warmup,
        runs=args.runs,
        max_spread=args.max_spread,
        measurement_mode="interleaved",
        limiter=args.limiter,
        samples=b_samples,
        wall_ms_samples=b_walls,
        work_counts=b_works,
        git_meta=git_meta,
        env_meta=env_meta,
    )
    candidate_report = build_measurement_report(
        cmd=args.candidate_cmd,
        cwd=cwd,
        metric_name=metric_name,
        metric_regex=args.metric_regex,
        work_regex=args.work_regex,
        unit=unit,
        direction=args.direction,
        warmup=args.warmup,
        runs=args.runs,
        max_spread=args.max_spread,
        measurement_mode="interleaved",
        limiter=args.limiter,
        samples=c_samples,
        wall_ms_samples=c_walls,
        work_counts=c_works,
        git_meta=git_meta,
        env_meta=env_meta,
    )

    try:
        result = compare_reports(
            baseline_report,
            candidate_report,
            target=args.target,
            min_improvement_pct=args.min_improvement_pct,
            max_spread_override=args.max_spread,
            hold=args.hold,
            require_same_cmd=False,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.baseline_out:
            write_json_atomic(Path(args.baseline_out), baseline_report)
        if args.candidate_out:
            write_json_atomic(Path(args.candidate_out), candidate_report)
        if args.out:
            write_json_atomic(Path(args.out), result)
    except OSError as exc:
        print(f"error: failed to write output file: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        print(format_compare_text(result))

    return 0 if result["gate_passed"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hillclimb_bench.py",
        description="Benchmark-gated performance measurement and comparison for hillclimb loops.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_meas = sub.add_parser("measure", help="Measure a workload across warmup + N runs.")
    p_meas.add_argument("--cmd", required=True, help="Shell command to benchmark.")
    p_meas.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_RUNS,
        help=f"Number of measured runs (default: {DEFAULT_RUNS}; min {MIN_STRICT_RUNS} unless --allow-low-n).",
    )
    p_meas.add_argument(
        "--allow-low-n",
        action="store_true",
        help="Explicitly allow fewer than 3 measured runs (e.g., quick ballpark).",
    )
    p_meas.add_argument(
        "--warmup",
        type=int,
        default=DEFAULT_WARMUP,
        help=f"Number of discarded warmup runs before measuring (default: {DEFAULT_WARMUP}).",
    )
    p_meas.add_argument(
        "--metric-regex",
        default=None,
        help="Regex to extract a numeric metric from stdout (group 1 or full match). Defaults to wall-clock ms.",
    )
    p_meas.add_argument(
        "--work-regex",
        default=None,
        help="Optional regex to verify positive work count in stdout on every run.",
    )
    p_meas.add_argument("--metric-name", default=None, help="Metric name (default: wall_time or metric).")
    p_meas.add_argument("--unit", default=None, help="Metric unit (default: ms or unit).")
    p_meas.add_argument(
        "--direction",
        choices=("lower", "higher"),
        default="lower",
        help="Whether lower or higher values are better (default: lower).",
    )
    p_meas.add_argument(
        "--max-spread",
        type=float,
        default=DEFAULT_MAX_SPREAD,
        help=f"Maximum allowed relative spread (IQR / median) before flagging NOISY (default: {DEFAULT_MAX_SPREAD}).",
    )
    p_meas.add_argument(
        "--warn-only",
        action="store_true",
        help="Warn on stderr instead of exiting 1 when relative spread exceeds --max-spread.",
    )
    p_meas.add_argument("--limiter", default=None, help="Profiled bottleneck/limiter note to bind to the report.")
    p_meas.add_argument("--cwd", default=".", help="Working directory for the workload and git metadata.")
    p_meas.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SEC,
        help=f"Per-run timeout in seconds (default: {DEFAULT_TIMEOUT_SEC}).",
    )
    p_meas.add_argument("--out", default=None, help="Write JSON report atomically to this path.")
    p_meas.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON to stdout.")

    p_cmp = sub.add_parser("compare", help="Compare baseline.json and candidate.json reports.")
    p_cmp.add_argument("--baseline", required=True, help="Path to baseline measurement JSON.")
    p_cmp.add_argument("--candidate", required=True, help="Path to candidate measurement JSON.")
    p_cmp.add_argument("--target", type=float, default=None, help="Optional target threshold candidate median must meet.")
    p_cmp.add_argument(
        "--min-improvement-pct",
        type=float,
        default=0.0,
        help="Minimum percent improvement required for IMPROVED verdict (default: 0.0).",
    )
    p_cmp.add_argument(
        "--max-spread",
        type=float,
        default=None,
        help="Override max relative spread ceiling for both sides.",
    )
    p_cmp.add_argument(
        "--hold",
        action="store_true",
        help="Hold mode for subtraction/cleanup passes: exit 0 on IMPROVED or UNCHANGED if target holds.",
    )
    p_cmp.add_argument("--out", default=None, help="Write comparison JSON atomically to this path.")
    p_cmp.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON to stdout.")

    p_int = sub.add_parser(
        "interleave",
        help="Run baseline and candidate commands alternating (A-B, B-A, ...) and compare.",
    )
    p_int.add_argument("--baseline-cmd", required=True, help="Baseline workload command.")
    p_int.add_argument("--candidate-cmd", required=True, help="Candidate workload command.")
    p_int.add_argument("--runs", type=int, default=DEFAULT_RUNS, help=f"Measured runs per side (default: {DEFAULT_RUNS}).")
    p_int.add_argument("--allow-low-n", action="store_true", help="Allow fewer than 3 runs per side.")
    p_int.add_argument("--warmup", type=int, default=DEFAULT_WARMUP, help=f"Warmup pairs discarded (default: {DEFAULT_WARMUP}).")
    p_int.add_argument("--metric-regex", default=None, help="Regex to extract numeric metric from stdout.")
    p_int.add_argument("--work-regex", default=None, help="Optional regex verifying positive work count.")
    p_int.add_argument("--metric-name", default=None, help="Metric name.")
    p_int.add_argument("--unit", default=None, help="Metric unit.")
    p_int.add_argument("--direction", choices=("lower", "higher"), default="lower", help="Improvement direction.")
    p_int.add_argument("--max-spread", type=float, default=DEFAULT_MAX_SPREAD, help="Max relative spread (IQR / median).")
    p_int.add_argument("--target", type=float, default=None, help="Optional target threshold.")
    p_int.add_argument("--min-improvement-pct", type=float, default=0.0, help="Minimum percent improvement.")
    p_int.add_argument("--hold", action="store_true", help="Hold mode for subtraction passes.")
    p_int.add_argument("--limiter", default=None, help="Profiled limiter note.")
    p_int.add_argument("--cwd", default=".", help="Working directory.")
    p_int.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC, help="Per-run timeout in seconds.")
    p_int.add_argument("--baseline-out", default=None, help="Optional path to save baseline measurement JSON.")
    p_int.add_argument("--candidate-out", default=None, help="Optional path to save candidate measurement JSON.")
    p_int.add_argument("--out", default=None, help="Optional path to save comparison JSON.")
    p_int.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON to stdout.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.subcommand == "measure":
        return handle_measure(args)
    if args.subcommand == "compare":
        return handle_compare(args)
    if args.subcommand == "interleave":
        return handle_interleave(args)

    print(f"error: unknown subcommand: {args.subcommand}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
