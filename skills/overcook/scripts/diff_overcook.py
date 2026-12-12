#!/usr/bin/env python3
"""Analyze a git diff, branch, or unified diff file for engineering overcooking.

Detects scope explosion ("asked for 3, got 52"), pure-accretion add/delete ratios,
single-caller wrapper sprawl, quiet fallbacks / defensive slop, and multi-fix premise
loops, then emits a deletion-first cut list grounded in Lauren Tan's (@poteto) principles.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import subprocess
import sys

HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
JS_WRAPPER_RE = re.compile(
    r"^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)\s*\{\s*return\s+([A-Za-z0-9_.]+)\([^)]*\)\s*;?\s*\}$"
)
JS_ARROW_WRAPPER_RE = re.compile(
    r"^(?:export\s+)?const\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\([^)]*\)\s*=>\s*([A-Za-z0-9_.]+)\([^)]*\)\s*;?$"
)
JS_EMPTY_CATCH_RE = re.compile(
    r"catch\s*(?:\([^)]*\))?\s*\{\s*(?:return\s+(?:null|undefined|false|\[\]|\{\}|\"\"|'')\s*;?\s*)?\}"
)
SHIM_MARKER_RE = re.compile(
    r"\b(?:compat(?:ibility)?\s+shim|temporary\s+fallback|legacy\s+wrapper|@ts-ignore|@ts-expect-error)\b",
    re.IGNORECASE,
)
NARRATING_COMMENT_RE = re.compile(
    r"^\s*(?:#|//)\s*(?:import|define|create|return|increment|set|get|handle|helper\s+function|initialize)\s+(?:the|a|an)?\b",
    re.IGNORECASE,
)
FIX_COMMIT_RE = re.compile(
    r"^(?:fix|hotfix|patch|revert|workaround)\b|\b(?:fix(?:es|ed)?|workaround|retry|hack)\b",
    re.IGNORECASE,
)
PY_EXCEPT_RE = re.compile(r"^(\s*)except(?:\s+(?:Exception|BaseException)(?:\s+as\s+\w+)?)?\s*:\s*$")
PY_QUIET_BODY_RE = re.compile(
    r"^\s*(?:pass|continue|return(?:\s+(?:None|False|\"\"|''|\[\]|\{\}))?)\s*(?:#.*)?$"
)

SEVERITY_WEIGHT = {"low": 1, "medium": 2, "high": 3}


@dataclass
class FileDiff:
    path: str
    added_lines: list[tuple[int, str]]
    deleted_count: int


@dataclass
class Finding:
    kind: str
    severity: str
    file: str
    line: int
    message: str
    principle: str
    cut_action: str


def run_git(repo: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def parse_unified_diff(diff_text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    new_lineno = 0

    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            if target == "/dev/null":
                current = None
                continue
            if target.startswith("b/"):
                target = target[2:]
            current = FileDiff(path=target, added_lines=[], deleted_count=0)
            files.append(current)
            continue
        if raw.startswith("--- ") or raw.startswith("diff --git "):
            continue
        if current is None:
            continue
        hunk = HUNK_HEADER_RE.match(raw)
        if hunk:
            new_lineno = int(hunk.group(1))
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            current.added_lines.append((new_lineno, raw[1:]))
            new_lineno += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            current.deleted_count += 1
        elif not raw.startswith("\\"):
            new_lineno += 1
    return files


def is_passthrough_python_func(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1:
        return None
    stmt = body[0]
    call: ast.Call | None = None
    if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
        call = stmt.value
    elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        call = stmt.value
    if call is None:
        return None
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def detect_python_wrappers(
    file_diff: FileDiff,
    repo: Path | None,
    corpus_text: str,
) -> list[Finding]:
    findings: list[Finding] = []
    source: str | None = None
    added_line_numbers = {ln for ln, _ in file_diff.added_lines}

    if repo is not None:
        disk_path = repo / file_diff.path
        if disk_path.is_file():
            source = disk_path.read_text(encoding="utf-8", errors="replace")
    if source is None:
        source = "\n".join(text for _, text in file_diff.added_lines)

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return findings

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith("_") or node.name == "main":
            continue
        if repo is not None and node.lineno not in added_line_numbers:
            continue
        target = is_passthrough_python_func(node)
        if not target or target == node.name:
            continue
        call_matches = re.findall(rf"\b{re.escape(node.name)}\s*\(", corpus_text)
        # 1 match is the def itself; <= 2 means at most one caller across the diff/corpus.
        if len(call_matches) <= 2:
            findings.append(
                Finding(
                    kind="single_caller_wrapper",
                    severity="medium",
                    file=file_diff.path,
                    line=node.lineno,
                    message=(
                        f"Pass-through wrapper `{node.name}` only forwards to `{target}` "
                        "with <= 1 caller."
                    ),
                    principle="Minimize Reader Load / Laziness Protocol",
                    cut_action=f"Inline `{node.name}` at `{file_diff.path}:{node.lineno}` and call `{target}` directly.",
                )
            )
    return findings


def detect_js_wrappers(file_diff: FileDiff, corpus_text: str) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in file_diff.added_lines:
        stripped = line.strip()
        match = JS_WRAPPER_RE.match(stripped) or JS_ARROW_WRAPPER_RE.match(stripped)
        if not match:
            continue
        name, target = match.group(1), match.group(2)
        if name == target:
            continue
        call_matches = re.findall(rf"\b{re.escape(name)}\s*\(", corpus_text)
        if len(call_matches) <= 2:
            findings.append(
                Finding(
                    kind="single_caller_wrapper",
                    severity="medium",
                    file=file_diff.path,
                    line=lineno,
                    message=(
                        f"Pass-through wrapper `{name}` only forwards to `{target}` "
                        "with <= 1 caller."
                    ),
                    principle="Minimize Reader Load / Laziness Protocol",
                    cut_action=f"Delete wrapper `{name}` at `{file_diff.path}:{lineno}` and call `{target}` directly.",
                )
            )
    return findings


def detect_quiet_fallbacks_and_slop(file_diff: FileDiff) -> list[Finding]:
    findings: list[Finding] = []
    suffix = Path(file_diff.path).suffix.lower()
    added = file_diff.added_lines

    if suffix == ".py":
        for idx, (lineno, line) in enumerate(added):
            m = PY_EXCEPT_RE.match(line)
            if not m:
                continue
            indent = len(m.group(1))
            if idx + 1 < len(added):
                _, next_line = added[idx + 1]
                next_indent = len(next_line) - len(next_line.lstrip(" "))
                if next_indent > indent and PY_QUIET_BODY_RE.match(next_line):
                    findings.append(
                        Finding(
                            kind="quiet_fallback",
                            severity="high",
                            file=file_diff.path,
                            line=lineno,
                            message=(
                                "Broad `except` silently swallows failure with "
                                f"`{next_line.strip()}`."
                            ),
                            principle="Fix Root Causes / Boundary Discipline (No Quiet Fallbacks)",
                            cut_action=(
                                f"Remove silent fallback at `{file_diff.path}:{lineno}`; "
                                "catch a specific exception at the boundary or surface the error."
                            ),
                        )
                    )

    if suffix in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
        for lineno, line in added:
            if JS_EMPTY_CATCH_RE.search(line):
                findings.append(
                    Finding(
                        kind="quiet_fallback",
                        severity="high",
                        file=file_diff.path,
                        line=lineno,
                        message="Empty or quiet-return `catch` block swallows errors silently.",
                        principle="Fix Root Causes / Boundary Discipline (No Quiet Fallbacks)",
                        cut_action=(
                            f"Delete silent catch at `{file_diff.path}:{lineno}` and propagate "
                            "or surface an explicit failure."
                        ),
                    )
                )

    comment_lines = 0
    code_lines = 0
    narrating_hits: list[int] = []
    for lineno, line in added:
        stripped = line.strip()
        if not stripped:
            continue
        if SHIM_MARKER_RE.search(stripped):
            findings.append(
                Finding(
                    kind="compat_shim_or_suppression",
                    severity="medium",
                    file=file_diff.path,
                    line=lineno,
                    message=f"Added compatibility shim or type suppression: `{stripped[:80]}`.",
                    principle="Outcome-Oriented Execution / Subtract Before You Add",
                    cut_action=(
                        f"Remove shim/suppression at `{file_diff.path}:{lineno}`; "
                        "migrate callers or fix the root type."
                    ),
                )
            )
        if stripped.startswith(("#", "//")):
            comment_lines += 1
            if NARRATING_COMMENT_RE.match(stripped):
                narrating_hits.append(lineno)
        else:
            code_lines += 1

    if len(narrating_hits) >= 3 or (
        comment_lines >= 10 and code_lines > 0 and (comment_lines / (comment_lines + code_lines)) >= 0.35
    ):
        first_line = narrating_hits[0] if narrating_hits else added[0][0]
        findings.append(
            Finding(
                kind="comment_slop",
                severity="low",
                file=file_diff.path,
                line=first_line,
                message=(
                    f"High narrating comment density ({comment_lines} comments vs {code_lines} code lines; "
                    f"{len(narrating_hits)} narrating comments)."
                ),
                principle="Minimize Reader Load / Subtract Before You Add",
                cut_action=(
                    f"Delete comments in `{file_diff.path}` that merely restate what the code does; "
                    "keep only non-obvious intent or constraints."
                ),
            )
        )
    return findings


def detect_premise_loops(repo: Path, changed_paths: set[str], fix_window: int) -> list[Finding]:
    findings: list[Finding] = []
    try:
        raw = run_git(
            repo,
            ["log", f"-n{fix_window}", "--name-only", "--pretty=format:__COMMIT__%H\t%s"],
        )
    except RuntimeError:
        return findings

    fix_counts: dict[str, list[str]] = defaultdict(list)
    current_is_fix = False
    current_subject = ""

    for line in raw.splitlines():
        if line.startswith("__COMMIT__"):
            _, _, subject = line[len("__COMMIT__") :].partition("\t")
            current_subject = subject.strip()
            current_is_fix = bool(FIX_COMMIT_RE.search(current_subject))
            continue
        path = line.strip()
        if path and current_is_fix:
            fix_counts[path].append(current_subject)

    for path, subjects in sorted(fix_counts.items()):
        if len(subjects) < 3:
            continue
        if changed_paths and path not in changed_paths:
            continue
        findings.append(
            Finding(
                kind="premise_loop",
                severity="high",
                file=path,
                line=1,
                message=(
                    f"`{path}` was touched by {len(subjects)} recent fix/patch commits "
                    f"(last {fix_window} commits). Multiple fixes share an untested premise."
                ),
                principle="Attack the Premise / Redesign from First Principles",
                cut_action=(
                    f"STOP patching `{path}`. Write down the 1-sentence premise shared by those "
                    f"{len(subjects)} fixes and test it directly before writing another line."
                ),
            )
        )
    return findings


def analyze_diff(
    diff_text: str,
    *,
    repo: Path | None = None,
    expected_items: int | None = None,
    max_files: int = 12,
    max_added: int = 400,
    fix_window: int = 20,
) -> dict:
    file_diffs = parse_unified_diff(diff_text)
    total_added = sum(len(f.added_lines) for f in file_diffs)
    total_deleted = sum(f.deleted_count for f in file_diffs)
    files_changed = len(file_diffs)

    findings: list[Finding] = []

    if expected_items is not None:
        allowed = max(expected_items * 3, expected_items + 4)
        if files_changed > allowed:
            findings.append(
                Finding(
                    kind="scope_explosion",
                    severity="high",
                    file=file_diffs[0].path if file_diffs else ".",
                    line=1,
                    message=(
                        f"Asked for {expected_items}, touched {files_changed} files "
                        f"(limit: {allowed}). Classic 'asked for 3, got 52' overcook."
                    ),
                    principle="Laziness Protocol / Subtract Before You Add",
                    cut_action=(
                        f"Revert files outside the requested {expected_items} item(s) and split "
                        "unrelated work into separate verifiable units."
                    ),
                )
            )

    if files_changed > max_files or total_added > max_added:
        findings.append(
            Finding(
                kind="diff_bloat",
                severity="high" if total_added > max_added * 2 or files_changed > max_files * 2 else "medium",
                file=file_diffs[0].path if file_diffs else ".",
                line=1,
                message=(
                    f"Diff touches {files_changed} files (+{total_added}/-{total_deleted} lines; "
                    f"thresholds: {max_files} files, +{max_added} lines)."
                ),
                principle="Laziness Protocol / Sequence Work into Verifiable Units",
                cut_action=(
                    "Slice this diff into smaller verifiable units; land deletions first, "
                    "then the smallest change that meets the spec."
                ),
            )
        )

    if total_added >= 150 and (total_deleted == 0 or (total_added / max(total_deleted, 1)) >= 8.0):
        findings.append(
            Finding(
                kind="no_subtraction_ratio",
                severity="medium",
                file=file_diffs[0].path if file_diffs else ".",
                line=1,
                message=(
                    f"Pure accretion: +{total_added} added vs -{total_deleted} deleted "
                    f"(ratio {round(total_added / max(total_deleted, 1), 1)}:1). "
                    "No dead weight was removed."
                ),
                principle="Subtract Before You Add",
                cut_action=(
                    "Audit every new file and helper for dead weight, unused branches, "
                    "or legacy code that can be deleted before adding more."
                ),
            )
        )

    corpus_text = "\n".join(
        text for fd in file_diffs for _, text in fd.added_lines
    )

    for fd in file_diffs:
        suffix = Path(fd.path).suffix.lower()
        if suffix == ".py":
            findings.extend(detect_python_wrappers(fd, repo, corpus_text))
        elif suffix in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
            findings.extend(detect_js_wrappers(fd, corpus_text))
        findings.extend(detect_quiet_fallbacks_and_slop(fd))

    if repo is not None:
        changed_paths = {fd.path for fd in file_diffs}
        findings.extend(detect_premise_loops(repo, changed_paths, fix_window))

    score = sum(SEVERITY_WEIGHT[f.severity] for f in findings)
    if score <= 1:
        verdict = "AL_DENTE"
    elif score <= 4:
        verdict = "SIMMERING"
    elif score <= 8:
        verdict = "OVERCOOKED"
    else:
        verdict = "CHARRED"

    priority_order = {
        "premise_loop": 1,
        "quiet_fallback": 2,
        "scope_explosion": 3,
        "single_caller_wrapper": 4,
        "compat_shim_or_suppression": 5,
        "diff_bloat": 6,
        "no_subtraction_ratio": 7,
        "comment_slop": 8,
    }
    ordered = sorted(findings, key=lambda f: (priority_order.get(f.kind, 99), f.file, f.line))
    cut_list = [
        {
            "step": idx,
            "file": f.file,
            "line": f.line,
            "kind": f.kind,
            "principle": f.principle,
            "action": f.cut_action,
        }
        for idx, f in enumerate(ordered, start=1)
    ]

    return {
        "verdict": verdict,
        "score": score,
        "summary": {
            "files_changed": files_changed,
            "lines_added": total_added,
            "lines_deleted": total_deleted,
            "net_lines": total_added - total_deleted,
            "add_to_delete_ratio": round(total_added / max(total_deleted, 1), 2),
            "finding_count": len(findings),
        },
        "findings": [asdict(f) for f in ordered],
        "cut_list": cut_list,
    }


def format_text(report: dict) -> str:
    s = report["summary"]
    lines = [
        f"# Diff Overcook Report: {report['verdict']} (score: {report['score']})",
        "",
        "## Summary",
        f"- Files changed: {s['files_changed']}",
        f"- Diff size: +{s['lines_added']} / -{s['lines_deleted']} (net {s['net_lines']:+d}, add/delete ratio {s['add_to_delete_ratio']}:1)",
        f"- Findings: {s['finding_count']}",
    ]
    if report["findings"]:
        lines.append("")
        lines.append("## Findings")
        for f in report["findings"]:
            lines.append(
                f"- [{f['severity'].upper()}] `{f['file']}:{f['line']}` ({f['kind']}): "
                f"{f['message']} [{f['principle']}]"
            )
        lines.append("")
        lines.append("## Deletion-First Cut List")
        for item in report["cut_list"]:
            lines.append(
                f"{item['step']}. `{item['file']}:{item['line']}` ({item['principle']}): {item['action']}"
            )
    else:
        lines.append("")
        lines.append("Diff is clean and bounded. Keep cooking.")
    return "\n".join(lines)


def load_diff_from_git(repo: Path, base: str | None, head: str) -> str:
    run_git(repo, ["rev-parse", "--git-dir"])
    if base:
        return run_git(repo, ["diff", f"{base}...{head}"])
    working = run_git(repo, ["diff", head])
    if working.strip():
        return working
    try:
        return run_git(repo, ["diff", f"{head}~1", head])
    except RuntimeError:
        return run_git(repo, ["show", "--format=", head])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Analyze a git branch or unified diff file for overcooking."
    )
    parser.add_argument("--repo", default=".", help="Git repository path (ignored when --diff-file is set).")
    parser.add_argument("--base", default=None, help="Base git ref for `<base>...<head>` diff.")
    parser.add_argument("--head", default="HEAD", help="Head git ref (default: HEAD).")
    parser.add_argument("--diff-file", default=None, help="Analyze a unified diff file directly.")
    parser.add_argument("--expected-items", type=int, default=None, help="Requested item count to catch 'asked for 3, got 52'.")
    parser.add_argument("--max-files", type=int, default=12, help="Max files changed before flagging bloat (default: 12).")
    parser.add_argument("--max-added", type=int, default=400, help="Max lines added before flagging bloat (default: 400).")
    parser.add_argument("--fix-window", type=int, default=20, help="Recent commits to scan for multi-fix premise loops (default: 20).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    repo: Path | None = None
    if args.diff_file:
        diff_path = Path(args.diff_file)
        if not diff_path.is_file():
            print(f"error: diff file does not exist: {diff_path}", file=sys.stderr)
            return 2
        diff_text = diff_path.read_text(encoding="utf-8", errors="replace")
    else:
        repo = Path(args.repo)
        if not repo.is_dir():
            print(f"error: repository path does not exist: {repo}", file=sys.stderr)
            return 2
        try:
            diff_text = load_diff_from_git(repo, args.base, args.head)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    report = analyze_diff(
        diff_text,
        repo=repo,
        expected_items=args.expected_items,
        max_files=args.max_files,
        max_added=args.max_added,
        fix_window=args.fix_window,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text(report))
    return 0 if report["verdict"] == "AL_DENTE" else 1


if __name__ == "__main__":
    sys.exit(main())
