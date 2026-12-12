#!/usr/bin/env python3
"""Manifest planner and structural guardrail validator for megaswarm runs.

Mechanically enforces:
- Separate Before Serializing Shared State (disjoint write_scope and output_file per wave)
- Bounded concurrency & gradual wave ramp (the 53-agent PC crash lesson: max 4 local / 16 cloud by default)
- Pre-declared selection rules for megacook bakeoffs
- Distinct seeds/personas for gauntlet adversarial waves
- Idempotent manifest & isolated worker directory creation
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    from ._common import (
        HEX_SHA_RE,
        atomic_write_json,
        is_noop_command,
        normalize_scope,
        read_json_file,
        scopes_overlap,
        stable_short_hash,
    )
except ImportError:
    from _common import (
        HEX_SHA_RE,
        atomic_write_json,
        is_noop_command,
        normalize_scope,
        read_json_file,
        scopes_overlap,
        stable_short_hash,
    )

VALID_MODES = frozenset({"coverage", "megacook", "gauntlet"})
VALID_ENVIRONMENTS = frozenset({"local", "cloud"})
VALID_SELECTION_RULES = frozenset({"first_pass", "rank_all", "best_of", "synthesize_best"})
VALID_ROLES = frozenset({"slice", "builder", "breaker", "judge", "verifier", "benchmark"})

DEFAULT_MAX_CONCURRENT = {"local": 4, "cloud": 8}
SAFE_CONCURRENCY_CAP = {"local": 4, "cloud": 16}
DEFAULT_STUCK_AFTER_SEC = 900


def _compute_ramp_batches(worker_ids: list[str], max_concurrent: int, ramp_start: int) -> list[list[str]]:
    """Split a wave's workers into gradual launch batches (canary first, then up to max_concurrent)."""
    batches: list[list[str]] = []
    idx = 0
    batch_size = min(ramp_start, max_concurrent)
    while idx < len(worker_ids):
        batches.append(worker_ids[idx : idx + batch_size])
        idx += batch_size
        batch_size = min(max_concurrent, max(batch_size * 2, 1))
    return batches


