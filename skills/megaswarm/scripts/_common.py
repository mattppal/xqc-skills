#!/usr/bin/env python3
"""Shared primitives for megaswarm scripts (stdlib only)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
NOOP_COMMANDS = frozenset({":", "true", "exit 0", "return 0"})


def atomic_write_text(path: Path, text: str) -> None:
    """Write text to a temp file in the same directory and atomically rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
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


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def read_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_scope(raw: str) -> str:
    """Normalize a relative repo path or glob pattern for overlap comparison."""
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")
    if not cleaned:
        return "."
    parts = [p for p in PurePosixPath(cleaned).parts if p != "."]
    if any(p == ".." for p in parts):
        raise ValueError(f"write_scope must not traverse outside repo root: {raw!r}")
    return "/".join(parts) or "."


def _scope_static_prefix(scope: str) -> tuple[str, ...]:
    """Return the non-wildcard leading path segments of a normalized scope."""
    if scope == ".":
        return ()
    out: list[str] = []
    for part in scope.split("/"):
        if any(ch in part for ch in ("*", "?", "[")):
            break
        out.append(part)
    return tuple(out)


def _has_wildcard(scope: str) -> bool:
    return any(ch in scope for ch in ("*", "?", "["))


def scopes_overlap(scope_a: str, scope_b: str) -> bool:
    """Conservatively detect whether two normalized repo write scopes can overlap.

    Treats repo root ('.'), identical paths, parent/child containment, and
    wildcard prefixes whose static directory prefix contains the other scope
    as overlapping so two parallel workers cannot mutate the same files.
    """
    a = normalize_scope(scope_a)
    b = normalize_scope(scope_b)
    if a == "." or b == "." or a == b:
        return True

    parts_a = tuple(a.split("/"))
    parts_b = tuple(b.split("/"))
    pref_a = _scope_static_prefix(a)
    pref_b = _scope_static_prefix(b)
    wild_a = _has_wildcard(a)
    wild_b = _has_wildcard(b)

    if not wild_a and not wild_b:
        return parts_a[: len(parts_b)] == parts_b or parts_b[: len(parts_a)] == parts_a

    # If a scope has a wildcard after a prefix, anything under that prefix can overlap
    # unless both wildcards are sibling patterns with disjoint literal prefixes in the same dir.
    min_pref = min(len(pref_a), len(pref_b))
    if pref_a[:min_pref] != pref_b[:min_pref]:
        return False

    # Same static directory prefix: if both are single-segment file globs in the exact same
    # directory with different literal extensions (e.g. "src/*.py" vs "src/*.md"), allow them.
    if (
        wild_a
        and wild_b
        and len(parts_a) == len(parts_b) == len(pref_a) + 1
        and pref_a == pref_b
    ):
        pat_a = parts_a[-1]
        pat_b = parts_b[-1]
        if pat_a.startswith("*.") and pat_b.startswith("*.") and "*" not in pat_a[1:] and "*" not in pat_b[1:]:
            return pat_a == pat_b

    return True


def sha_matches(expected: str, observed: str) -> bool:
    """Return True when two git SHAs match (exact or >=7-char prefix)."""
    exp = (expected or "").strip().lower()
    obs = (observed or "").strip().lower()
    if not HEX_SHA_RE.match(exp) or not HEX_SHA_RE.match(obs):
        return False
    return exp == obs or exp.startswith(obs) or obs.startswith(exp)


def is_noop_command(cmd: str) -> bool:
    """Reject empty or literal no-op done-predicate commands."""
    normalized = " ".join((cmd or "").strip().split()).lower()
    if not normalized:
        return True
    return normalized in NOOP_COMMANDS


def stable_short_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:8]
