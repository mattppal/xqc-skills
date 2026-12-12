#!/usr/bin/env python3
"""Behavior tests for megaswarm deterministic enforcement scripts."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"


def _run_script(script_name: str, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *args],
        cwd=str(cwd or SKILL_DIR),
        capture_output=True,
        text=True,
        check=False,
    )


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial checkpoint"], cwd=str(repo), check=True)
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


class TestPreflight(unittest.TestCase):
    def test_clean_repo_and_passing_done_cmd_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            sha = _init_git_repo(repo)
            out_path = Path(tmp) / "preflight.json"

            proc = _run_script(
                "preflight.py",
                [
                    "--repo",
                    str(repo),
                    "--done-cmd",
                    f"{sys.executable} -c \"import app; assert app.VALUE == 1\"",
                    "--base-sha",
                    sha,
                    "--out",
                    str(out_path),
                ],
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["base_sha"], sha)
            self.assertEqual(payload["baseline_exit_code"], 0)
            self.assertTrue(out_path.is_file())
            self.assertEqual(json.loads(out_path.read_text(encoding="utf-8"))["base_sha"], sha)

    def test_dirty_worktree_blocked_unless_allow_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(repo)
            (repo / "untracked.txt").write_text("drift\n", encoding="utf-8")

            blocked = _run_script(
                "preflight.py",
                ["--repo", str(repo), "--done-cmd", f"{sys.executable} -c \"assert True\""],
            )
            self.assertEqual(blocked.returncode, 1)
            blocked_data = json.loads(blocked.stdout)
            self.assertFalse(blocked_data["ok"])
            self.assertTrue(any("uncommitted" in f for f in blocked_data["failures"]))

            allowed = _run_script(
                "preflight.py",
                ["--repo", str(repo), "--done-cmd", f"{sys.executable} -c \"assert True\"", "--allow-dirty"],
            )
            self.assertEqual(allowed.returncode, 0, allowed.stdout)

    def test_rejects_noop_and_failing_done_cmd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(repo)

            noop = _run_script("preflight.py", ["--repo", str(repo), "--done-cmd", "true"])
            self.assertEqual(noop.returncode, 1)
            self.assertFalse(json.loads(noop.stdout)["ok"])

            failing = _run_script(
                "preflight.py",
                ["--repo", str(repo), "--done-cmd", f"{sys.executable} -c \"raise SystemExit(1)\""],
            )
            self.assertEqual(failing.returncode, 1)

            tdd_ok = _run_script(
                "preflight.py",
                [
                    "--repo",
                    str(repo),
                    "--done-cmd",
                    f"{sys.executable} -c \"raise SystemExit(1)\"",
                    "--allow-baseline-fail",
                ],
            )
            self.assertEqual(tdd_ok.returncode, 0, tdd_ok.stdout)
            self.assertEqual(json.loads(tdd_ok.stdout)["baseline_exit_code"], 1)

    def test_rejects_mismatched_base_sha_and_invalid_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(repo)

            bad_sha = _run_script(
                "preflight.py",
                [
                    "--repo",
                    str(repo),
                    "--done-cmd",
                    f"{sys.executable} -c \"assert True\"",
                    "--base-sha",
                    "deadbeef1234",
                ],
            )
            self.assertEqual(bad_sha.returncode, 1)

            bad_timeout = _run_script(
                "preflight.py",
                ["--repo", str(repo), "--done-cmd", f"{sys.executable} -c \"assert True\"", "--timeout-sec", "0"],
            )
            self.assertEqual(bad_timeout.returncode, 2)


class TestPlanManifest(unittest.TestCase):
    def _write_spec(self, path: Path, spec: dict) -> Path:
        path.write_text(json.dumps(spec), encoding="utf-8")
        return path

    def test_coverage_plan_creates_isolated_dirs_and_gradual_ramp_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_root = root / ".megaswarm"
            spec = {
                "mode": "coverage",
                "environment": "local",
                "base_sha": "abcdef1234567890",
                "done_cmd": "pytest -q",
                "max_concurrent": 4,
                "ramp_start": 2,
                "workers": [
                    {"id": "w1", "write_scope": ["src/auth"]},
                    {"id": "w2", "write_scope": ["src/billing"]},
                    {"id": "w3", "write_scope": ["src/search"]},
                    {"id": "w4", "write_scope": ["src/notify"]},
                    {"id": "w5", "write_scope": ["docs/*.md"]},
                    {"id": "w6", "write_scope": ["docs/*.txt"]},
                ],
            }
            spec_path = self._write_spec(root / "spec.json", spec)

            first = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--state-root", str(state_root)])
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            manifest = json.loads(first.stdout)["manifest"]
            # Gradual ramp: canary 2, then 4
            self.assertEqual(manifest["waves"][0]["batches"], [["w1", "w2"], ["w3", "w4", "w5", "w6"]])
            self.assertTrue(Path(manifest["manifest_path"]).is_file())
            for w in manifest["workers"]:
                self.assertTrue(Path(w["output_file"]).parent.is_dir())

            # Rerunning produces identical run_id and manifest (idempotency)
            second = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--state-root", str(state_root)])
            self.assertEqual(second.returncode, 0)
            self.assertEqual(json.loads(second.stdout)["manifest"]["run_id"], manifest["run_id"])

    def test_rejects_overlapping_write_scopes_and_allows_distinct_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            overlap_spec = {
                "mode": "coverage",
                "environment": "cloud",
                "base_sha": "abcdef1234",
                "done_cmd": "pytest -q",
                "workers": [
                    {"id": "w1", "slice": "core", "write_scope": ["src/api"]},
                    {"id": "w2", "slice": "users", "write_scope": ["src/api/users.py"]},
                ],
            }
            spec_path = self._write_spec(root / "overlap.json", overlap_spec)
            proc = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--dry-run"])
            self.assertEqual(proc.returncode, 1)
            errors = json.loads(proc.stdout)["errors"]
            self.assertTrue(any("overlapping write_scope" in e for e in errors))

            # Distinct worktrees allow same write_scope in megacook bakeoff
            megacook_spec = {
                "mode": "megacook",
                "environment": "cloud",
                "base_sha": "abcdef1234",
                "done_cmd": "pytest -q",
                "selection_rule": "best_of",
                "workers": [
                    {"id": "cand-a", "role": "builder", "worktree": "wt-a", "write_scope": ["src/api"]},
                    {"id": "cand-b", "role": "builder", "worktree": "wt-b", "write_scope": ["src/api"]},
                    {"id": "grief-1", "role": "breaker", "wave": 2, "read_only": True},
                ],
            }
            mc_path = self._write_spec(root / "megacook.json", megacook_spec)
            mc_proc = _run_script("plan_manifest.py", ["--spec", str(mc_path), "--dry-run", "--format", "markdown"])
            self.assertEqual(mc_proc.returncode, 0, mc_proc.stdout + mc_proc.stderr)
            self.assertIn("Selection rule: `best_of`", mc_proc.stdout)

    def test_enforces_local_concurrency_cap_unless_unhinged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = {
                "mode": "gauntlet",
                "environment": "local",
                "base_sha": "1234567890ab",
                "done_cmd": "pytest -q",
                "max_concurrent": 12,
                "workers": [
                    {"id": "g1", "role": "breaker", "read_only": True, "seed": "1"},
                    {"id": "g2", "role": "breaker", "read_only": True, "seed": "2"},
                ],
            }
            spec_path = self._write_spec(root / "cap.json", spec)

            capped = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--dry-run"])
            self.assertEqual(capped.returncode, 1)
            self.assertTrue(any("exceeds safe local cap" in e for e in json.loads(capped.stdout)["errors"]))

            unhinged = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--dry-run", "--unhinged"])
            self.assertEqual(unhinged.returncode, 0, unhinged.stdout)

    def test_enforces_gauntlet_distinct_seeds_and_megacook_selection_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dup_seed = self._write_spec(
                root / "dup.json",
                {
                    "mode": "gauntlet",
                    "environment": "cloud",
                    "base_sha": "1234567890ab",
                    "done_cmd": "pytest -q",
                    "workers": [
                        {"id": "g1", "role": "breaker", "read_only": True, "seed": "42"},
                        {"id": "g2", "role": "breaker", "read_only": True, "seed": "42"},
                    ],
                },
            )
            proc = _run_script("plan_manifest.py", ["--spec", str(dup_seed), "--dry-run"])
            self.assertEqual(proc.returncode, 1)
            self.assertTrue(any("duplicate gauntlet seed/persona" in e for e in json.loads(proc.stdout)["errors"]))

            missing_rule = self._write_spec(
                root / "mc_bad.json",
                {
                    "mode": "megacook",
                    "environment": "cloud",
                    "base_sha": "1234567890ab",
                    "done_cmd": "pytest -q",
                    "workers": [{"id": "only-one", "role": "builder", "worktree": "wt-1", "write_scope": ["src"]}],
                },
            )
            mc_proc = _run_script("plan_manifest.py", ["--spec", str(missing_rule), "--dry-run"])
            self.assertEqual(mc_proc.returncode, 1)
            errs = json.loads(mc_proc.stdout)["errors"]
            self.assertTrue(any("selection_rule" in e for e in errs))
            self.assertTrue(any("at least 2 builder" in e for e in errs))


class TestAggregate(unittest.TestCase):
    def _create_manifest(self, root: Path, spec: dict) -> dict:
        spec_path = root / "spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        proc = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--state-root", str(root / ".megaswarm")])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)["manifest"]

    def test_drops_missing_sha_missing_method_and_no_evidence_and_tracks_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sha = "a1b2c3d4e5f60708090a"
            manifest = self._create_manifest(
                root,
                {
                    "mode": "coverage",
                    "environment": "cloud",
                    "base_sha": sha,
                    "done_cmd": "pytest -q",
                    "method": "pytest 3 runs",
                    "workers": [
                        {"id": "ok-worker", "write_scope": ["src/a"]},
                        {"id": "wrong-sha", "write_scope": ["src/b"]},
                        {"id": "no-evidence", "write_scope": ["src/c"]},
                        {"id": "missing-method", "write_scope": ["src/d"]},
                        {"id": "dropout-worker", "write_scope": ["src/e"]},
                    ],
                },
            )
            by_id = {w["id"]: Path(w["output_file"]) for w in manifest["workers"]}

            by_id["ok-worker"].write_text(
                json.dumps(
                    {
                        "worker_id": "ok-worker",
                        "status": "PASS",
                        "verified_sha": sha[:10],
                        "method": "pytest 3 runs",
                        "commands_run": [{"cmd": "pytest src/a", "exit_code": 0}],
                    }
                ),
                encoding="utf-8",
            )
            by_id["wrong-sha"].write_text(
                json.dumps(
                    {
                        "worker_id": "wrong-sha",
                        "status": "PASS",
                        "verified_sha": "ffffffffffff",
                        "method": "pytest 3 runs",
                        "commands_run": [{"cmd": "pytest src/b", "exit_code": 0}],
                        "attempt": 2,
                    }
                ),
                encoding="utf-8",
            )
            by_id["no-evidence"].write_text(
                json.dumps(
                    {
                        "worker_id": "no-evidence",
                        "status": "PASS",
                        "verified_sha": sha,
                        "method": "pytest 3 runs",
                        "commands_run": [],
                        "attempt": 1,
                    }
                ),
                encoding="utf-8",
            )
            by_id["missing-method"].write_text(
                json.dumps(
                    {
                        "worker_id": "missing-method",
                        "status": "PASS",
                        "verified_sha": sha,
                        "commands_run": [{"cmd": "pytest src/d", "exit_code": 0}],
                    }
                ),
                encoding="utf-8",
            )

            tsv_path = root / "decisions.tsv"
            proc = _run_script(
                "aggregate.py",
                ["--manifest", manifest["manifest_path"], "--audit-tsv", str(tsv_path), "--format", "json"],
            )
            self.assertEqual(proc.returncode, 1)
            sc = json.loads(proc.stdout)
            self.assertEqual(sc["verdict"], "FAIL")
            self.assertEqual(sc["counts"]["passed"], 1)
            self.assertEqual(sc["counts"]["dropouts"], 1)
            self.assertEqual(sc["counts"]["dropped_noncompliant"], 3)
            self.assertEqual(sc["counts"]["gaps"], 4)

            rows = {r["worker_id"]: r for r in sc["workers"]}
            self.assertEqual(rows["ok-worker"]["compliance"], "OK")
            self.assertEqual(rows["wrong-sha"]["compliance"], "DROPPED_SHA_MISMATCH")
            self.assertEqual(rows["wrong-sha"]["action"], "RECORD_GAP")
            self.assertEqual(rows["no-evidence"]["compliance"], "DROPPED_NO_EVIDENCE")
            self.assertEqual(rows["no-evidence"]["action"], "RESPAWN_ONCE")
            self.assertEqual(rows["missing-method"]["compliance"], "DROPPED_MISSING_METHOD")
            self.assertEqual(rows["dropout-worker"]["status"], "DROPOUT")

            # Re-running aggregate.py upserts the same (run_id, wave) TSV row idempotently
            _run_script(
                "aggregate.py",
                ["--manifest", manifest["manifest_path"], "--audit-tsv", str(tsv_path), "--format", "markdown"],
            )
            tsv_lines = tsv_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(tsv_lines), 2)

    def test_megacook_selects_highest_scoring_winner_and_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sha = "1234567890abcdef"
            manifest = self._create_manifest(
                root,
                {
                    "mode": "megacook",
                    "environment": "cloud",
                    "base_sha": sha,
                    "done_cmd": "pytest -q",
                    "selection_rule": "best_of",
                    "workers": [
                        {"id": "cand-a", "role": "builder", "worktree": "wt-a", "write_scope": ["src"]},
                        {"id": "cand-b", "role": "builder", "worktree": "wt-b", "write_scope": ["src"]},
                    ],
                },
            )
            by_id = {w["id"]: Path(w["output_file"]) for w in manifest["workers"]}
            by_id["cand-a"].write_text(
                json.dumps(
                    {
                        "worker_id": "cand-a",
                        "status": "PASS",
                        "verified_sha": sha,
                        "commands_run": [{"cmd": "pytest -q", "exit_code": 0}],
                        "score": 84,
                        "duration_sec": 20.0,
                    }
                ),
                encoding="utf-8",
            )
            by_id["cand-b"].write_text(
                json.dumps(
                    {
                        "worker_id": "cand-b",
                        "status": "PASS",
                        "verified_sha": sha,
                        "commands_run": [{"cmd": "pytest -q", "exit_code": 0}],
                        "score": 96,
                        "duration_sec": 25.0,
                    }
                ),
                encoding="utf-8",
            )

            proc = _run_script("aggregate.py", ["--manifest", manifest["manifest_path"], "--format", "json"])
            self.assertEqual(proc.returncode, 0, proc.stdout)
            sc = json.loads(proc.stdout)
            self.assertEqual(sc["verdict"], "PASS")
            self.assertEqual(sc["winner"], "cand-b")
            self.assertEqual(sc["ranked_candidates"], ["cand-b", "cand-a"])


class TestReplayGate(unittest.TestCase):
    def test_verify_bug_strips_unproven_and_verify_fixed_locks_regression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            (repo / "buggy.py").write_text("FIXED = False\nassert FIXED, 'still broken'\n", encoding="utf-8")

            findings_path = root / "findings.json"
            findings_path.write_text(
                json.dumps(
                    {
                        "findings": [
                            {
                                "id": "F1",
                                "summary": "Real reproducible crash",
                                "repro_cmd": f"{sys.executable} buggy.py",
                                "seed": "seed-1",
                            },
                            {
                                "id": "F2",
                                "summary": "Duplicate of F1 should be deduped",
                                "repro_cmd": f"{sys.executable} buggy.py",
                                "seed": "seed-1",
                            },
                            {
                                "id": "F3",
                                "summary": "Hallucinated bug that exits 0",
                                "repro_cmd": f"{sys.executable} -c \"print('fine')\"",
                                "seed": "seed-2",
                            },
                            {
                                "id": "F4",
                                "summary": "Missing repro command",
                                "repro_cmd": "",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Strict verify-bug exits 1 because F3 and F4 were unproven
            strict = _run_script(
                "replay_gate.py",
                ["--findings", str(findings_path), "--repo", str(repo), "--mode", "verify-bug"],
            )
            self.assertEqual(strict.returncode, 1)
            strict_data = json.loads(strict.stdout)
            self.assertEqual(strict_data["proven_count"], 1)
            self.assertEqual(strict_data["stripped_count"], 2)

            # Filter-only writes proven-bugs.json and exits 0
            proven_path = root / "proven.json"
            filtered = _run_script(
                "replay_gate.py",
                [
                    "--findings",
                    str(findings_path),
                    "--repo",
                    str(repo),
                    "--mode",
                    "verify-bug",
                    "--filter-only",
                    "--out",
                    str(proven_path),
                ],
            )
            self.assertEqual(filtered.returncode, 0, filtered.stdout)
            self.assertEqual(len(json.loads(proven_path.read_text(encoding="utf-8"))["replay_seeds"]), 1)

            # Before patch: verify-fixed MUST fail
            still_broken = _run_script(
                "replay_gate.py",
                ["--findings", str(proven_path), "--repo", str(repo), "--mode", "verify-fixed"],
            )
            self.assertEqual(still_broken.returncode, 1)
            self.assertEqual(json.loads(still_broken.stdout)["still_failing_count"], 1)

            # Apply patch: verify-fixed MUST pass (100% seeds exit 0)
            (repo / "buggy.py").write_text("FIXED = True\nassert FIXED\n", encoding="utf-8")
            now_fixed = _run_script(
                "replay_gate.py",
                ["--findings", str(proven_path), "--repo", str(repo), "--mode", "verify-fixed"],
            )
            self.assertEqual(now_fixed.returncode, 0, now_fixed.stdout)
            fixed_data = json.loads(now_fixed.stdout)
            self.assertTrue(fixed_data["ok"])
            self.assertEqual(fixed_data["fixed_count"], 1)
            self.assertEqual(fixed_data["still_failing_count"], 0)

    def test_verify_bug_rejects_cmd_not_found_and_wrong_expected_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            findings_path = root / "findings.json"
            findings_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "CMD404",
                            "summary": "Nonexistent binary must not count as a proven bug",
                            "repro_cmd": "megaswarm_definitely_missing_binary_xyz_123",
                        },
                        {
                            "id": "WRONGEXIT",
                            "summary": "Exits 1 instead of expected 2",
                            "repro_cmd": f"{sys.executable} -c \"raise SystemExit(1)\"",
                            "expected_fail_exit": 2,
                        },
                    ]
                ),
                encoding="utf-8",
            )
            proc = _run_script(
                "replay_gate.py",
                ["--findings", str(findings_path), "--repo", str(repo), "--mode", "verify-bug"],
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["proven_count"], 0)
            self.assertEqual(data["stripped_count"], 2)
            verdicts = {item["id"]: item["verdict"] for item in data["stripped"]}
            self.assertEqual(verdicts["CMD404"], "UNPROVEN_CMD_NOT_FOUND")
            self.assertEqual(verdicts["WRONGEXIT"], "UNPROVEN_DID_NOT_FAIL")


class TestEdgeCasesAndEndToEnd(unittest.TestCase):
    def test_plan_manifest_edge_cases_and_cross_wave_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Same write_scope across DIFFERENT waves is allowed; path traversal & duplicate output_file rejected
            ok_spec = root / "cross_wave.json"
            ok_spec.write_text(
                json.dumps(
                    {
                        "mode": "coverage",
                        "environment": "cloud",
                        "base_sha": "abcdef1234",
                        "done_cmd": "pytest -q",
                        "workers": [
                            {"id": "w1", "wave": 1, "slice": "w1-auth", "write_scope": ["src/auth"]},
                            {"id": "w2", "wave": 2, "slice": "w2-auth", "write_scope": ["src/auth"]},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            ok_proc = _run_script("plan_manifest.py", ["--spec", str(ok_spec), "--dry-run"])
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stdout)

            bad_spec = root / "bad.json"
            bad_spec.write_text(
                json.dumps(
                    {
                        "mode": "coverage",
                        "environment": "cloud",
                        "base_sha": "abcdef1234",
                        "done_cmd": "pytest -q",
                        "workers": [
                            {"id": "ro-bad", "read_only": True, "slice": "a", "write_scope": ["src/a"], "output_file": "same.json"},
                            {"id": "trav", "slice": "b", "write_scope": ["../escape"], "output_file": "same.json"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            bad_proc = _run_script("plan_manifest.py", ["--spec", str(bad_spec), "--dry-run"])
            self.assertEqual(bad_proc.returncode, 1)
            errs = json.loads(bad_proc.stdout)["errors"]
            self.assertTrue(any("read_only=true" in e for e in errs))
            self.assertTrue(any("traverse outside repo root" in e for e in errs))
            self.assertTrue(any("overlapping output_file" in e for e in errs))

            missing_proc = _run_script("plan_manifest.py", ["--spec", str(root / "missing.json")])
            self.assertEqual(missing_proc.returncode, 2)

    def test_aggregate_rejects_failing_command_on_pass_and_handles_corrupt_json_and_first_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sha = "9988776655443322"
            spec_path = root / "spec.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "mode": "megacook",
                        "environment": "cloud",
                        "base_sha": sha,
                        "done_cmd": "pytest -q",
                        "selection_rule": "first_pass",
                        "workers": [
                            {"id": "fast-ok", "role": "builder", "worktree": "wt-1", "write_scope": ["src"]},
                            {"id": "slow-dropout", "role": "builder", "worktree": "wt-2", "write_scope": ["src"]},
                            {"id": "liar", "role": "verifier", "wave": 2, "read_only": True},
                            {"id": "corrupt", "role": "verifier", "wave": 2, "read_only": True},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            plan = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--state-root", str(root / ".ms")])
            self.assertEqual(plan.returncode, 0, plan.stdout)
            manifest = json.loads(plan.stdout)["manifest"]
            by_id = {w["id"]: Path(w["output_file"]) for w in manifest["workers"]}

            by_id["fast-ok"].write_text(
                json.dumps(
                    {
                        "worker_id": "fast-ok",
                        "status": "PASS",
                        "verified_sha": sha,
                        "commands_run": [{"cmd": "pytest -q", "exit_code": 0}],
                        "duration_sec": 12.0,
                    }
                ),
                encoding="utf-8",
            )
            by_id["liar"].write_text(
                json.dumps(
                    {
                        "worker_id": "liar",
                        "status": "PASS",
                        "verified_sha": sha,
                        "commands_run": [{"cmd": "pytest -q", "exit_code": 1}],
                    }
                ),
                encoding="utf-8",
            )
            by_id["corrupt"].write_text("{not valid json", encoding="utf-8")

            w1 = _run_script("aggregate.py", ["--manifest", manifest["manifest_path"], "--wave", "1", "--format", "json"])
            self.assertEqual(w1.returncode, 0, w1.stdout)
            w1_data = json.loads(w1.stdout)
            self.assertEqual(w1_data["winner"], "fast-ok")

            w2 = _run_script("aggregate.py", ["--manifest", manifest["manifest_path"], "--wave", "2", "--format", "json"])
            self.assertEqual(w2.returncode, 1)
            w2_rows = {r["worker_id"]: r for r in json.loads(w2.stdout)["workers"]}
            self.assertEqual(w2_rows["liar"]["compliance"], "DROPPED_NO_EVIDENCE")
            self.assertEqual(w2_rows["corrupt"]["compliance"], "CORRUPT_JSON")

    def test_full_four_gate_gauntlet_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            sha = _init_git_repo(repo)
            state_root = root / ".megaswarm"

            # Gate 1: preflight
            pf = _run_script(
                "preflight.py",
                [
                    "--repo",
                    str(repo),
                    "--done-cmd",
                    f"{sys.executable} -B -c \"import app; assert app.VALUE == 1\"",
                ],
            )
            self.assertEqual(pf.returncode, 0, pf.stdout)
            pinned_sha = json.loads(pf.stdout)["base_sha"]
            self.assertEqual(pinned_sha, sha)

            # Gate 2: plan gauntlet wave
            spec_path = root / "gauntlet.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "mode": "gauntlet",
                        "environment": "local",
                        "base_sha": pinned_sha,
                        "done_cmd": f"{sys.executable} -B -c \"import app; assert app.VALUE == 1\"",
                        "max_concurrent": 2,
                        "ramp_start": 1,
                        "workers": [
                            {"id": "rat-1", "role": "breaker", "read_only": True, "seed": "101"},
                            {"id": "rat-2", "role": "breaker", "read_only": True, "seed": "202"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            plan = _run_script("plan_manifest.py", ["--spec", str(spec_path), "--state-root", str(state_root)])
            self.assertEqual(plan.returncode, 0, plan.stdout)
            manifest = json.loads(plan.stdout)["manifest"]
            self.assertEqual(manifest["waves"][0]["batches"], [["rat-1"], ["rat-2"]])

            # Workers write findings (rat-1 finds real bug, rat-2 hallucinates one)
            by_id = {w["id"]: Path(w["output_file"]) for w in manifest["workers"]}
            by_id["rat-1"].write_text(
                json.dumps(
                    {
                        "worker_id": "rat-1",
                        "status": "ISSUES",
                        "verified_sha": pinned_sha,
                        "commands_run": [{"cmd": f"{sys.executable} -B -c \"import app; assert app.VALUE == 2\"", "exit_code": 1}],
                        "findings": [
                            {
                                "id": "BUG-1",
                                "severity": "high",
                                "summary": "VALUE should be 2",
                                "repro_cmd": f"{sys.executable} -B -c \"import app; assert app.VALUE == 2\"",
                                "seed": "101",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            by_id["rat-2"].write_text(
                json.dumps(
                    {
                        "worker_id": "rat-2",
                        "status": "ISSUES",
                        "verified_sha": pinned_sha,
                        "commands_run": [{"cmd": f"{sys.executable} -B -c \"import app; assert app.VALUE == 1\"", "exit_code": 0}],
                        "findings": [
                            {
                                "id": "FAKE-1",
                                "severity": "low",
                                "summary": "Fake bug",
                                "repro_cmd": f"{sys.executable} -B -c \"import app; assert app.VALUE == 1\"",
                                "seed": "202",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # Gate 3: aggregate captures both findings and flags ISSUES (exit 1)
            scorecard_path = root / "scorecard.json"
            agg = _run_script(
                "aggregate.py",
                ["--manifest", manifest["manifest_path"], "--out-json", str(scorecard_path)],
            )
            self.assertEqual(agg.returncode, 1)

            # Gate 4a: replay_gate strips FAKE-1, retains BUG-1
            proven_path = root / "proven.json"
            rg_bug = _run_script(
                "replay_gate.py",
                [
                    "--findings",
                    str(scorecard_path),
                    "--repo",
                    str(repo),
                    "--mode",
                    "verify-bug",
                    "--filter-only",
                    "--out",
                    str(proven_path),
                ],
            )
            self.assertEqual(rg_bug.returncode, 0, rg_bug.stdout)
            rg_data = json.loads(rg_bug.stdout)
            self.assertEqual([p["id"] for p in rg_data["proven"]], ["BUG-1"])
            self.assertEqual([s["id"] for s in rg_data["stripped"]], ["FAKE-1"])

            # Patch repo and verify Gate 4b passes 100%
            (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            rg_fix = _run_script(
                "replay_gate.py",
                ["--findings", str(proven_path), "--repo", str(repo), "--mode", "verify-fixed"],
            )
            self.assertEqual(rg_fix.returncode, 0, rg_fix.stdout)


if __name__ == "__main__":
    unittest.main()