def plan_megaswarm(
    spec: dict[str, Any],
    *,
    state_root: Path = Path(".megaswarm"),
    unhinged: bool = False,
    dry_run: bool = False,
) -> tuple[bool, dict[str, Any], list[str]]:
    """Validate a megaswarm spec and materialize its manifest and isolated worker dirs."""
    errors: list[str] = []

    if not isinstance(spec, dict):
        return False, {}, ["spec root must be a JSON object"]

    mode = spec.get("mode")
    if mode not in VALID_MODES:
        errors.append(f"mode must be one of {sorted(VALID_MODES)}, got {mode!r}")

    environment = spec.get("environment", "cloud")
    if environment not in VALID_ENVIRONMENTS:
        errors.append(f"environment must be one of {sorted(VALID_ENVIRONMENTS)}, got {environment!r}")

    base_sha = str(spec.get("base_sha", "")).strip()
    if not HEX_SHA_RE.match(base_sha):
        errors.append(f"base_sha must be a 7-40 char hex commit SHA, got {base_sha!r}")

    done_cmd = str(spec.get("done_cmd", "")).strip()
    if is_noop_command(done_cmd):
        errors.append("done_cmd must be a non-empty falsifiable command, not empty or a no-op")

    selection_rule = spec.get("selection_rule")
    if mode == "megacook":
        if selection_rule not in VALID_SELECTION_RULES:
            errors.append(
                f"megacook requires pre-declared selection_rule in {sorted(VALID_SELECTION_RULES)}, got {selection_rule!r}"
            )
    elif selection_rule is not None and selection_rule not in VALID_SELECTION_RULES:
        errors.append(f"invalid selection_rule {selection_rule!r}; expected one of {sorted(VALID_SELECTION_RULES)}")

    env_key = environment if environment in VALID_ENVIRONMENTS else "cloud"
    max_concurrent = spec.get("max_concurrent", DEFAULT_MAX_CONCURRENT[env_key])
    if not isinstance(max_concurrent, int) or isinstance(max_concurrent, bool) or max_concurrent < 1:
        errors.append(f"max_concurrent must be a positive integer, got {max_concurrent!r}")
        max_concurrent_int = DEFAULT_MAX_CONCURRENT[env_key]
    else:
        max_concurrent_int = max_concurrent
        safe_cap = SAFE_CONCURRENCY_CAP[env_key]
        if max_concurrent_int > safe_cap and not unhinged:
            errors.append(
                f"max_concurrent={max_concurrent_int} exceeds safe {env_key} cap of {safe_cap} "
                f"(xQc 53-agent PC-crash guardrail); lower max_concurrent or pass --unhinged explicitly"
            )

    default_ramp = min(2, max_concurrent_int)
    ramp_start = spec.get("ramp_start", default_ramp)
    if not isinstance(ramp_start, int) or isinstance(ramp_start, bool) or ramp_start < 1 or ramp_start > max_concurrent_int:
        errors.append(
            f"ramp_start must be an integer between 1 and max_concurrent ({max_concurrent_int}), got {ramp_start!r}"
        )
        ramp_start_int = default_ramp
    else:
        ramp_start_int = ramp_start

    stuck_after_sec = spec.get("stuck_after_sec", DEFAULT_STUCK_AFTER_SEC)
    if not isinstance(stuck_after_sec, int) or isinstance(stuck_after_sec, bool) or stuck_after_sec < 1:
        errors.append(f"stuck_after_sec must be a positive integer, got {stuck_after_sec!r}")

    raw_workers = spec.get("workers")
    if not isinstance(raw_workers, list) or len(raw_workers) == 0:
        errors.append("workers must be a non-empty list")
        raw_workers = []

    run_id = str(spec.get("run_id") or "").strip()
    if not run_id:
        digest = stable_short_hash({"mode": mode, "base_sha": base_sha, "done_cmd": done_cmd, "workers": raw_workers})
        run_id = f"{mode or 'swarm'}-{base_sha[:8] or 'nosha'}-{digest}"

    run_dir = state_root / run_id
    seen_ids: set[str] = set()
    seen_outputs: dict[str, str] = {}
    seen_slices: dict[str, str] = {}
    seen_seeds: dict[tuple[int, str], str] = {}
    normalized_workers: list[dict[str, Any]] = []

    for idx, item in enumerate(raw_workers):
        if not isinstance(item, dict):
            errors.append(f"workers[{idx}] must be an object")
            continue

        wid = str(item.get("id", "")).strip()
        if not wid or "/" in wid or "\\" in wid or ".." in wid:
            errors.append(f"workers[{idx}].id must be a safe non-empty identifier without path separators, got {wid!r}")
            continue
        if wid in seen_ids:
            errors.append(f"duplicate worker id: {wid!r}")
            continue
        seen_ids.add(wid)

        role = str(item.get("role", "slice" if mode == "coverage" else "builder" if mode == "megacook" else "breaker"))
        if role not in VALID_ROLES:
            errors.append(f"worker {wid!r} has invalid role {role!r}; expected one of {sorted(VALID_ROLES)}")

        wave = item.get("wave", 1)
        if not isinstance(wave, int) or isinstance(wave, bool) or wave < 1:
            errors.append(f"worker {wid!r} wave must be a positive integer, got {wave!r}")
            wave = 1

        read_only = bool(item.get("read_only", False))
        raw_scopes = item.get("write_scope", [])
        if isinstance(raw_scopes, str):
            raw_scopes = [raw_scopes]
        if not isinstance(raw_scopes, list):
            errors.append(f"worker {wid!r} write_scope must be a list of paths/globs")
            raw_scopes = []

        norm_scopes: list[str] = []
        for s in raw_scopes:
            try:
                norm_scopes.append(normalize_scope(str(s)))
            except ValueError as exc:
                errors.append(f"worker {wid!r}: {exc}")

        if read_only and norm_scopes:
            errors.append(f"worker {wid!r} is marked read_only=true but declares non-empty write_scope {norm_scopes}")

        worktree = str(item.get("worktree", "")).strip() or None
        raw_output = item.get("output_file")
        output_file = str(raw_output).strip() if raw_output else str(run_dir / "workers" / wid / "result.json")
        output_key = str(Path(output_file))
        if output_key in seen_outputs:
            errors.append(
                f"overlapping output_file {output_file!r} between workers {seen_outputs[output_key]!r} and {wid!r}"
            )
        else:
            seen_outputs[output_key] = wid

        slice_name = str(item.get("slice", "")).strip() or None
        if mode == "coverage":
            if not slice_name and not norm_scopes:
                errors.append(f"coverage worker {wid!r} must declare 'slice' or 'write_scope'")
            slice_key = slice_name or ",".join(sorted(norm_scopes))
            if slice_key in seen_slices:
                errors.append(
                    f"duplicate coverage slice {slice_key!r} between workers {seen_slices[slice_key]!r} and {wid!r}"
                )
            elif slice_key:
                seen_slices[slice_key] = wid

        seed = item.get("seed")
        persona = item.get("persona")
        if mode == "gauntlet":
            gauntlet_key = str(seed if seed is not None else (persona or "")).strip()
            if not gauntlet_key:
                errors.append(f"gauntlet worker {wid!r} must declare a non-empty 'seed' or 'persona'")
            elif (wave, gauntlet_key) in seen_seeds:
                errors.append(
                    f"duplicate gauntlet seed/persona {gauntlet_key!r} in wave {wave} between "
                    f"{seen_seeds[(wave, gauntlet_key)]!r} and {wid!r}"
                )
            else:
                seen_seeds[(wave, gauntlet_key)] = wid

        normalized_workers.append(
            {
                "id": wid,
                "role": role,
                "wave": wave,
                "read_only": read_only,
                "write_scope": norm_scopes,
                "worktree": worktree,
                "slice": slice_name,
                "seed": str(seed) if seed is not None else None,
                "persona": str(persona) if persona is not None else None,
                "model": item.get("model"),
                "required": bool(item.get("required", True)),
                "output_file": output_file,
            }
        )

    by_wave: dict[int, list[dict[str, Any]]] = {}
    for w in normalized_workers:
        by_wave.setdefault(w["wave"], []).append(w)

    for wave_num, wave_workers in sorted(by_wave.items()):
        for i in range(len(wave_workers)):
            wa = wave_workers[i]
            if wa["read_only"] or not wa["write_scope"]:
                continue
            for j in range(i + 1, len(wave_workers)):
                wb = wave_workers[j]
                if wb["read_only"] or not wb["write_scope"]:
                    continue
                if wa["worktree"] and wb["worktree"] and wa["worktree"] != wb["worktree"]:
                    continue
                for sa in wa["write_scope"]:
                    for sb in wb["write_scope"]:
                        if scopes_overlap(sa, sb):
                            errors.append(
                                f"overlapping write_scope in wave {wave_num}: "
                                f"{wa['id']!r} ({sa!r}) overlaps {wb['id']!r} ({sb!r}); "
                                f"isolate scopes or assign distinct worktrees"
                            )

    if mode == "megacook":
        builders = [w for w in normalized_workers if w["role"] == "builder"]
        if len(builders) < 2:
            errors.append(f"megacook requires at least 2 builder candidates to exhaust the design space, got {len(builders)}")

    wave_schedule: list[dict[str, Any]] = []
    batch_lookup: dict[str, int] = {}
    for wave_num, wave_workers in sorted(by_wave.items()):
        batches = _compute_ramp_batches([w["id"] for w in wave_workers], max_concurrent_int, ramp_start_int)
        for b_idx, batch in enumerate(batches, start=1):
            for wid in batch:
                batch_lookup[wid] = b_idx
        wave_schedule.append(
            {
                "wave": wave_num,
                "worker_count": len(wave_workers),
                "batches": batches,
            }
        )

    for w in normalized_workers:
        w["launch_batch"] = batch_lookup.get(w["id"], 1)

    require_method = bool(spec.get("require_method", False)) or bool(spec.get("method")) or any(
        w["role"] == "benchmark" for w in normalized_workers
    )

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "mode": mode,
        "environment": environment,
        "base_sha": base_sha,
        "done_cmd": done_cmd,
        "selection_rule": selection_rule,
        "method": spec.get("method"),
        "require_method": require_method,
        "max_concurrent": max_concurrent_int,
        "ramp_start": ramp_start_int,
        "unhinged": unhinged,
        "stuck_after_sec": stuck_after_sec,
        "manifest_path": str(run_dir / "manifest.json"),
        "waves": wave_schedule,
        "workers": normalized_workers,
    }

    if errors:
        return False, manifest, errors

    if not dry_run:
        for w in normalized_workers:
            Path(w["output_file"]).parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(run_dir / "manifest.json", manifest)

    return True, manifest, []


