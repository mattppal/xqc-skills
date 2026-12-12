import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL_ROOT = Path(__file__).resolve().parents[1]
RUNNER = SKILL_ROOT / "scripts" / "rat_runner.py"


def run_runner(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(RUNNER), *args],
        cwd=cwd or SKILL_ROOT,
        capture_output=True,
        text=True,
    )


def init_git_repo(repo: Path) -> str:
    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.email", "rat@example.com")
    git("config", "user.name", "Rat Tester")
    (repo / "README.txt").write_text("seed repo\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial")
    return git("rev-parse", "HEAD")


class TestRatRunnerFuzzAndCorpus(unittest.TestCase):
    def test_deterministic_fuzz_finds_crashes_dedupes_signatures_and_persists_seeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            head_sha = init_git_repo(repo)
            target = repo / "app.py"
            target.write_text(
                "import os, sys\n"
                "arg_seed = int(sys.argv[1])\n"
                "env_seed = int(os.environ['RAT_SEED'])\n"
                "assert arg_seed == env_seed, f'mismatch {arg_seed} != {env_seed}'\n"
                "if env_seed in (3, 7):\n"
                "    raise ValueError(f'loot dupe at 0x{env_seed:08x} tick {env_seed * 10} seed={env_seed}')\n"
                "if env_seed == 5:\n"
                "    sys.stderr.write(f'wall clip detected at tile {env_seed}\\n')\n"
                "    sys.exit(3)\n"
                "print(f'ok seed={env_seed}')\n",
                encoding="utf-8",
            )
            corpus = repo / ".rat-seeds"
            cmd = f"{sys.executable} {target} {{seed}}"

            proc = run_runner(
                [
                    "fuzz",
                    "--cmd",
                    cmd,
                    "--runs",
                    "8",
                    "--start-seed",
                    "1",
                    "--concurrency",
                    "3",
                    "--timeout",
                    "10",
                    "--corpus",
                    str(corpus),
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            report = json.loads(proc.stdout)
            self.assertFalse(report["ok"])
            self.assertEqual(report["runs"], 8)
            self.assertEqual(report["passed_count"], 5)
            self.assertEqual(report["failed_count"], 3)
            self.assertEqual(report["unique_signature_count"], 2)
            self.assertEqual(report["counts_by_class"]["crash"], 2)
            self.assertEqual(report["counts_by_class"]["nonzero_exit"], 1)
            self.assertEqual(report["git_head"], head_sha)

            # Seeds 3 and 7 share the exact same deduplicated signature.
            sigs = report["signatures"]
            self.assertEqual(sigs[0]["count"], 2)
            self.assertEqual(sigs[0]["seeds"], [3, 7])
            self.assertEqual(sigs[0]["failure_class"], "crash")
            self.assertEqual(sigs[1]["count"], 1)
            self.assertEqual(sigs[1]["seeds"], [5])
            self.assertEqual(sigs[1]["failure_class"], "nonzero_exit")

            # Persisted corpus files contain full metadata.
            for seed in (3, 5, 7):
                seed_file = corpus / f"{seed}.json"
                self.assertTrue(seed_file.is_file(), f"missing {seed_file}")
                data = json.loads(seed_file.read_text(encoding="utf-8"))
                self.assertEqual(data["schema_version"], 1)
                self.assertEqual(data["seed"], seed)
                self.assertEqual(data["command"], cmd)
                self.assertEqual(data["git_head"], head_sha)
                self.assertTrue(data["failure_signature"])
                self.assertTrue(data["stderr_excerpt"])

            # Passing seeds were not persisted.
            for seed in (1, 2, 4, 6, 8):
                self.assertFalse((corpus / f"{seed}.json").exists())

            seed3 = json.loads((corpus / "3.json").read_text(encoding="utf-8"))
            seed7 = json.loads((corpus / "7.json").read_text(encoding="utf-8"))
            seed5 = json.loads((corpus / "5.json").read_text(encoding="utf-8"))
            self.assertEqual(seed3["failure_signature"], seed7["failure_signature"])
            self.assertNotEqual(seed3["failure_signature"], seed5["failure_signature"])

    def test_fuzz_exits_zero_when_all_seeds_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            corpus = repo / ".rat-seeds"
            cmd = f"{sys.executable} -c \"import os; assert int(os.environ['RAT_SEED']) > 0\""
            proc = run_runner(
                [
                    "fuzz",
                    "--cmd",
                    cmd,
                    "--runs",
                    "5",
                    "--corpus",
                    str(corpus),
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["passed_count"], 5)
            self.assertEqual(report["failed_count"], 0)
            self.assertFalse(corpus.exists())

    def test_fuzz_timeout_handling_persists_timeout_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "slow.py"
            target.write_text(
                "import os, time\n"
                "if int(os.environ['RAT_SEED']) == 2:\n"
                "    time.sleep(3)\n",
                encoding="utf-8",
            )
            corpus = repo / ".rat-seeds"
            proc = run_runner(
                [
                    "fuzz",
                    "--cmd",
                    f"{sys.executable} {target}",
                    "--runs",
                    "3",
                    "--timeout",
                    "0.25",
                    "--concurrency",
                    "2",
                    "--corpus",
                    str(corpus),
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            report = json.loads(proc.stdout)
            self.assertEqual(report["passed_count"], 2)
            self.assertEqual(report["failed_count"], 1)
            self.assertEqual(report["counts_by_class"]["timeout"], 1)

            seed2 = json.loads((corpus / "2.json").read_text(encoding="utf-8"))
            self.assertEqual(seed2["failure_class"], "timeout")
            self.assertIsNone(seed2["exit_code"])
            self.assertIn("timeout", seed2["stderr_excerpt"].lower())

    def test_fuzz_respects_bounded_concurrency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            tracker = repo / "concurrency.json"
            lock_file = repo / "concurrency.lock"
            tracker.write_text(json.dumps({"active": 0, "peak": 0, "total": 0}), encoding="utf-8")

            target = repo / "worker.py"
            target.write_text(
                "import fcntl, json, sys, time\n"
                "from pathlib import Path\n"
                f"tracker = Path({str(tracker)!r})\n"
                f"lock_path = Path({str(lock_file)!r})\n"
                "def update(delta):\n"
                "    with lock_path.open('a+') as lf:\n"
                "        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)\n"
                "        data = json.loads(tracker.read_text())\n"
                "        data['active'] += delta\n"
                "        if delta > 0:\n"
                "            data['total'] += 1\n"
                "            data['peak'] = max(data['peak'], data['active'])\n"
                "        tracker.write_text(json.dumps(data))\n"
                "        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)\n"
                "update(1)\n"
                "time.sleep(0.08)\n"
                "update(-1)\n",
                encoding="utf-8",
            )

            proc = run_runner(
                [
                    "fuzz",
                    "--cmd",
                    f"{sys.executable} {target}",
                    "--runs",
                    "8",
                    "--concurrency",
                    "2",
                    "--timeout",
                    "10",
                    "--corpus",
                    str(repo / ".rat-seeds"),
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            stats = json.loads(tracker.read_text(encoding="utf-8"))
            self.assertEqual(stats["total"], 8)
            self.assertEqual(stats["active"], 0)
            self.assertLessEqual(stats["peak"], 2)


class TestRatRunnerReplayAndPromote(unittest.TestCase):
    def test_replay_fails_before_fix_and_passes_after_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "game.py"
            target.write_text(
                "import os, sys\n"
                "seed = int(os.environ['RAT_SEED'])\n"
                "if seed in (2, 4):\n"
                "    sys.stderr.write(f'AssertionError: negative hp for seed {seed}\\n')\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            corpus = repo / ".rat-seeds"
            cmd = f"{sys.executable} {target}"

            fuzz_proc = run_runner(
                ["fuzz", "--cmd", cmd, "--runs", "5", "--corpus", str(corpus), "--cwd", str(repo)]
            )
            self.assertEqual(fuzz_proc.returncode, 1)

            # Before fix: replay fails cleanly with FAIL=2.
            before = run_runner(
                ["replay", "--corpus", str(corpus), "--attempts", "2", "--cwd", str(repo), "--json"]
            )
            self.assertEqual(before.returncode, 1, before.stderr + before.stdout)
            before_data = json.loads(before.stdout)
            self.assertFalse(before_data["ok"])
            self.assertEqual(before_data["pass_count"], 0)
            self.assertEqual(before_data["fail_count"], 2)
            self.assertEqual(before_data["flaky_count"], 0)

            # Patch target so all seeds pass.
            target.write_text("import os\n_ = int(os.environ['RAT_SEED'])\n", encoding="utf-8")

            after = run_runner(
                ["replay", "--corpus", str(corpus), "--attempts", "2", "--cwd", str(repo), "--json"]
            )
            self.assertEqual(after.returncode, 0, after.stderr + after.stdout)
            after_data = json.loads(after.stdout)
            self.assertTrue(after_data["ok"])
            self.assertEqual(after_data["pass_count"], 2)
            self.assertEqual(after_data["fail_count"], 0)
            self.assertEqual(after_data["flaky_count"], 0)

    def test_replay_detects_flaky_seeds_and_corrupt_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            counter = repo / "calls.txt"
            target = repo / "flaky.py"
            target.write_text(
                "import sys\n"
                "from pathlib import Path\n"
                f"p = Path({str(counter)!r})\n"
                "n = int(p.read_text()) if p.exists() else 0\n"
                "p.write_text(str(n + 1))\n"
                "if n % 2 == 0:\n"
                "    sys.stderr.write('intermittent crash\\n')\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            corpus = repo / ".rat-seeds"
            corpus.mkdir()
            (corpus / "11.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "seed": 11,
                    "command": f"{sys.executable} {target}",
                    "failure_class": "nonzero_exit",
                    "failure_signature": "deadbeef1234",
                    "timeout_sec": 10.0,
                }),
                encoding="utf-8",
            )
            # Corrupt seed file must never be silently skipped.
            (corpus / "999.json").write_text("{not-valid-json", encoding="utf-8")

            proc = run_runner(
                ["replay", "--corpus", str(corpus), "--attempts", "2", "--cwd", str(repo), "--json"]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["total_seeds"], 2)
            self.assertEqual(data["pass_count"], 0)
            self.assertEqual(data["flaky_count"], 1)
            self.assertEqual(data["fail_count"], 1)
            self.assertEqual(data["corrupt_count"], 1)

    def test_promote_verifies_repro_and_generates_runnable_unittest_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "engine.py"
            target.write_text(
                "import os, sys\n"
                "seed = int(os.environ['RAT_SEED'])\n"
                "if seed == 4:\n"
                "    raise RuntimeError('softlock in boss room')\n",
                encoding="utf-8",
            )
            corpus = repo / ".rat-seeds"
            out_test = repo / "test_rat_regressions.py"
            manifest = corpus / "manifest.json"
            cmd = f"{sys.executable} {target}"

            fuzz_proc = run_runner(
                ["fuzz", "--cmd", cmd, "--runs", "5", "--corpus", str(corpus), "--cwd", str(repo)]
            )
            self.assertEqual(fuzz_proc.returncode, 1)

            # Promote in repro mode verifies 2/2 failures and generates unittest + manifest.
            prom = run_runner(
                [
                    "promote",
                    "--corpus",
                    str(corpus),
                    "--mode",
                    "repro",
                    "--repro-runs",
                    "2",
                    "--out",
                    str(out_test),
                    "--manifest",
                    str(manifest),
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(prom.returncode, 0, prom.stderr + prom.stdout)
            prom_data = json.loads(prom.stdout)
            self.assertTrue(prom_data["ok"])
            self.assertEqual(prom_data["promoted_seeds"], [4])
            self.assertTrue(out_test.is_file())
            self.assertTrue(manifest.is_file())

            # Generated unittest FAILS on buggy code.
            ut_fail = subprocess.run(
                [sys.executable, "-m", "unittest", str(out_test)],
                cwd=repo,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(ut_fail.returncode, 0)
            self.assertIn("Replay seed 4", ut_fail.stderr)

            # Fix the bug: generated unittest now PASSES.
            target.write_text("import os\n_ = int(os.environ['RAT_SEED'])\n", encoding="utf-8")
            ut_pass = subprocess.run(
                [sys.executable, "-m", "unittest", str(out_test)],
                cwd=repo,
                capture_output=True,
                text=True,
            )
            self.assertEqual(ut_pass.returncode, 0, ut_pass.stderr + ut_pass.stdout)

            # Re-promoting in fixed mode updates manifest idempotently without duplicating seed 4.
            prom_fixed = run_runner(
                [
                    "promote",
                    "--corpus",
                    str(corpus),
                    "--mode",
                    "fixed",
                    "--manifest",
                    str(manifest),
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(prom_fixed.returncode, 0, prom_fixed.stderr + prom_fixed.stdout)
            manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(manifest_data["count"], 1)
            self.assertEqual(manifest_data["seeds"][0]["seed"], 4)
            self.assertEqual(manifest_data["seeds"][0]["verified_mode"], "fixed")

            # Replay coexists cleanly with .rat-seeds/manifest.json and reports clean text summary.
            replay_text = run_runner(
                ["replay", "--corpus", str(corpus), "--attempts", "2", "--cwd", str(repo)]
            )
            self.assertEqual(replay_text.returncode, 0, replay_text.stderr + replay_text.stdout)
            self.assertIn("PASS=1 | FAIL=0 | FLAKY=0", replay_text.stdout)

            # Re-running promote in repro mode after fix MUST reject seed 4 (0/2 failures).
            prom_rej = run_runner(
                [
                    "promote",
                    "--corpus",
                    str(corpus),
                    "--mode",
                    "repro",
                    "--cwd",
                    str(repo),
                    "--json",
                ]
            )
            self.assertEqual(prom_rej.returncode, 1)
            rej_data = json.loads(prom_rej.stdout)
            self.assertEqual(rej_data["rejected_count"], 1)

    def test_promote_integrity_mode_rejects_missing_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            corpus = repo / ".rat-seeds"
            corpus.mkdir()
            (corpus / "9.json").write_text(
                json.dumps({"seed": 9, "command": f"{sys.executable} -c 'pass'", "failure_class": "crash"}),
                encoding="utf-8",
            )
            proc = run_runner(["promote", "--corpus", str(corpus), "--mode", "integrity", "--json"])
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["rejected_count"], 1)
            self.assertIn("failure_signature", data["rejected"][0]["reason"])


class TestRatRunnerInvalidCliInputs(unittest.TestCase):
    def test_invalid_arguments_return_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            empty_corpus = repo / "empty"
            empty_corpus.mkdir()
            missing_dir = repo / "does-not-exist"

            cases = [
                ["fuzz", "--cmd", "true", "--runs", "5"],
                ["fuzz", "--cmd", ":", "--runs", "5"],
                ["fuzz", "--cmd", f"{sys.executable} -c 'pass'", "--runs", "0"],
                ["fuzz", "--cmd", f"{sys.executable} -c 'pass'", "--runs", "5", "--concurrency", "0"],
                ["fuzz", "--cmd", f"{sys.executable} -c 'pass'", "--runs", "5", "--timeout", "0"],
                ["fuzz", "--cmd", f"{sys.executable} -c 'pass'", "--runs", "5", "--timeout", "nan"],
                ["fuzz", "--cmd", f"{sys.executable} -c 'pass'", "--runs", "5", "--cwd", str(missing_dir)],
                ["replay", "--corpus", str(missing_dir)],
                ["replay", "--corpus", str(empty_corpus)],
                ["replay", "--corpus", str(empty_corpus), "--attempts", "0"],
                ["promote", "--corpus", str(missing_dir)],
                ["promote", "--corpus", str(empty_corpus), "--seed", "42"],
                ["promote", "--corpus", str(empty_corpus), "--repro-runs", "0"],
            ]
            for args in cases:
                proc = run_runner(args)
                self.assertEqual(
                    proc.returncode,
                    2,
                    f"expected exit 2 for {args!r}, got {proc.returncode}: {proc.stderr} {proc.stdout}",
                )

    def test_replay_allow_empty_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_corpus = Path(tmp) / "empty"
            empty_corpus.mkdir()
            proc = run_runner(["replay", "--corpus", str(empty_corpus), "--allow-empty", "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["total_seeds"], 0)


if __name__ == "__main__":
    unittest.main()
