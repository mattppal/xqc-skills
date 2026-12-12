#!/usr/bin/env python3
"""Audit whether a repo's Layers 1-3 inner loop verifies its own output before automating.

Catches Lauren Tan's (@poteto) 'buy-hard' premature software-factory trap:
building webhooks, cron automations, or multi-agent swarms on top of an unverified
inner loop only multiplies slop faster.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    "target",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".agents",
}

STATIC_CONFIG_FILES = {
    "tsconfig.json",
    "biome.json",
    "ruff.toml",
    ".ruff.toml",
    "mypy.ini",
    "pyrightconfig.json",
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.json",
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.ts",
    ".golangci.yml",
    ".golangci.yaml",
}
PYPROJECT_LINT_RE = re.compile(r"^\s*\[tool\.(?:ruff|mypy|pyright|flake8|pylint)\b", re.MULTILINE)
PYPROJECT_TEST_RE = re.compile(r"^\s*\[tool\.pytest\b", re.MULTILINE)
CI_CHECK_STEP_RE = re.compile(
    r"\b(?:pytest|unittest|npm\s+(?:run\s+)?test|pnpm\s+test|bun\s+test|yarn\s+test|"
    r"node\s+--test|cargo\s+test|go\s+test|ruff|mypy|eslint|tsc|run-skill-tests|quick_validate)\b",
    re.IGNORECASE,
)
CI_AUTOMATION_RE = re.compile(
    r"(?:^\s*schedule\s*:|\b(?:auto-merge|automerge|claude-code-action|codex-action|cursor-agent|bot-loop)\b)",
    re.IGNORECASE | re.MULTILINE,
)
CI_AUTOMATION_NAME_RE = re.compile(
    r"(?:agent|swarm|factory|automerge|auto[-_]pr|bot)",
    re.IGNORECASE,
)
FACTORY_PATH_RE = re.compile(
    r"(?:^|/)(?:factory|swarm|megaswarm|orchestrator|agent[-_]router|auto[-_]pr|software[-_]factory)(?:/|\.|_|-|$)",
    re.IGNORECASE,
)
AUDIT_EXCLUDE_RE = re.compile(r"(?:readiness|audit|test_)", re.IGNORECASE)
VERIFY_HARNESS_RE = re.compile(
    r"(?:verify|smoke|e2e|playwright|cypress|fuzz|eval|benchmark|check[-_]|validate|audit)",
    re.IGNORECASE,
)


def walk_repo_files(repo: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        root_path = Path(root)
        for name in sorted(filenames):
            files.append(root_path / name)
    return files


def read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def audit_factory_readiness(repo: Path) -> dict:
    all_files = walk_repo_files(repo)

    test_files: list[str] = []
    test_runners: list[str] = []
    static_checks: list[str] = []
    ci_gates: list[str] = []
    verification_harnesses: list[str] = []
    factory_signals: list[str] = []
    stub_test_warnings: list[str] = []

    for path in all_files:
        rel = path.relative_to(repo).as_posix()
        name = path.name
        parts = path.parts

        if (
            re.match(r"^test_.+\.py$", name)
            or re.match(r"^.+_test\.(?:py|go)$", name)
            or re.match(r"^.+[._](?:test|spec)\.(?:js|mjs|cjs|ts|tsx|jsx)$", name)
        ):
            test_files.append(rel)

        if name in STATIC_CONFIG_FILES:
            static_checks.append(rel)

        if name == "package.json":
            try:
                pkg = json.loads(read_text_safe(path))
            except ValueError:
                pkg = {}
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
            if isinstance(scripts, dict):
                for sname, cmd in scripts.items():
                    if not isinstance(cmd, str):
                        continue
                    low_cmd = cmd.lower()
                    if sname == "test":
                        if "no test specified" in low_cmd:
                            stub_test_warnings.append(f"{rel}#scripts.test is an npm stub")
                        else:
                            test_runners.append(f"{rel}#scripts.test")
                    elif sname in {"lint", "typecheck", "check", "tsc"}:
                        static_checks.append(f"{rel}#scripts.{sname}")
                    elif any(tok in sname.lower() for tok in ("verify", "e2e", "smoke", "audit")):
                        verification_harnesses.append(f"{rel}#scripts.{sname}")

        elif name == "pyproject.toml":
            content = read_text_safe(path)
            if PYPROJECT_LINT_RE.search(content):
                static_checks.append(rel)
            if PYPROJECT_TEST_RE.search(content):
                test_runners.append(f"{rel}#pytest")

        elif name in {"Cargo.toml", "go.mod"}:
            test_runners.append(rel)
            static_checks.append(rel)

        elif name == "Makefile":
            content = read_text_safe(path)
            if re.search(r"^test\s*:", content, re.MULTILINE):
                test_runners.append(f"{rel}#test")
            if re.search(r"^(?:lint|check|typecheck)\s*:", content, re.MULTILINE):
                static_checks.append(f"{rel}#check")
            if re.search(r"^(?:verify|smoke|e2e)\s*:", content, re.MULTILINE):
                verification_harnesses.append(f"{rel}#verify")

        if (
            rel.startswith(".github/workflows/")
            and path.suffix.lower() in {".yml", ".yaml"}
        ) or rel == ".gitlab-ci.yml":
            content = read_text_safe(path)
            if CI_CHECK_STEP_RE.search(content):
                ci_gates.append(rel)
            if CI_AUTOMATION_RE.search(content) or CI_AUTOMATION_NAME_RE.search(name):
                factory_signals.append(f"ci_automation:{rel}")

        if (
            ("scripts" in parts or "tools" in parts or "tests" in parts or "e2e" in parts)
            and path.suffix.lower() in {".py", ".sh", ".mjs", ".js", ".ts"}
            and VERIFY_HARNESS_RE.search(name)
        ):
            verification_harnesses.append(rel)

        if FACTORY_PATH_RE.search(rel) and not AUDIT_EXCLUDE_RE.search(name):
            factory_signals.append(f"scaffolding:{rel}")

    if test_files and not test_runners:
        # Standard unittest / pytest / node --test files can still be run directly when present.
        if any(f.endswith(".py") for f in test_files):
            test_runners.append("python3 -m unittest (inferred from test_*.py)")
        if any(f.endswith(".mjs") for f in test_files):
            test_runners.append("node --test (inferred from *.test.mjs)")

    pillars = {
        "tests_present": bool(test_files and test_runners),
        "static_checks": bool(static_checks),
        "ci_gate": bool(ci_gates),
        "runtime_verification": bool(verification_harnesses),
    }

    missing: list[str] = []
    if not pillars["tests_present"]:
        missing.append("Layer 2: Add real behavioral tests and a single-command test runner.")
    if not pillars["static_checks"]:
        missing.append("Layer 2: Add a deterministic linter or typecheck gate.")
    if not pillars["ci_gate"]:
        missing.append("Layer 2: Wire tests and checks into CI so regressions stop the line.")
    if not pillars["runtime_verification"]:
        missing.append("Layer 3: Add a scripted verification/smoke harness that checks the real artifact.")

    inner_loop_solid = (
        pillars["tests_present"]
        and pillars["ci_gate"]
        and (pillars["static_checks"] or pillars["runtime_verification"])
    )

    if inner_loop_solid:
        verdict = "READY"
        diagnosis = (
            "Layers 2-3 inner loop has automated verification. Ready for narrow automation "
            "(1 trigger + 1 verified loop that can stop the line)."
        )
    elif factory_signals:
        verdict = "PREMATURE_FACTORY"
        diagnosis = (
            "Buy-hard trap detected: automation/factory scaffolding exists before Layers 2-3 "
            "inner-loop verification is solid. Automating an unverified loop multiplies slop. "
            "Mute 'software factory' and lock down tests, CI, and real verification first."
        )
    else:
        verdict = "NOT_READY"
        diagnosis = (
            "Inner loop lacks deterministic verification gates. Build Layers 2-3 before "
            "adding triggers, schedules, or multi-agent fan-out."
        )

    return {
        "verdict": verdict,
        "repo": str(repo.resolve()),
        "diagnosis": diagnosis,
        "pillars": pillars,
        "signals": {
            "test_files": sorted(set(test_files))[:25],
            "test_file_count": len(set(test_files)),
            "test_runners": sorted(set(test_runners)),
            "static_checks": sorted(set(static_checks))[:25],
            "ci_gates": sorted(set(ci_gates)),
            "verification_harnesses": sorted(set(verification_harnesses))[:25],
            "factory_signals": sorted(set(factory_signals))[:25],
            "stub_test_warnings": stub_test_warnings,
        },
        "missing_foundations": missing,
    }


def format_text(report: dict) -> str:
    p = report["pillars"]
    s = report["signals"]
    lines = [
        f"# Software Factory Readiness: {report['verdict']}",
        f"Repo: {report['repo']}",
        "",
        f"Diagnosis: {report['diagnosis']}",
        "",
        "## Inner-Loop Verification Pillars (Poteto Pyramid Layers 2-3)",
        f"- [{'x' if p['tests_present'] else ' '}] Tests & runner ({s['test_file_count']} test files; runners: {', '.join(s['test_runners']) or 'none'})",
        f"- [{'x' if p['static_checks'] else ' '}] Static analysis / lint / typecheck ({len(s['static_checks'])} detected)",
        f"- [{'x' if p['ci_gate'] else ' '}] CI gate running checks ({len(s['ci_gates'])} workflows)",
        f"- [{'x' if p['runtime_verification'] else ' '}] Layer 3 verification harness ({len(s['verification_harnesses'])} detected)",
    ]
    if s["stub_test_warnings"]:
        lines.append("")
        lines.append("## Stub Warnings")
        for w in s["stub_test_warnings"]:
            lines.append(f"- {w}")
    if s["factory_signals"]:
        lines.append("")
        lines.append("## Factory / Automation Scaffolding Detected")
        for sig in s["factory_signals"]:
            lines.append(f"- `{sig}`")
    if report["missing_foundations"]:
        lines.append("")
        lines.append("## Build Before Automating")
        for idx, step in enumerate(report["missing_foundations"], start=1):
            lines.append(f"{idx}. {step}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check whether Layers 1-3 inner-loop verification earns a software factory."
    )
    parser.add_argument("repo_path", nargs="?", default=".", help="Path to repository root.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    repo = Path(args.repo_path)
    if not repo.is_dir():
        print(f"error: repository path does not exist or is not a directory: {repo}", file=sys.stderr)
        return 2

    report = audit_factory_readiness(repo)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text(report))
    return 0 if report["verdict"] == "READY" else 1


if __name__ == "__main__":
    sys.exit(main())