def render_markdown(manifest: dict[str, Any]) -> str:
    lines = [
        f"# Megaswarm Plan: `{manifest['run_id']}`",
        "",
        f"- Mode: `{manifest['mode']}` | Env: `{manifest['environment']}` | Base SHA: `{manifest['base_sha'][:12]}`",
        f"- Concurrency cap: `{manifest['max_concurrent']}` (canary ramp start: `{manifest['ramp_start']}`)",
        f"- Done predicate: `{manifest['done_cmd']}`",
    ]
    if manifest.get("selection_rule"):
        lines.append(f"- Selection rule: `{manifest['selection_rule']}`")
    lines.extend(["", "| Wave | Batch | Worker | Role | Write Scope | Output |", "|---|---|---|---|---|---|"])
    for w in manifest["workers"]:
        scope_str = "read-only" if w["read_only"] else (", ".join(w["write_scope"]) or (w["worktree"] or "-"))
        lines.append(
            f"| {w['wave']} | {w['launch_batch']} | `{w['id']}` | `{w['role']}` | `{scope_str}` | `{w['output_file']}` |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a megaswarm spec and generate an isolated manifest with gradual wave ramp."
    )
    parser.add_argument("--spec", required=True, help="Path to JSON spec file (or '-' for stdin)")
    parser.add_argument("--state-root", default=".megaswarm", help="Root directory for run state (default: .megaswarm)")
    parser.add_argument(
        "--unhinged",
        action="store_true",
        help="Explicitly override the safe concurrency cap (4 local / 16 cloud)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate without creating directories or manifest.json")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="Output format")
    args = parser.parse_args(argv)

    try:
        spec = json.load(sys.stdin) if args.spec == "-" else read_json_file(Path(args.spec))
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [f"failed to read spec: {exc}"]}, indent=2))
        return 2

    ok, manifest, errors = plan_megaswarm(
        spec,
        state_root=Path(args.state_root),
        unhinged=args.unhinged,
        dry_run=args.dry_run,
    )
    if not ok:
        print(json.dumps({"ok": False, "errors": errors}, indent=2))
        return 1

    if args.format == "markdown":
        print(render_markdown(manifest))
    else:
        print(json.dumps({"ok": True, "manifest": manifest}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
