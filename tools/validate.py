#!/usr/bin/env python3
"""Validate Agent Skills structure/frontmatter and run all skill test suites.

Zero external dependencies: uses PyYAML when available and falls back to a strict
stdlib YAML frontmatter parser covering the Agent Skills specification.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import unittest

try:
    import yaml  # type: ignore[import-not-found]
except ImportError:
    yaml = None

ALLOWED_FRONTMATTER_KEYS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}
MAX_SKILL_LINES = 250
MAX_NAME_LEN = 64
MAX_DESC_LEN = 1024
MAX_COMPAT_LEN = 500
KEBAB_CASE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        inner = value[1:-1]
        if value[0] == '"':
            inner = (
                inner.replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\\\\", "\\")
            )
        return inner
    return value


def _parse_frontmatter_stdlib(text: str) -> dict:
    """Parse Agent Skills YAML frontmatter using stdlib only."""
    lines = text.splitlines()
    data: dict[str, object] = {}
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if raw[0].isspace():
            raise ValueError(f"Unexpected indentation at frontmatter line {i + 1}: {raw!r}")
        if ":" not in raw:
            raise ValueError(f"Malformed frontmatter line {i + 1}: {raw!r}")

        key, rest = raw.split(":", 1)
        key = key.strip()
        val = rest.strip()
        i += 1

        if val in {"|", "|-", "|+", ">", ">-", ">+"}:
            block_lines: list[str] = []
            while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block_lines.append(lines[i].lstrip())
                i += 1
            joiner = "\n" if val.startswith("|") else " "
            data[key] = joiner.join(line for line in block_lines if line).strip()
        elif val == "":
            # Nested mapping or list (e.g. metadata: or allowed-tools:)
            nested_lines: list[str] = []
            while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                if lines[i].strip() and not lines[i].strip().startswith("#"):
                    nested_lines.append(lines[i].strip())
                i += 1
            if not nested_lines:
                data[key] = ""
            elif all(line.startswith("- ") for line in nested_lines):
                data[key] = [_unquote(line[2:]) for line in nested_lines]
            else:
                nested_map: dict[str, str] = {}
                for nline in nested_lines:
                    if ":" not in nline:
                        raise ValueError(f"Malformed nested frontmatter entry under '{key}': {nline!r}")
                    nk, nv = nline.split(":", 1)
                    nested_map[nk.strip()] = _unquote(nv)
                data[key] = nested_map
        else:
            data[key] = _unquote(val)
    return data


def parse_frontmatter(content: str) -> dict:
    if not content.startswith("---\n"):
        raise ValueError("Missing opening YAML frontmatter delimiter ('---')")
    match = re.match(r"^---\n(.*?)\n---(?:\n|$)", content, re.DOTALL)
    if not match:
        raise ValueError("Missing closing YAML frontmatter delimiter ('---')")
    fm_text = match.group(1)

    if yaml is not None:
        parsed = yaml.safe_load(fm_text)
    else:
        parsed = _parse_frontmatter_stdlib(fm_text)

    if not isinstance(parsed, dict):
        raise ValueError("YAML frontmatter must be a mapping")
    return parsed


def validate_skill_dir(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"{skill_dir.name}: missing SKILL.md"]

    content = skill_md.read_text(encoding="utf-8")
    lines = content.splitlines()
    if len(lines) > MAX_SKILL_LINES:
        errors.append(
            f"{skill_dir.name}: SKILL.md has {len(lines)} lines (budget is {MAX_SKILL_LINES})"
        )

    try:
        fm = parse_frontmatter(content)
    except Exception as exc:
        return errors + [f"{skill_dir.name}: {exc}"]

    unexpected = sorted(set(fm.keys()) - ALLOWED_FRONTMATTER_KEYS)
    if unexpected:
        errors.append(
            f"{skill_dir.name}: unexpected frontmatter key(s): {', '.join(unexpected)} "
            f"(allowed: {', '.join(sorted(ALLOWED_FRONTMATTER_KEYS))})"
        )

    name = fm.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append(f"{skill_dir.name}: frontmatter missing non-empty string 'name'")
    else:
        name = name.strip()
        if not KEBAB_CASE_RE.match(name):
            errors.append(f"{skill_dir.name}: name {name!r} must be kebab-case")
        if len(name) > MAX_NAME_LEN:
            errors.append(f"{skill_dir.name}: name exceeds {MAX_NAME_LEN} chars ({len(name)})")
        if name != skill_dir.name:
            errors.append(
                f"{skill_dir.name}: frontmatter name {name!r} does not match folder name {skill_dir.name!r}"
            )

    desc = fm.get("description")
    if not isinstance(desc, str) or not desc.strip():
        errors.append(f"{skill_dir.name}: frontmatter missing non-empty string 'description'")
    else:
        desc = desc.strip()
        if "<" in desc or ">" in desc:
            errors.append(f"{skill_dir.name}: description cannot contain '<' or '>'")
        if len(desc) > MAX_DESC_LEN:
            errors.append(
                f"{skill_dir.name}: description exceeds {MAX_DESC_LEN} chars ({len(desc)})"
            )

    if "compatibility" in fm:
        compat = fm["compatibility"]
        if not isinstance(compat, str):
            errors.append(f"{skill_dir.name}: compatibility must be a string")
        elif len(compat) > MAX_COMPAT_LEN:
            errors.append(
                f"{skill_dir.name}: compatibility exceeds {MAX_COMPAT_LEN} chars ({len(compat)})"
            )

    if "license" in fm and not isinstance(fm["license"], str):
        errors.append(f"{skill_dir.name}: license must be a string")

    if "metadata" in fm and not isinstance(fm["metadata"], dict):
        errors.append(f"{skill_dir.name}: metadata must be a mapping")

    if "allowed-tools" in fm and not isinstance(fm["allowed-tools"], (str, list)):
        errors.append(f"{skill_dir.name}: allowed-tools must be a string or list")

    return errors


def discover_skill_dirs(repo_root: Path) -> list[Path]:
    skills_root = repo_root / "skills"
    if not skills_root.is_dir():
        return []
    return sorted(
        p
        for p in skills_root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name != "__pycache__"
    )


def run_skill_tests(skill_dirs: list[Path]) -> tuple[bool, int]:
    total_tests = 0
    all_ok = True
    loader = unittest.TestLoader()
    runner = unittest.TextTestRunner(verbosity=2)

    for skill_dir in skill_dirs:
        tests_dir = skill_dir / "tests"
        if not tests_dir.is_dir():
            continue
        test_files = sorted(tests_dir.glob("test_*.py"))
        if not test_files:
            continue
        print(f"\n=== Running tests for {skill_dir.name} ({len(test_files)} file(s)) ===")
        suite = loader.discover(start_dir=str(tests_dir), pattern="test_*.py", top_level_dir=str(tests_dir))
        count = suite.countTestCases()
        if count == 0:
            print(f"ERROR: {tests_dir} matched test_*.py files but loaded 0 test cases", file=sys.stderr)
            all_ok = False
            continue
        result = runner.run(suite)
        total_tests += result.testsRun
        if not result.wasSuccessful():
            all_ok = False

    return all_ok, total_tests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate skills/ and run all skill unit tests.")
    parser.add_argument(
        "--repo",
        default=str(Path(__file__).resolve().parent.parent),
        help="Repository root directory.",
    )
    parser.add_argument(
        "--skip-tests",
        action="store_true",
        help="Run frontmatter and layout checks only.",
    )
    args = parser.parse_args(argv)
    repo_root = Path(args.repo).resolve()

    errors: list[str] = []
    agents_skills = repo_root / ".agents" / "skills"
    if agents_skills.exists():
        errors.append("Found .agents/skills/ in repository; source skills belong under skills/ only.")

    skill_dirs = discover_skill_dirs(repo_root)
    if not skill_dirs:
        print("ERROR: no skill directories found under skills/", file=sys.stderr)
        return 1

    print(f"Validating {len(skill_dirs)} skill(s) under {repo_root / 'skills'}...")
    for skill_dir in skill_dirs:
        skill_errors = validate_skill_dir(skill_dir)
        if skill_errors:
            errors.extend(skill_errors)
        else:
            line_count = len((skill_dir / "SKILL.md").read_text(encoding="utf-8").splitlines())
            print(f"  OK  {skill_dir.name} ({line_count}/{MAX_SKILL_LINES} lines)")

    if errors:
        print("\nValidation failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    if not args.skip_tests:
        ok, total_tests = run_skill_tests(skill_dirs)
        if not ok or total_tests == 0:
            print(f"\nTests failed (ran {total_tests} test(s)).", file=sys.stderr)
            return 1
        print(f"\nAll validations passed and {total_tests} test(s) succeeded.")
    else:
        print("\nAll skill validations passed.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
