#!/usr/bin/env python3
"""Audit Layer 4 prose instruction surfaces against Layer 2-3 deterministic checks.

Implements Lauren Tan's (@poteto) Poteto Pyramid v2 and Encode Lessons in Structure:
measures always-on prompt/skill prose tax, flags over-budget skills, stale file
references, and repeated imperative prose rules that belong in lints, types, or tests.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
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

ALWAYS_ON_ROOT_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
    ".github/copilot-instructions.md",
)

IMPERATIVE_LINE_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)\s+(?P<body>.+)$"
)
IMPERATIVE_VERB_RE = re.compile(
    r"\b(?:always|never|must|do not|don't|avoid|forbid|forbidden|ban|required|"
    r"strictly|ensure|make sure|remember to|only use|no quiet fallbacks)\b",
    re.IGNORECASE,
)
BACKTICK_PATH_RE = re.compile(r"`([^`\n]+)`")
KNOWN_EXTS = {
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".md",
    ".mdc",
    ".json",
    ".yml",
    ".yaml",
    ".sh",
    ".toml",
    ".rs",
    ".go",
    ".css",
    ".html",
}
STOPWORDS = {
    "the",
    "a",
    "an",
    "to",
    "of",
    "in",
    "on",
    "for",
    "and",
    "or",
    "with",
    "by",
    "from",
    "at",
    "is",
    "are",
    "be",
    "it",
    "this",
    "that",
    "your",
    "you",
    "do",
    "not",
    "dont",
    "always",
    "never",
    "must",
    "only",
    "use",
    "when",
    "if",
    "before",
    "after",
    "all",
    "any",
    "every",
    "make",
    "sure",
}
LINTER_CONFIG_NAMES = {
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
    ".eslintrc.yml",
    ".eslintrc.yaml",
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.ts",
    ".golangci.yml",
    ".golangci.yaml",
}
PYPROJECT_ENFORCER_RE = re.compile(
    r"^\s*\[tool\.(?:ruff|mypy|pyright|flake8|pylint|pytest)\b",
    re.MULTILINE,
)


@dataclass
class ProseFileInfo:
    path: str
    kind: str
    lines: int
    bytes: int
    always_on_tokens_est: int
    imperative_rules: int


@dataclass
class Finding:
    kind: str
    severity: str
    file: str
    line: int
    message: str
    principle: str
    pyramid_layer: str


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def extract_frontmatter(text: str) -> tuple[dict[str, str], str]:
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.DOTALL)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in match.group(1).splitlines():
        key_match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", raw_line)
        if key_match:
            key = key_match.group(1)
            val = key_match.group(2).strip().strip("\"'")
            meta[key] = val
            current_key = key
        elif current_key and raw_line.startswith((" ", "\t")):
            extra = raw_line.strip()
            meta[current_key] = f"{meta[current_key]} {extra}".strip()
    return meta, text[match.end() :]


def walk_repo_files(repo: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        root_path = Path(root)
        for name in sorted(filenames):
            files.append(root_path / name)
    return files


def normalize_rule_key(text: str) -> str:
    cleaned = re.sub(r"`[^`]*`", " ", text.lower())
    tokens = re.findall(r"[a-z0-9_-]{3,}", cleaned)
    meaningful = [t for t in tokens if t not in STOPWORDS]
    return " ".join(meaningful[:8])


def extract_imperative_rules(text: str) -> list[tuple[int, str, str]]:
    rules: list[tuple[int, str, str]] = []
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        bullet = IMPERATIVE_LINE_RE.match(line)
        if not bullet:
            continue
        body = bullet.group("body").strip()
        if IMPERATIVE_VERB_RE.search(body):
            key = normalize_rule_key(body)
            if len(key.split()) >= 3:
                rules.append((lineno, body, key))
    return rules


def find_stale_paths(repo: Path, prose_file: Path, text: str) -> list[tuple[int, str]]:
    stale: list[tuple[int, str]] = []
    in_fence = False
    seen: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in BACKTICK_PATH_RE.finditer(line):
            candidate = match.group(1).strip()
            if (
                not candidate
                or candidate in seen
                or "/" not in candidate
                or candidate.startswith(("/", "~", "http://", "https://", "./", "../", "."))
                or any(ch in candidate for ch in (" ", "<", ">", "*", "{", "}", "$", ":", "|"))
            ):
                continue
            ext = Path(candidate).suffix.lower()
            if ext not in KNOWN_EXTS:
                continue
            if (
                (repo / candidate).exists()
                or (prose_file.parent / candidate).exists()
                or (repo / "skills" / candidate).exists()
            ):
                continue
            seen.add(candidate)
            stale.append((lineno, candidate))
    return stale


def discover_enforcers(repo: Path, all_files: list[Path]) -> dict[str, list[str]]:
    enforcers: dict[str, list[str]] = {
        "ci": [],
        "linters_typecheck": [],
        "tests": [],
        "check_scripts": [],
    }
    for path in all_files:
        rel = path.relative_to(repo).as_posix()
        name = path.name
        parts = path.parts

        if (
            rel.startswith(".github/workflows/")
            and path.suffix.lower() in {".yml", ".yaml"}
        ) or rel == ".gitlab-ci.yml":
            enforcers["ci"].append(rel)

        if name in LINTER_CONFIG_NAMES:
            enforcers["linters_typecheck"].append(rel)
        elif name == "pyproject.toml":
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content = ""
            if PYPROJECT_ENFORCER_RE.search(content):
                enforcers["linters_typecheck"].append(rel)
        elif name == "package.json":
            try:
                pkg = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
            except (OSError, ValueError):
                pkg = {}
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
            if isinstance(scripts, dict):
                for script_name, script_cmd in scripts.items():
                    if not isinstance(script_cmd, str):
                        continue
                    if "no test specified" in script_cmd.lower():
                        continue
                    if script_name in {"lint", "typecheck", "check", "format:check"}:
                        enforcers["linters_typecheck"].append(f"{rel}#scripts.{script_name}")
                    elif script_name == "test":
                        enforcers["tests"].append(f"{rel}#scripts.test")

        if (
            re.match(r"^test_.+\.py$", name)
            or re.match(r"^.+_test\.(?:py|go)$", name)
            or re.match(r"^.+[._](?:test|spec)\.(?:js|mjs|cjs|ts|tsx|jsx)$", name)
        ):
            enforcers["tests"].append(rel)

        if (
            ("tools" in parts or "scripts" in parts)
            and path.suffix.lower() in {".py", ".sh", ".mjs", ".js", ".ts"}
            and re.search(r"(?:check|lint|validate|verify|audit)", name, re.IGNORECASE)
        ):
            enforcers["check_scripts"].append(rel)

    for key in enforcers:
        enforcers[key] = sorted(set(enforcers[key]))
    return enforcers


def classify_prose_files(repo: Path, all_files: list[Path]) -> list[tuple[Path, str]]:
    prose: list[tuple[Path, str]] = []
    seen_real: set[Path] = set()

    def add_if_new(path: Path, kind: str) -> None:
        real = path.resolve()
        if real in seen_real:
            return
        seen_real.add(real)
        prose.append((path, kind))

    for rel in ALWAYS_ON_ROOT_FILES:
        candidate = repo / rel
        if candidate.is_file():
            add_if_new(candidate, "always_on")

    for path in all_files:
        rel = path.relative_to(repo).as_posix()
        name = path.name
        if name in {"AGENTS.md", "CLAUDE.md"}:
            add_if_new(path, "always_on")
        elif rel.startswith(".cursor/rules/") and path.suffix.lower() in {".md", ".mdc"}:
            add_if_new(path, "cursor_rule")
        elif name == "SKILL.md" and (
            rel == "SKILL.md"
            or rel.startswith("skills/")
            or rel.startswith(".cursor/skills/")
            or rel.startswith(".claude/skills/")
        ):
            add_if_new(path, "skill")
    return prose


def analyze_repo(
    repo: Path,
    *,
    max_always_on_tokens: int = 4000,
    max_skill_lines: int = 250,
) -> dict:
    all_files = walk_repo_files(repo)
    enforcers = discover_enforcers(repo, all_files)
    prose_targets = classify_prose_files(repo, all_files)

    prose_infos: list[ProseFileInfo] = []
    findings: list[Finding] = []
    rule_clusters: dict[str, list[tuple[str, int, str]]] = defaultdict(list)

    always_on_bytes = 0
    always_on_tokens = 0
    skill_catalog_tokens = 0
    skill_count = 0
    total_imperative_rules = 0

    for path, raw_kind in prose_targets:
        rel = path.relative_to(repo).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = len(text.splitlines())
        size_bytes = len(text.encode("utf-8"))
        meta, _ = extract_frontmatter(text)

        effective_kind = raw_kind
        file_always_on_tokens = 0

        if raw_kind == "always_on":
            always_on_bytes += size_bytes
            file_always_on_tokens = estimate_tokens(text)
            always_on_tokens += file_always_on_tokens
        elif raw_kind == "cursor_rule":
            if meta.get("alwaysApply", "").lower() == "true":
                effective_kind = "always_on_rule"
                always_on_bytes += size_bytes
                file_always_on_tokens = estimate_tokens(text)
                always_on_tokens += file_always_on_tokens
        elif raw_kind == "skill":
            skill_count += 1
            catalog_entry = f"{meta.get('name', path.parent.name)}: {meta.get('description', '')}"
            file_always_on_tokens = estimate_tokens(catalog_entry)
            skill_catalog_tokens += file_always_on_tokens
            always_on_tokens += file_always_on_tokens
            if lines > max_skill_lines:
                findings.append(
                    Finding(
                        kind="skill_over_budget",
                        severity="high",
                        file=rel,
                        line=1,
                        message=(
                            f"SKILL.md is {lines} lines (budget: {max_skill_lines}). "
                            "Move reference tables to references/ or replace prose with scripts."
                        ),
                        principle="Guard the Context Window / Subtract Before You Add",
                        pyramid_layer="Layer 4 (Prose)",
                    )
                )

        rules = extract_imperative_rules(text)
        total_imperative_rules += len(rules)
        for lineno, body, key in rules:
            rule_clusters[key].append((rel, lineno, body))

        for lineno, stale_ref in find_stale_paths(repo, path, text):
            findings.append(
                Finding(
                    kind="stale_path_reference",
                    severity="medium",
                    file=rel,
                    line=lineno,
                    message=f"Stale prose reference `{stale_ref}` does not exist on disk.",
                    principle="Subtract Before You Add",
                    pyramid_layer="Layer 4 (Prose)",
                )
            )

        prose_infos.append(
            ProseFileInfo(
                path=rel,
                kind=effective_kind,
                lines=lines,
                bytes=size_bytes,
                always_on_tokens_est=file_always_on_tokens,
                imperative_rules=len(rules),
            )
        )

    if always_on_tokens > max_always_on_tokens:
        findings.append(
            Finding(
                kind="always_on_bloat",
                severity="high",
                file=prose_infos[0].path if prose_infos else ".",
                line=1,
                message=(
                    f"Always-on prose tax is ~{always_on_tokens} tokens "
                    f"(budget: {max_always_on_tokens}). Every session pays this context tax on turn 1."
                ),
                principle="Guard the Context Window / Encode Lessons in Structure",
                pyramid_layer="Layer 4 (Prose)",
            )
        )

    enforcer_count = sum(len(v) for v in enforcers.values())
    has_enforcers = enforcer_count > 0

    rule_to_enforcer_table: list[dict] = []
    for key, occurrences in sorted(
        rule_clusters.items(), key=lambda item: (-len(item[1]), item[0])
    ):
        sample_file, sample_line, sample_body = occurrences[0]
        files = sorted({f for f, _, _ in occurrences})
        if len(occurrences) >= 2:
            status = "REPEATED_UNENCODED"
            findings.append(
                Finding(
                    kind="repeated_imperative_rule",
                    severity="high",
                    file=sample_file,
                    line=sample_line,
                    message=(
                        f"Rule repeated {len(occurrences)}x across {', '.join(files)}: "
                        f"\"{sample_body[:100]}\". Lift to a lint, type, or test and delete the prose."
                    ),
                    principle="Encode Lessons in Structure",
                    pyramid_layer="Layer 4 -> Layer 2 (Static/Lint/Test)",
                )
            )
        else:
            status = "PROSE_ONLY" if not has_enforcers else "PROSE_WITH_REPO_CHECKS"

        rule_to_enforcer_table.append(
            {
                "rule": sample_body,
                "occurrences": len(occurrences),
                "files": files,
                "status": status,
                "recommended_layer": (
                    "Layer 2 (Lint / Type / Test)"
                    if len(occurrences) >= 2 or not has_enforcers
                    else "Audit: keep only if irreducible judgment"
                ),
            }
        )

    if total_imperative_rules >= 8 and enforcer_count == 0:
        findings.append(
            Finding(
                kind="unencoded_prose_heavy",
                severity="high",
                file=prose_infos[0].path if prose_infos else ".",
                line=1,
                message=(
                    f"Found {total_imperative_rules} imperative prose rules with 0 detected "
                    "Layer 2-3 enforcers (no CI, linter, typecheck, or tests). Hope is not enforcement."
                ),
                principle="Encode Lessons in Structure / Build the Lever",
                pyramid_layer="Layer 4 -> Layers 2-3",
            )
        )

    verdict = "OVERCOOKED" if findings else "CLEAN"
    ratio = (
        round(total_imperative_rules / enforcer_count, 2)
        if enforcer_count > 0
        else float(total_imperative_rules)
    )

    return {
        "verdict": verdict,
        "repo": str(repo.resolve()),
        "summary": {
            "prose_file_count": len(prose_infos),
            "always_on_bytes": always_on_bytes,
            "always_on_tokens_est": always_on_tokens,
            "max_always_on_tokens": max_always_on_tokens,
            "skill_count": skill_count,
            "skill_catalog_tokens_est": skill_catalog_tokens,
            "imperative_rule_count": total_imperative_rules,
            "enforcer_count": enforcer_count,
            "prose_to_enforcer_ratio": ratio,
            "finding_count": len(findings),
        },
        "enforcers": enforcers,
        "prose_files": [asdict(item) for item in prose_infos],
        "rule_to_enforcer_table": rule_to_enforcer_table[:25],
        "findings": [asdict(f) for f in findings],
    }


def format_text(report: dict) -> str:
    s = report["summary"]
    lines = [
        f"# Prose Tax Audit: {report['verdict']}",
        f"Repo: {report['repo']}",
        "",
        "## Summary",
        f"- Prose files scanned: {s['prose_file_count']} (skills: {s['skill_count']})",
        f"- Always-on prompt tax: ~{s['always_on_tokens_est']} tokens (budget: {s['max_always_on_tokens']}; skill catalog: ~{s['skill_catalog_tokens_est']})",
        f"- Imperative prose rules: {s['imperative_rule_count']}",
        f"- Layer 2-3 enforcers detected: {s['enforcer_count']} (prose/enforcer ratio: {s['prose_to_enforcer_ratio']})",
    ]
    if report["findings"]:
        lines.append("")
        lines.append("## Findings")
        for f in report["findings"]:
            lines.append(
                f"- [{f['severity'].upper()}] `{f['file']}:{f['line']}` ({f['kind']}): "
                f"{f['message']} [{f['principle']} | {f['pyramid_layer']}]"
            )
    else:
        lines.append("")
        lines.append("No prose tax violations detected.")

    repeated = [
        r for r in report["rule_to_enforcer_table"] if r["status"] == "REPEATED_UNENCODED"
    ]
    if repeated:
        lines.append("")
        lines.append("## Rule-to-Enforcer Migration Candidates")
        for r in repeated[:10]:
            lines.append(
                f"- ({r['occurrences']}x in {', '.join(r['files'])}) {r['rule'][:90]} -> {r['recommended_layer']}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit Layer 4 prose tax vs Layer 2-3 deterministic checks."
    )
    parser.add_argument("repo_path", nargs="?", default=".", help="Path to repository root.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    parser.add_argument(
        "--max-always-on-tokens",
        type=int,
        default=4000,
        help="Always-on prose token budget before flagging bloat (default: 4000).",
    )
    parser.add_argument(
        "--max-skill-lines",
        type=int,
        default=250,
        help="Max lines allowed per SKILL.md (default: 250).",
    )
    args = parser.parse_args(argv)

    repo = Path(args.repo_path)
    if not repo.is_dir():
        print(f"error: repository path does not exist or is not a directory: {repo}", file=sys.stderr)
        return 2

    report = analyze_repo(
        repo,
        max_always_on_tokens=args.max_always_on_tokens,
        max_skill_lines=args.max_skill_lines,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text(report))
    return 1 if report["verdict"] != "CLEAN" else 0


if __name__ == "__main__":
    sys.exit(main())
