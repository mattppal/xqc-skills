#!/usr/bin/env python3
"""Behavior tests for skills/gameboy-slider/scripts/verify_receipt.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
SCRIPT_PATH = SCRIPT_DIR / "verify_receipt.py"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import verify_receipt  # noqa: E402


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}")
    return proc


def _init_repo(root: Path, files: dict[str, str] | None = None) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test Runner")

    default_files = {
        "app.py": textwrap.dedent(
            """\
            import json
            import pathlib
            import sys

            muted = "--mute" in sys.argv
            boop = "--boop" in sys.argv
            out_dir = pathlib.Path("out")
            out_dir.mkdir(exist_ok=True)
            state = {"muted": muted, "volume": 0 if muted else 80, "boop_count": 1 if boop else 0}
            (out_dir / "audio_state.json").write_text(json.dumps(state), encoding="utf-8")
            print(f"muted={str(muted).lower()} volume={state['volume']}")
            if not muted:
                print("NOTIFICATION_PLAYED")
            if boop:
                print("BOOP")
            """
        ),
    }
    if files:
        default_files.update(files)

    for rel, content in default_files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    return repo


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestProxyClassifier(unittest.TestCase):
    def test_classifies_compile_lint_and_stat_commands_as_proxy(self) -> None:
        proxy_cmds = [
            "tsc --noEmit",
            "npx --yes tsc --noEmit",
            "mypy src/",
            "ruff check . && mypy src/",
            "python3 -m py_compile app.py",
            "python3 -m compileall -q .",
            "eslint src/",
            "biome check .",
            "cargo check",
            "cargo clippy -- -D warnings",
            "go vet ./...",
            "npm run lint",
            "pnpm run typecheck && pnpm run lint",
            "test -f dist/app.js",
            "stat app.py",
            "git status",
        ]
        for cmd in proxy_cmds:
            with self.subTest(cmd=cmd):
                self.assertEqual(verify_receipt.classify_command_kind(cmd), "proxy")

    def test_classifies_real_execution_and_tests_as_runtime(self) -> None:
        runtime_cmds = [
            "python3 app.py --mute",
            "pytest -q",
            "python3 -m unittest discover",
            "cargo test",
            "go test ./...",
            "npm test",
            "pnpm run verify",
            "mypy src/ && pytest -q",
            "python3 -c \"print('muted=true')\"",
        ]
        for cmd in runtime_cmds:
            with self.subTest(cmd=cmd):
                self.assertEqual(verify_receipt.classify_command_kind(cmd), "runtime")


class TestHappyPaths(unittest.TestCase):
    def test_config_run_and_check_happy_path_with_artifacts_and_spread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            cfg = {
                "version": 1,
                "require_runtime": True,
                "checks": [
                    {
                        "name": "volume-mute-runtime",
                        "kind": "runtime",
                        "cmd": f"{sys.executable} app.py --mute",
                        "runs": 3,
                        "expect_exit": 0,
                        "expect_stdout_contains": ["muted=true"],
                        "expect_stdout_not_contains": ["NOTIFICATION_PLAYED", "BOOP"],
                        "expect_stdout_regex": [r"volume=0\b"],
                        "expect_stderr_not_contains": ["Traceback"],
                        "artifacts": [
                            {
                                "path": "out/audio_state.json",
                                "must_exist": True,
                                "non_empty": True,
                                "contains": ['"muted": true'],
                                "not_contains": ['"boop_count": 1'],
                                "regex": [r'"volume":\s*0'],
                                "json_equals": {"muted": True, "volume": 0, "boop_count": 0},
                            }
                        ],
                    }
                ],
            }
            (repo / ".verify.json").write_text(json.dumps(cfg), encoding="utf-8")
            _git(repo, "add", ".verify.json")
            _git(repo, "commit", "-m", "add verify config")

            receipt_path = repo / ".verify-receipt.json"
            run_proc = _run_cli("run", "--repo", str(repo), "--require-clean", "--json")
            self.assertEqual(run_proc.returncode, 0, run_proc.stderr or run_proc.stdout)
            receipt = json.loads(run_proc.stdout)
            self.assertTrue(receipt["passed"])
            self.assertFalse(receipt["proxy_only"])
            self.assertFalse(receipt["git"]["dirty"])
            self.assertEqual(receipt["summary"]["runtime_checks_passed"], 1)

            chk = receipt["checks"][0]
            self.assertEqual(chk["runs"], 3)
            self.assertEqual(chk["runs_completed"], 3)
            self.assertEqual(len(chk["durations_ms"]), 3)
            stats = chk["duration_stats_ms"]
            self.assertLessEqual(stats["min"], stats["median"])
            self.assertLessEqual(stats["median"], stats["max"])
            self.assertTrue(receipt_path.is_file())
            self.assertTrue(chk["artifacts"][0]["sha256"])

            check_proc = _run_cli("check", "--repo", str(repo), "--json")
            self.assertEqual(check_proc.returncode, 0, check_proc.stderr or check_proc.stdout)
            report = json.loads(check_proc.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["verdict"], "VALID")
            self.assertEqual(report["runtime_checks_passed"], 1)

    def test_cli_mode_without_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"
            run_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --mute",
                "--expect-stdout",
                "muted=true",
                "--forbid-stdout",
                "BOOP",
                "--expect-artifact",
                "out/audio_state.json",
                "--artifact-non-empty",
                "--runs",
                "2",
                "--require-runtime",
                "--out",
                str(receipt_path),
            )
            self.assertEqual(run_proc.returncode, 0, run_proc.stderr or run_proc.stdout)
            self.assertIn("Verification Receipt: PASS", run_proc.stdout)

            check_proc = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
            )
            self.assertEqual(check_proc.returncode, 0, check_proc.stderr or check_proc.stdout)
            self.assertIn("Receipt Check: VALID", check_proc.stdout)


class TestStaleAndDirtyRejections(unittest.TestCase):
    def test_check_rejects_stale_sha_after_new_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"
            run_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --mute",
                "--expect-stdout",
                "muted=true",
                "--out",
                str(receipt_path),
            )
            self.assertEqual(run_proc.returncode, 0, run_proc.stderr)

            (repo / "README.txt").write_text("new commit\n", encoding="utf-8")
            _git(repo, "add", "README.txt")
            _git(repo, "commit", "-m", "move HEAD forward")

            check_proc = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(check_proc.returncode, 1)
            report = json.loads(check_proc.stdout)
            codes = {f["code"] for f in report["failures"]}
            self.assertIn("stale_sha", codes)

    def test_rejects_dirty_worktree_on_run_require_clean_and_on_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"

            # Modify tracked file without committing
            (repo / "app.py").write_text(
                (repo / "app.py").read_text(encoding="utf-8") + "# uncommitted\n",
                encoding="utf-8",
            )

            # run --require-clean rejects dirty tree
            strict_run = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --mute",
                "--require-clean",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(strict_run.returncode, 1)
            strict_receipt = json.loads(strict_run.stdout)
            self.assertEqual(strict_receipt["violations"][0]["code"], "dirty_worktree")

            # run without --require-clean succeeds but records dirty=true
            dirty_run = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --mute",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(dirty_run.returncode, 0)
            self.assertTrue(json.loads(dirty_run.stdout)["git"]["dirty"])

            # default check rejects dirty receipt and dirty worktree
            check_default = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(check_default.returncode, 1)
            codes = {f["code"] for f in json.loads(check_default.stdout)["failures"]}
            self.assertIn("dirty_receipt", codes)
            self.assertIn("dirty_worktree", codes)

            # check --allow-dirty passes when dirty state matches identically
            check_allow = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--allow-dirty",
                "--json",
            )
            self.assertEqual(check_allow.returncode, 0)

            # Mutating working tree again fails even under --allow-dirty (dirty_mismatch)
            (repo / "app.py").write_text(
                (repo / "app.py").read_text(encoding="utf-8") + "# another edit\n",
                encoding="utf-8",
            )
            check_mismatch = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--allow-dirty",
                "--json",
            )
            self.assertEqual(check_mismatch.returncode, 1)
            mismatch_codes = {f["code"] for f in json.loads(check_mismatch.stdout)["failures"]}
            self.assertIn("dirty_mismatch", mismatch_codes)

    def test_clean_run_followed_by_untracked_or_tracked_edit_fails_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"
            run_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --mute",
                "--expect-artifact",
                "out/audio_state.json",
                "--out",
                str(receipt_path),
            )
            self.assertEqual(run_proc.returncode, 0)

            (repo / "rogue_untracked.py").write_text("print('sneaky')\n", encoding="utf-8")
            check_proc = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(check_proc.returncode, 1)
            codes = {f["code"] for f in json.loads(check_proc.stdout)["failures"]}
            self.assertIn("dirty_worktree", codes)


class TestProxyOnlyRejections(unittest.TestCase):
    def test_rejects_proxy_only_selection_when_runtime_check_is_registered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            cfg = {
                "version": 1,
                "checks": [
                    {"name": "syntax-proxy", "cmd": f"{sys.executable} -m py_compile app.py"},
                    {"name": "runtime-mute", "cmd": f"{sys.executable} app.py --mute", "expect_stdout_contains": ["muted=true"]},
                ],
            }
            cfg_path = Path(tmp) / ".verify.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            receipt_path = Path(tmp) / "receipt.json"

            # Selecting only the proxy check must be rejected because runtime-mute is registered
            run_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--config",
                str(cfg_path),
                "--only",
                "syntax-proxy",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(run_proc.returncode, 1)
            receipt = json.loads(run_proc.stdout)
            self.assertFalse(receipt["passed"])
            self.assertTrue(receipt["proxy_only"])
            self.assertEqual(receipt["violations"][0]["code"], "proxy_only_rejected")

            # Running all checks (proxy + runtime) passes
            full_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--config",
                str(cfg_path),
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(full_proc.returncode, 0)
            self.assertFalse(json.loads(full_proc.stdout)["proxy_only"])

    def test_rejects_cli_proxy_with_require_runtime_and_on_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"

            # With --require-runtime, run fails immediately
            strict_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} -m py_compile app.py",
                "--require-runtime",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(strict_proc.returncode, 1)
            self.assertEqual(json.loads(strict_proc.stdout)["violations"][0]["code"], "proxy_only_rejected")

            # Even without --require-runtime, check rejects the proxy-only receipt
            loose_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} -m py_compile app.py",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(loose_proc.returncode, 0)
            self.assertTrue(json.loads(loose_proc.stdout)["proxy_only"])

            check_proc = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(check_proc.returncode, 1)
            codes = {f["code"] for f in json.loads(check_proc.stdout)["failures"]}
            self.assertIn("proxy_only", codes)

    def test_rejects_proxy_disguised_as_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"
            proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} -m py_compile app.py",
                "--kind",
                "runtime",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            receipt = json.loads(proc.stdout)
            self.assertFalse(receipt["passed"])
            self.assertEqual(receipt["checks"][0]["kind"], "proxy")


class TestAssertionAndArtifactFailures(unittest.TestCase):
    def test_detects_forbidden_notification_and_boop_regression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"
            proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --boop",
                "--expect-stdout",
                "muted=true",
                "--forbid-stdout",
                "NOTIFICATION_PLAYED",
                "--forbid-stdout",
                "BOOP",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            receipt = json.loads(proc.stdout)
            self.assertFalse(receipt["passed"])
            self.assertGreaterEqual(len(receipt["checks"][0]["failures"]), 3)

            check_proc = _run_cli("check", "--repo", str(repo), "--receipt", str(receipt_path), "--json")
            self.assertEqual(check_proc.returncode, 1)
            codes = {f["code"] for f in json.loads(check_proc.stdout)["failures"]}
            self.assertIn("failed_receipt", codes)
            self.assertIn("failed_check", codes)

    def test_detects_exit_code_mismatch_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"

            bad_exit = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} -c \"import sys; sys.exit(7)\"",
                "--expect-exit",
                "0",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(bad_exit.returncode, 1)
            self.assertEqual(json.loads(bad_exit.stdout)["checks"][0]["exit_code"], 7)

            timed_out = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} -c \"import time; time.sleep(2)\"",
                "--timeout",
                "0.1",
                "--out",
                str(receipt_path),
                "--json",
            )
            self.assertEqual(timed_out.returncode, 1)
            self.assertTrue(json.loads(timed_out.stdout)["checks"][0]["timed_out"])

    def test_check_rejects_missing_or_modified_artifact_and_expired_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            receipt_path = Path(tmp) / "receipt.json"
            run_proc = _run_cli(
                "run",
                "--repo",
                str(repo),
                "--cmd",
                f"{sys.executable} app.py --mute",
                "--expect-artifact",
                "out/audio_state.json",
                "--out",
                str(receipt_path),
            )
            self.assertEqual(run_proc.returncode, 0)

            # Mutate artifact after run
            art = repo / "out" / "audio_state.json"
            art.write_text('{"muted": false, "volume": 100}', encoding="utf-8")
            mod_proc = _run_cli("check", "--repo", str(repo), "--receipt", str(receipt_path), "--json")
            self.assertEqual(mod_proc.returncode, 1)
            self.assertIn("artifact_modified", {f["code"] for f in json.loads(mod_proc.stdout)["failures"]})

            # Delete artifact after run
            art.unlink()
            del_proc = _run_cli("check", "--repo", str(repo), "--receipt", str(receipt_path), "--json")
            self.assertEqual(del_proc.returncode, 1)
            self.assertIn("missing_artifact", {f["code"] for f in json.loads(del_proc.stdout)["failures"]})

            # Re-run clean, then backdate receipt timestamp to test --max-age-sec
            self.assertEqual(
                _run_cli(
                    "run",
                    "--repo",
                    str(repo),
                    "--cmd",
                    f"{sys.executable} app.py --mute",
                    "--expect-artifact",
                    "out/audio_state.json",
                    "--out",
                    str(receipt_path),
                ).returncode,
                0,
            )
            data = json.loads(receipt_path.read_text(encoding="utf-8"))
            data["created_at_utc"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            receipt_path.write_text(json.dumps(data), encoding="utf-8")

            exp_proc = _run_cli(
                "check",
                "--repo",
                str(repo),
                "--receipt",
                str(receipt_path),
                "--max-age-sec",
                "60",
                "--json",
            )
            self.assertEqual(exp_proc.returncode, 1)
            self.assertIn("receipt_expired", {f["code"] for f in json.loads(exp_proc.stdout)["failures"]})


class TestBadInputsExitCode2(unittest.TestCase):
    def test_bad_inputs_exit_code_2_with_no_quiet_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            non_git = tmp_path / "not-a-repo"
            non_git.mkdir()

            empty_git = tmp_path / "empty-git"
            empty_git.mkdir()
            _git(empty_git, "init", "-b", "main")

            repo = _init_repo(tmp_path)

            bad_json = tmp_path / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")

            bad_regex_cfg = tmp_path / "bad-regex.json"
            bad_regex_cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "checks": [
                            {
                                "name": "broken",
                                "cmd": f"{sys.executable} app.py --mute",
                                "expect_stdout_regex": ["[unclosed"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            noop_cfg = tmp_path / "noop.json"
            noop_cfg.write_text(
                json.dumps({"version": 1, "checks": [{"name": "noop", "cmd": "true"}]}),
                encoding="utf-8",
            )

            good_cfg = tmp_path / "good.json"
            good_cfg.write_text(
                json.dumps(
                    {"version": 1, "checks": [{"name": "ok", "cmd": f"{sys.executable} app.py --mute"}]}
                ),
                encoding="utf-8",
            )

            bad_receipt = tmp_path / "bad-receipt.json"
            bad_receipt.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")

            cases: list[tuple[str, list[str]]] = [
                ("non-git dir", ["run", "--repo", str(non_git), "--cmd", "echo hi"]),
                ("git repo without commits", ["run", "--repo", str(empty_git), "--cmd", "echo hi"]),
                ("missing default config", ["run", "--repo", str(repo)]),
                ("missing explicit config", ["run", "--repo", str(repo), "--config", str(tmp_path / "nope.json")]),
                ("malformed json config", ["run", "--repo", str(repo), "--config", str(bad_json)]),
                ("invalid regex in config", ["run", "--repo", str(repo), "--config", str(bad_regex_cfg)]),
                ("noop command in config", ["run", "--repo", str(repo), "--config", str(noop_cfg)]),
                ("noop command on cli", ["run", "--repo", str(repo), "--cmd", "exit 0"]),
                ("both config and cmd", ["run", "--repo", str(repo), "--config", str(good_cfg), "--cmd", "echo hi"]),
                ("cmd-only flag with config", ["run", "--repo", str(repo), "--config", str(good_cfg), "--expect-stdout", "ok"]),
                ("unknown --only check", ["run", "--repo", str(repo), "--config", str(good_cfg), "--only", "missing"]),
                ("invalid runs", ["run", "--repo", str(repo), "--cmd", "echo hi", "--runs", "0"]),
                ("invalid timeout", ["run", "--repo", str(repo), "--cmd", "echo hi", "--timeout", "-1"]),
                ("check missing receipt", ["check", "--repo", str(repo), "--receipt", str(tmp_path / "missing.json")]),
                ("check malformed receipt", ["check", "--repo", str(repo), "--receipt", str(bad_json)]),
                ("check unsupported schema", ["check", "--repo", str(repo), "--receipt", str(bad_receipt)]),
                ("check invalid max-age", ["check", "--repo", str(repo), "--receipt", str(bad_receipt), "--max-age-sec", "0"]),
            ]

            for label, argv in cases:
                with self.subTest(case=label):
                    proc = _run_cli(*argv)
                    self.assertEqual(proc.returncode, 2, f"{label}: stderr={proc.stderr!r} stdout={proc.stdout!r}")


if __name__ == "__main__":
    unittest.main()
