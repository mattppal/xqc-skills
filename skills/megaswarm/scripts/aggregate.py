#!/usr/bin/env python3
"""Deterministic megaswarm aggregator: enforces SHA/method/evidence compliance and builds one compact scorecard.

Replaces prose compliance rules with code:
- Mechanically drops results missing pinned SHA, required measurement method, or command evidence
- Classifies dropouts and second-miss drops as GAP (gaps never count as passes)
- Applies pre-declared selection rules for megacook bakeoffs
- Writes compact Markdown scorecard and idempotent TSV audit trail (Guard the Context Window)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    from ._common import atomic_write_json, atomic_write_text, read_json_file, sha_matches
except ImportError:
    from _common import atomic_write_json, atomic_write_text, read_json_file, sha_matches

VALID_STATUSES = frozenset({"PASS", "ISSUES", "BLOCKED"})
TSV_HEADER = "run_id\twave\tmode\tverdict\tpassed\tissues\tblocked\tdropouts\tdropped_noncompliant\tgaps\twinner\n"


def _commands_valid(commands_run: Any, status: str) -> tuple[bool, str]:
    if not isinstance(commands_run, list) or len(commands_run) == 0:
        return False, "missing commands_run evidence"
    for idx, entry in enumerate(commands_run):
        if not isinstance(entry, dict):
            return False, f"commands_run[{idx}] is not an object"
        cmd = str(entry.get("cmd", "")).strip()
        exit_code = entry.get("exit_code")
        if not cmd:
            return False, f"commands_run[{idx}] missing cmd"
        if not isinstance(exit_code, int) or isinstance(exit_code, bool):
            return False, f"commands_run[{idx}] missing integer exit_code"
        expected_exit = entry.get("expected_exit", 0)
        if status == "PASS" and exit_code != expected_exit:
            return False, f"PASS claimed despite commands_run[{idx}] exit_code={exit_code} != {expected_exit}"
    return True, "ok"


def _select_megacook_winner(
    selection_rule: str,
    compliant_rows: list[dict[str, Any]],
) -> tuple[str | None, list[dict[str, Any]]]:
    candidates = [r for r in compliant_rows if r["role"] == "builder" and r["status"] == "PASS"]
    if not candidates:
        return None, []
    if selection_rule == "first_pass":
        ordered = sorted(
            candidates,
            key=lambda r: (
                r["duration_sec"] if isinstance(r.get("duration_sec"), (int, float)) else float("inf"),
                r["worker_id"],
            ),
        )
        return ordered[0]["worker_id"], ordered
    ordered = sorted(
        candidates,
        key=lambda r: (
            -(r["score"] if isinstance(r.get("score"), (int, float)) else 0.0),
            len(r.get("findings", [])),
            r["duration_sec"] if isinstance(r.get("duration_sec"), (int, float)) else float("inf"),
            r["worker_id"],
        ),
    )
    return ordered[0]["worker_id"], ordered


def aggregate_run(manifest: dict[str, Any], *, wave: int | None = None) -> dict[str, Any]:
    """Evaluate every worker result file against the manifest contract."""
    expected_sha = str(manifest.get("base_sha", ""))
    require_method = bool(manifest.get("require_method", False))
    expected_method = manifest.get("method")
    mode = str(manifest.get("mode", "coverage"))
    selection_rule = manifest.get("selection_rule")

    workers = [w for w in manifest.get("workers", []) if wave is None or w.get("wave") == wave]
    rows: list[dict[str, Any]] = []
    collected_findings: list[dict[str, Any]] = []
    seen_finding_keys: set[tuple[str, str, str]] = set()

    for w in workers:
        wid = w["id"]
        out_path = Path(w["output_file"])
        base_row: dict[str, Any] = {
            "worker_id": wid,
            "wave": w.get("wave", 1),
            "role": w.get("role", "slice"),
            "required": bool(w.get("required", True)),
            "status": "DROPOUT",
            "compliance": "MISSING",
            "reason": "result file missing",
            "verified_sha": None,
            "method": None,
            "attempt": 1,
            "action": "RESPAWN_ONCE",
            "score": None,
            "duration_sec": None,
            "findings": [],
            "artifacts": [],
        }
        if not out_path.is_file():
            if base_row["required"]:
                base_row["gap"] = True
            else:
                base_row["gap"] = False
            rows.append(base_row)
            continue

        try:
            payload = read_json_file(out_path)
            if not isinstance(payload, dict):
                raise ValueError("result root is not a JSON object")
        except Exception as exc:
            base_row["compliance"] = "CORRUPT_JSON"
            base_row["reason"] = f"invalid JSON: {exc}"
            base_row["gap"] = base_row["required"]
            rows.append(base_row)
            continue

        attempt = payload.get("attempt", 1)
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
            attempt = 1
        base_row["attempt"] = attempt

        raw_status = str(payload.get("status", "")).upper()
        verified_sha = payload.get("verified_sha")
        method = payload.get("method")
        base_row["verified_sha"] = verified_sha
        base_row["method"] = method
        base_row["score"] = payload.get("score")
        base_row["duration_sec"] = payload.get("duration_sec")
        base_row["artifacts"] = payload.get("artifacts", []) if isinstance(payload.get("artifacts"), list) else []

        drop_code: str | None = None
        drop_reason: str | None = None

        if raw_status not in VALID_STATUSES:
            drop_code = "DROPPED_INVALID_STATUS"
            drop_reason = f"status must be one of {sorted(VALID_STATUSES)}, got {payload.get('status')!r}"
        elif not verified_sha:
            drop_code = "DROPPED_MISSING_SHA"
            drop_reason = "missing verified_sha"
        elif not sha_matches(expected_sha, str(verified_sha)):
            drop_code = "DROPPED_SHA_MISMATCH"
            drop_reason = f"verified_sha {verified_sha!r} != manifest base_sha {expected_sha!r}"
        elif require_method and not str(method or "").strip():
            drop_code = "DROPPED_MISSING_METHOD"
            drop_reason = "missing required measurement method"
        elif expected_method and str(method or "").strip() != str(expected_method).strip():
            drop_code = "DROPPED_METHOD_MISMATCH"
            drop_reason = f"method {method!r} != expected {expected_method!r}"
        elif raw_status in ("PASS", "ISSUES"):
            ok_cmd, cmd_reason = _commands_valid(payload.get("commands_run"), raw_status)
            if not ok_cmd:
                drop_code = "DROPPED_NO_EVIDENCE"
                drop_reason = cmd_reason

        if drop_code is not None:
            base_row["status"] = "DROPPED"
            base_row["compliance"] = drop_code
            base_row["reason"] = drop_reason
            base_row["action"] = "RECORD_GAP" if attempt >= 2 else "RESPAWN_ONCE"
            base_row["gap"] = base_row["required"]
            rows.append(base_row)
            continue

        base_row["status"] = raw_status
        base_row["compliance"] = "OK"
        base_row["reason"] = "verified"
        base_row["action"] = "NONE" if raw_status == "PASS" else "FIX_OR_REPLAY"
        base_row["gap"] = False

        raw_findings = payload.get("findings", [])
        if isinstance(raw_findings, list):
            for f_idx, finding in enumerate(raw_findings):
                if not isinstance(finding, dict):
                    continue
                enriched = {
                    "id": str(finding.get("id") or f"{wid}-F{f_idx + 1}"),
                    "worker_id": wid,
                    "severity": str(finding.get("severity", "medium")),
                    "summary": str(finding.get("summary", "")).strip(),
                    "repro_cmd": str(finding.get("repro_cmd", "")).strip(),
                    "seed": str(finding["seed"]) if finding.get("seed") is not None else None,
                    "expected_fail_exit": finding.get("expected_fail_exit"),
                }
                base_row["findings"].append(enriched)
                dedupe_key = (enriched["repro_cmd"], enriched["seed"] or "", enriched["summary"])
                if dedupe_key not in seen_finding_keys:
                    seen_finding_keys.add(dedupe_key)
                    collected_findings.append(enriched)
        rows.append(base_row)

    counts = {
        "total": len(rows),
        "passed": sum(1 for r in rows if r["status"] == "PASS"),
        "issues": sum(1 for r in rows if r["status"] == "ISSUES"),
        "blocked": sum(1 for r in rows if r["status"] == "BLOCKED"),
        "dropouts": sum(1 for r in rows if r["status"] == "DROPOUT"),
        "dropped_noncompliant": sum(1 for r in rows if r["status"] == "DROPPED"),
        "gaps": sum(1 for r in rows if r["gap"]),
    }

    winner: str | None = None
    ranked_candidates: list[str] = []
    if mode == "megacook" and selection_rule:
        winner, ordered = _select_megacook_winner(selection_rule, [r for r in rows if r["compliance"] == "OK"])
        ranked_candidates = [r["worker_id"] for r in ordered]

    if mode == "megacook":
        if selection_rule == "first_pass":
            verdict = "PASS" if winner is not None and counts["dropped_noncompliant"] == 0 else "FAIL"
        else:
            verdict = (
                "PASS"
                if winner is not None
                and counts["gaps"] == 0
                and counts["dropped_noncompliant"] == 0
                and counts["blocked"] == 0
                and counts["issues"] == 0
                else "FAIL"
            )
    else:
        verdict = (
            "PASS"
            if counts["total"] > 0
            and counts["gaps"] == 0
            and counts["dropped_noncompliant"] == 0
            and counts["blocked"] == 0
            and counts["issues"] == 0
            else "FAIL"
        )

    return {
        "ok": verdict == "PASS",
        "verdict": verdict,
        "run_id": manifest.get("run_id"),
        "wave": wave if wave is not None else "all",
        "mode": mode,
        "base_sha": expected_sha,
        "selection_rule": selection_rule,
        "winner": winner,
        "ranked_candidates": ranked_candidates,
        "counts": counts,
        "workers": rows,
        "findings": collected_findings,
    }


def upsert_audit_tsv(tsv_path: Path, scorecard: dict[str, Any]) -> None:
    """Idempotently upsert one summary row keyed by (run_id, wave)."""
    run_id = str(scorecard.get("run_id") or "")
    wave = str(scorecard.get("wave") or "all")
    c = scorecard["counts"]
    new_row = "\t".join(
        [
            run_id,
            wave,
            str(scorecard.get("mode") or ""),
            str(scorecard.get("verdict") or ""),
            str(c["passed"]),
            str(c["issues"]),
            str(c["blocked"]),
            str(c["dropouts"]),
            str(c["dropped_noncompliant"]),
            str(c["gaps"]),
            str(scorecard.get("winner") or "-"),
        ]
    )

    existing_rows: list[str] = []
    if tsv_path.is_file():
        lines = tsv_path.read_text(encoding="utf-8").splitlines()
        for line in lines[1:] if lines and lines[0].startswith("run_id\t") else lines:
            if not line.strip():
                continue
            cols = line.split("\t")
            if len(cols) >= 2 and cols[0] == run_id and cols[1] == wave:
                continue
            existing_rows.append(line)

    existing_rows.append(new_row)
    atomic_write_text(tsv_path, TSV_HEADER + "\n".join(existing_rows) + "\n")


def render_markdown(scorecard: dict[str, Any]) -> str:
    c = scorecard["counts"]
    lines = [
        f"# Megaswarm Scorecard: `{scorecard['run_id']}` (wave `{scorecard['wave']}`)",
        "",
        f"- Verdict: **{scorecard['verdict']}** | Mode: `{scorecard['mode']}` | Base SHA: `{scorecard['base_sha'][:12]}`",
        f"- Totals: `{c['passed']}` pass, `{c['issues']}` issues, `{c['blocked']}` blocked, "
        f"`{c['dropouts']}` dropouts, `{c['dropped_noncompliant']}` dropped, `{c['gaps']}` gaps",
    ]
    if scorecard.get("selection_rule"):
        lines.append(
            f"- Selection rule: `{scorecard['selection_rule']}` | Winner: `{scorecard.get('winner') or 'none'}`"
        )
    lines.extend(["", "| Worker | Wave | Status | Compliance | SHA | Findings | Action |", "|---|---|---|---|---|---|---|"])
    for r in scorecard["workers"]:
        sha_short = str(r["verified_sha"])[:10] if r["verified_sha"] else "-"
        lines.append(
            f"| `{r['worker_id']}` | {r['wave']} | `{r['status']}` | `{r['compliance']}` | "
            f"`{sha_short}` | {len(r['findings'])} | `{r['action']}` |"
        )
    if scorecard["findings"]:
        lines.extend(["", "## Findings"])
        for f in scorecard["findings"]:
            seed_part = f" (seed `{f['seed']}`)" if f.get("seed") else ""
            lines.append(f"- `{f['id']}` [{f['severity']}] {f['summary']}{seed_part} -> `{f['repro_cmd'] or 'NO_REPRO'}`")
    gaps = [r for r in scorecard["workers"] if r["gap"]]
    if gaps:
        lines.extend(["", "## Gaps & Compliance Drops"])
        for g in gaps:
            lines.append(f"- `{g['worker_id']}`: `{g['compliance']}` ({g['reason']}) -> `{g['action']}`")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify megaswarm worker results against manifest SHA/method/evidence rules."
    )
    parser.add_argument("--manifest", required=True, help="Path to manifest.json")
    parser.add_argument("--wave", type=int, default=None, help="Optional wave number filter")
    parser.add_argument("--audit-tsv", default=None, help="Optional path to idempotently upsert a TSV summary row")
    parser.add_argument("--out-json", default=None, help="Optional path to write full JSON scorecard")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="Stdout format")
    args = parser.parse_args(argv)

    try:
        manifest = read_json_file(Path(args.manifest))
        if not isinstance(manifest, dict) or "workers" not in manifest:
            raise ValueError("manifest must be a JSON object with a 'workers' list")
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"failed to load manifest: {exc}"}, indent=2))
        return 2

    scorecard = aggregate_run(manifest, wave=args.wave)
    if args.out_json:
        atomic_write_json(Path(args.out_json), scorecard)
    if args.audit_tsv:
        upsert_audit_tsv(Path(args.audit_tsv), scorecard)

    if args.format == "json":
        print(json.dumps(scorecard, indent=2))
    else:
        print(render_markdown(scorecard))
    return 0 if scorecard["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
