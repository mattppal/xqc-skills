import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL_ROOT = Path(__file__).resolve().parents[1]
BENCH_SCRIPT = SKILL_ROOT / "scripts" / "hillclimb_bench.py"


def run_bench(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BENCH_SCRIPT), *args],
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
    git("config", "user.email", "bench@example.com")
    git("config", "user.name", "Bench Tester")
    (repo / "README.txt").write_text("bench repo\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial commit")
    return git("rev-parse", "HEAD")


def make_report(
    samples: list[float],
    *,
    cmd: str = "python3 bench.py --cars 200",
    unit: str = "ms",
    direction: str = "lower",
    metric_regex: str | None = r"val=([0-9.]+)",
    max_spread: float = 0.15,
    head_sha: str = "abc1234",
) -> dict:
    return {
        "schema_version": 1,
        "kind": "measurement",
        "status": "OK",
        "max_spread": max_spread,
        "exceeds_max_spread": False,
        "limiter": "collision broadphase",
        "workload": {
            "cmd": cmd,
            "cwd": "/tmp",
            "metric_name": "downtown_frame",
            "metric_regex": metric_regex,
            "work_regex": None,
            "unit": unit,
            "direction": direction,
            "warmup": 2,
            "runs": len(samples),
            "measurement_mode": "repeated",
        },
        "stats": {},
        "samples": samples,
        "wall_ms_samples": samples,
        "work_counts": None,
        "git": {"in_git_repo": True, "head_sha": head_sha, "branch": "main", "dirty": False},
        "environment": {"timestamp_utc": "2026-12-12T00:00:00+00:00"},
        "warnings": [],
    }


def write_sequence_emitter(path: Path, values: list[float], work_values: list[int] | None = None) -> Path:
    """Write a tiny script that emits one value per invocation from a state file."""
    state_file = path.with_suffix(".state")
    script = f"""import sys
from pathlib import Path

values = {values!r}
works = {work_values!r}
state = Path({str(state_file)!r})
idx = int(state.read_text()) if state.exists() else 0
state.write_text(str(idx + 1))
val = values[min(idx, len(values) - 1)]
if works is not None:
    w = works[min(idx, len(works) - 1)]
    print(f"cars_simulated={{w}} metric={{val}}")
else:
    print(f"metric={{val}}")
"""
    path.write_text(script, encoding="utf-8")
    return state_file


class TestHillclimbMeasure(unittest.TestCase):
    def test_warmup_exclusion_stats_regex_and_git_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            expected_sha = init_git_repo(repo)
            emitter = repo / "emit.py"
            # First 2 calls are warmup outliers (999, 888) and must be discarded.
            state_file = write_sequence_emitter(
                emitter,
                [999.0, 888.0, 10.0, 10.5, 10.0, 9.5, 10.0],
                work_values=[200, 200, 200, 200, 200, 200, 200],
            )
            out_path = repo / "baseline.json"
            proc = run_bench(
                [
                    "measure",
                    "--cmd",
                    f"{sys.executable} {emitter}",
                    "--cwd",
                    str(repo),
                    "--warmup",
                    "2",
                    "--runs",
                    "5",
                    "--metric-regex",
                    r"metric=([0-9.]+)",
                    "--work-regex",
                    r"cars_simulated=([0-9]+)",
                    "--metric-name",
                    "frame_ms",
                    "--unit",
                    "ms",
                    "--direction",
                    "lower",
                    "--limiter",
                    "broadphase collision loop",
                    "--out",
                    str(out_path),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertEqual(int(state_file.read_text()), 7)

            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "OK")
            self.assertFalse(data["exceeds_max_spread"])
            self.assertEqual(data["samples"], [10.0, 10.5, 10.0, 9.5, 10.0])
            self.assertEqual(data["stats"]["count"], 5)
            self.assertEqual(data["stats"]["min"], 9.5)
            self.assertEqual(data["stats"]["max"], 10.5)
            self.assertEqual(data["stats"]["median"], 10.0)
            self.assertEqual(data["stats"]["q1"], 10.0)
            self.assertEqual(data["stats"]["q3"], 10.0)
            self.assertEqual(data["stats"]["iqr"], 0.0)
            self.assertEqual(data["stats"]["p95"], 10.4)
            self.assertEqual(data["stats"]["relative_spread"], 0.0)
            self.assertEqual(data["git"]["head_sha"], expected_sha)
            self.assertEqual(data["limiter"], "broadphase collision loop")
            self.assertEqual(data["work_counts"], [200.0] * 5)
            self.assertIn("timestamp_utc", data["environment"])
            self.assertIn("cpu_count", data["environment"])
            self.assertTrue(out_path.is_file())
            self.assertEqual(json.loads(out_path.read_text(encoding="utf-8"))["samples"], data["samples"])

    def test_wall_clock_timing_mode(self) -> None:
        proc = run_bench(
            [
                "measure",
                "--cmd",
                f"{sys.executable} -c \"sum(range(5000))\"",
                "--warmup",
                "1",
                "--runs",
                "3",
                "--max-spread",
                "10.0",
                "--json",
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["workload"]["metric_name"], "wall_time")
        self.assertEqual(data["workload"]["unit"], "ms")
        self.assertEqual(len(data["samples"]), 3)
        self.assertTrue(all(v > 0 for v in data["samples"]))

    def test_noisy_spread_fails_with_exit_1_and_warn_only_exits_0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            emitter = root / "noisy.py"
            write_sequence_emitter(emitter, [50.0, 75.0, 100.0, 125.0, 150.0])
            out_path = root / "noisy.json"

            proc = run_bench(
                [
                    "measure",
                    "--cmd",
                    f"{sys.executable} {emitter}",
                    "--warmup",
                    "0",
                    "--runs",
                    "5",
                    "--metric-regex",
                    r"metric=([0-9.]+)",
                    "--max-spread",
                    "0.15",
                    "--out",
                    str(out_path),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "NOISY")
            self.assertTrue(data["exceeds_max_spread"])
            self.assertAlmostEqual(data["stats"]["relative_spread"], 0.5)
            self.assertTrue(out_path.is_file())

            # Re-run with --warn-only: still reports NOISY, exits 0, warns on stderr.
            emitter.with_suffix(".state").unlink()
            proc_warn = run_bench(
                [
                    "measure",
                    "--cmd",
                    f"{sys.executable} {emitter}",
                    "--warmup",
                    "0",
                    "--runs",
                    "5",
                    "--metric-regex",
                    r"metric=([0-9.]+)",
                    "--max-spread",
                    "0.15",
                    "--warn-only",
                ]
            )
            self.assertEqual(proc_warn.returncode, 0, proc_warn.stderr + proc_warn.stdout)
            self.assertIn("NOISY", proc_warn.stdout)
            self.assertIn("warning:", proc_warn.stderr.lower())

    def test_low_n_rejected_without_override_and_allowed_with_flag(self) -> None:
        proc_reject = run_bench(
            [
                "measure",
                "--cmd",
                f"{sys.executable} -c \"print('v=10')\"",
                "--warmup",
                "0",
                "--runs",
                "2",
                "--metric-regex",
                r"v=([0-9.]+)",
            ]
        )
        self.assertEqual(proc_reject.returncode, 2)
        self.assertIn("--allow-low-n", proc_reject.stderr)

        proc_ok = run_bench(
            [
                "measure",
                "--cmd",
                f"{sys.executable} -c \"print('v=10')\"",
                "--warmup",
                "0",
                "--runs",
                "2",
                "--allow-low-n",
                "--metric-regex",
                r"v=([0-9.]+)",
                "--json",
            ]
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertEqual(json.loads(proc_ok.stdout)["stats"]["count"], 2)

    def test_invalid_inputs_and_failed_workloads_exit_2(self) -> None:
        # 1. Non-zero workload command exit
        proc_fail = run_bench(
            [
                "measure",
                "--cmd",
                f"{sys.executable} -c \"import sys; sys.exit(3)\"",
                "--warmup",
                "0",
                "--runs",
                "3",
            ]
        )
        self.assertEqual(proc_fail.returncode, 2)

        # 2. Missing metric regex match
        proc_nomatch = run_bench(
            [
                "measure",
                "--cmd",
                f"{sys.executable} -c \"print('nothing here')\"",
                "--warmup",
                "0",
                "--runs",
                "3",
                "--metric-regex",
                r"fps=([0-9.]+)",
            ]
        )
        self.assertEqual(proc_nomatch.returncode, 2)
        self.assertIn("did not match", proc_nomatch.stderr)

        # 3. Zero work count rejected (benchmark-checklist Q7)
        proc_zero_work = run_bench(
            [
                "measure",
                "--cmd",
                f"{sys.executable} -c \"print('cars=0 fps=999')\"",
                "--warmup",
                "0",
                "--runs",
                "3",
                "--metric-regex",
                r"fps=([0-9.]+)",
                "--work-regex",
                r"cars=([0-9]+)",
            ]
        )
        self.assertEqual(proc_zero_work.returncode, 2)
        self.assertIn("work did not happen", proc_zero_work.stderr)

        # 4. Invalid regex, negative warmup, zero runs, invalid cwd
        for bad_args in (
            ["measure", "--cmd", "true", "--runs", "3", "--metric-regex", "[unclosed"],
            ["measure", "--cmd", "true", "--runs", "3", "--warmup", "-1"],
            ["measure", "--cmd", "true", "--runs", "0", "--allow-low-n"],
            ["measure", "--cmd", "true", "--runs", "3", "--max-spread", "-0.1"],
            ["measure", "--cmd", "true", "--runs", "3", "--cwd", "/nonexistent/path/xyz"],
        ):
            proc = run_bench(bad_args)
            self.assertEqual(proc.returncode, 2, f"Expected exit 2 for {bad_args}, got {proc.returncode}")


class TestHillclimbCompare(unittest.TestCase):
    def _write_pair(self, tmp: Path, base: dict, cand: dict) -> tuple[Path, Path]:
        b_path = tmp / "baseline.json"
        c_path = tmp / "candidate.json"
        b_path.write_text(json.dumps(base), encoding="utf-8")
        c_path.write_text(json.dumps(cand), encoding="utf-8")
        return b_path, c_path

    def test_real_improvement_lower_and_higher_with_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Lower is better (latency ms)
            b_path, c_path = self._write_pair(
                root,
                make_report([100.0, 101.0, 102.0, 103.0, 104.0], unit="ms", direction="lower"),
                make_report([60.0, 61.0, 62.0, 63.0, 64.0], unit="ms", direction="lower"),
            )
            proc = run_bench(
                [
                    "compare",
                    "--baseline",
                    str(b_path),
                    "--candidate",
                    str(c_path),
                    "--min-improvement-pct",
                    "20",
                    "--target",
                    "65",
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            res = json.loads(proc.stdout)
            self.assertEqual(res["verdict"], "IMPROVED")
            self.assertTrue(res["gate_passed"])
            self.assertTrue(res["comparison"]["target_met"])
            self.assertFalse(res["comparison"]["iqr_overlaps"])
            self.assertGreater(res["comparison"]["improvement_pct"], 35.0)

            # Higher is better (FPS): 60 -> 125 fps meets --target 120
            b_fps, c_fps = self._write_pair(
                root,
                make_report([58.0, 59.0, 60.0, 61.0, 62.0], unit="fps", direction="higher"),
                make_report([123.0, 124.0, 125.0, 126.0, 127.0], unit="fps", direction="higher"),
            )
            proc_fps = run_bench(
                [
                    "compare",
                    "--baseline",
                    str(b_fps),
                    "--candidate",
                    str(c_fps),
                    "--target",
                    "120",
                    "--json",
                ]
            )
            self.assertEqual(proc_fps.returncode, 0, proc_fps.stderr + proc_fps.stdout)
            res_fps = json.loads(proc_fps.stdout)
            self.assertEqual(res_fps["verdict"], "IMPROVED")
            self.assertTrue(res_fps["comparison"]["target_met"])

            # Improved (60 -> 95 fps) but target 120 not yet reached -> exit 1
            _, c_mid = self._write_pair(
                root,
                make_report([58.0, 59.0, 60.0, 61.0, 62.0], unit="fps", direction="higher"),
                make_report([93.0, 94.0, 95.0, 96.0, 97.0], unit="fps", direction="higher"),
            )
            proc_mid = run_bench(
                [
                    "compare",
                    "--baseline",
                    str(b_fps),
                    "--candidate",
                    str(c_mid),
                    "--target",
                    "120",
                    "--json",
                ]
            )
            self.assertEqual(proc_mid.returncode, 1)
            res_mid = json.loads(proc_mid.stdout)
            self.assertEqual(res_mid["verdict"], "IMPROVED")
            self.assertFalse(res_mid["comparison"]["target_met"])
            self.assertFalse(res_mid["gate_passed"])

    def test_noisy_overlapping_iqr_and_high_spread_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Low spread (4%), but IQRs overlap ([98, 102] vs [96, 100]) -> NOISY
            b_path, c_path = self._write_pair(
                root,
                make_report([96.0, 98.0, 100.0, 102.0, 104.0], unit="ms", direction="lower"),
                make_report([94.0, 96.0, 98.0, 100.0, 102.0], unit="ms", direction="lower"),
            )
            proc = run_bench(
                ["compare", "--baseline", str(b_path), "--candidate", str(c_path), "--json"]
            )
            self.assertEqual(proc.returncode, 1)
            res = json.loads(proc.stdout)
            self.assertEqual(res["verdict"], "NOISY")
            self.assertTrue(res["comparison"]["iqr_overlaps"])
            self.assertFalse(res["gate_passed"])

            # High relative spread on candidate (> 15%) -> NOISY even if medians differ
            b_hi, c_hi = self._write_pair(
                root,
                make_report([100.0, 100.0, 100.0, 100.0, 100.0], unit="ms", direction="lower"),
                make_report([40.0, 60.0, 80.0, 90.0, 95.0], unit="ms", direction="lower"),
            )
            proc_hi = run_bench(
                ["compare", "--baseline", str(b_hi), "--candidate", str(c_hi), "--json"]
            )
            self.assertEqual(proc_hi.returncode, 1)
            res_hi = json.loads(proc_hi.stdout)
            self.assertEqual(res_hi["verdict"], "NOISY")
            self.assertTrue(res_hi["comparison"]["side_spread_noisy"])

    def test_regression_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            b_path, c_path = self._write_pair(
                root,
                make_report([40.0, 41.0, 42.0, 43.0, 44.0], unit="ms", direction="lower"),
                make_report([55.0, 56.0, 57.0, 58.0, 59.0], unit="ms", direction="lower"),
            )
            proc = run_bench(
                ["compare", "--baseline", str(b_path), "--candidate", str(c_path), "--json"]
            )
            self.assertEqual(proc.returncode, 1)
            res = json.loads(proc.stdout)
            self.assertEqual(res["verdict"], "REGRESSED")
            self.assertFalse(res["gate_passed"])
            self.assertLess(res["comparison"]["improvement_pct"], 0.0)

    def test_unchanged_and_hold_mode_for_subtraction_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            b_path, c_path = self._write_pair(
                root,
                make_report([124.0, 125.0, 125.0, 125.0, 126.0], unit="fps", direction="higher"),
                make_report([124.0, 125.0, 125.0, 125.0, 126.0], unit="fps", direction="higher"),
            )
            # Climb mode: UNCHANGED exits 1
            proc_climb = run_bench(
                ["compare", "--baseline", str(b_path), "--candidate", str(c_path), "--json"]
            )
            self.assertEqual(proc_climb.returncode, 1)
            self.assertEqual(json.loads(proc_climb.stdout)["verdict"], "UNCHANGED")

            # Subtraction / hold mode: UNCHANGED holding >= 120 fps exits 0
            proc_hold = run_bench(
                [
                    "compare",
                    "--baseline",
                    str(b_path),
                    "--candidate",
                    str(c_path),
                    "--target",
                    "120",
                    "--hold",
                    "--json",
                ]
            )
            self.assertEqual(proc_hold.returncode, 0, proc_hold.stderr + proc_hold.stdout)
            res_hold = json.loads(proc_hold.stdout)
            self.assertEqual(res_hold["verdict"], "UNCHANGED")
            self.assertTrue(res_hold["gate_passed"])
            self.assertTrue(res_hold["comparison"]["target_met"])

            # Sub-threshold improvement (< --min-improvement-pct) -> UNCHANGED
            b_sub, c_sub = self._write_pair(
                root,
                make_report([100.0, 100.0, 100.0, 100.0, 100.0], unit="ms", direction="lower"),
                make_report([97.0, 97.0, 97.0, 97.0, 97.0], unit="ms", direction="lower"),
            )
            proc_sub = run_bench(
                [
                    "compare",
                    "--baseline",
                    str(b_sub),
                    "--candidate",
                    str(c_sub),
                    "--min-improvement-pct",
                    "10",
                    "--json",
                ]
            )
            self.assertEqual(proc_sub.returncode, 1)
            res_sub = json.loads(proc_sub.stdout)
            self.assertEqual(res_sub["verdict"], "UNCHANGED")
            self.assertFalse(res_sub["comparison"]["min_improvement_met"])

    def test_mismatched_workloads_and_invalid_compare_inputs_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Command mismatch
            b1, c1 = self._write_pair(
                root,
                make_report([100.0] * 5, cmd="python3 bench.py --cars 200"),
                make_report([50.0] * 5, cmd="python3 bench.py --cars 10"),
            )
            p1 = run_bench(["compare", "--baseline", str(b1), "--candidate", str(c1)])
            self.assertEqual(p1.returncode, 2)
            self.assertIn("workload command mismatch", p1.stderr)

            # Unit mismatch
            b2, c2 = self._write_pair(
                root,
                make_report([100.0] * 5, unit="ms"),
                make_report([50.0] * 5, unit="s"),
            )
            p2 = run_bench(["compare", "--baseline", str(b2), "--candidate", str(c2)])
            self.assertEqual(p2.returncode, 2)
            self.assertIn("metric unit mismatch", p2.stderr)

            # Direction mismatch
            b3, c3 = self._write_pair(
                root,
                make_report([100.0] * 5, direction="lower"),
                make_report([50.0] * 5, direction="higher"),
            )
            p3 = run_bench(["compare", "--baseline", str(b3), "--candidate", str(c3)])
            self.assertEqual(p3.returncode, 2)
            self.assertIn("metric direction mismatch", p3.stderr)

            # Missing file & corrupt JSON
            p4 = run_bench(["compare", "--baseline", str(root / "nope.json"), "--candidate", str(c1)])
            self.assertEqual(p4.returncode, 2)

            bad = root / "corrupt.json"
            bad.write_text("{not valid json", encoding="utf-8")
            p5 = run_bench(["compare", "--baseline", str(bad), "--candidate", str(c1)])
            self.assertEqual(p5.returncode, 2)


class TestHillclimbInterleave(unittest.TestCase):
    def test_interleave_alternates_order_discards_warmups_and_verifies_win(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = root / "order.log"
            helper = root / "side.py"
            helper.write_text(
                f"""import sys
from pathlib import Path

side = sys.argv[1]
val = sys.argv[2]
with Path({str(trace)!r}).open("a", encoding="utf-8") as f:
    f.write(side + "\\n")
print(f"cars=200 fps={{val}}")
""",
                encoding="utf-8",
            )
            b_out = root / "base.json"
            c_out = root / "cand.json"
            cmp_out = root / "cmp.json"

            proc = run_bench(
                [
                    "interleave",
                    "--baseline-cmd",
                    f"{sys.executable} {helper} A 60",
                    "--candidate-cmd",
                    f"{sys.executable} {helper} B 125",
                    "--warmup",
                    "1",
                    "--runs",
                    "4",
                    "--metric-regex",
                    r"fps=([0-9.]+)",
                    "--work-regex",
                    r"cars=([0-9]+)",
                    "--unit",
                    "fps",
                    "--direction",
                    "higher",
                    "--target",
                    "120",
                    "--baseline-out",
                    str(b_out),
                    "--candidate-out",
                    str(c_out),
                    "--out",
                    str(cmp_out),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            res = json.loads(proc.stdout)
            self.assertEqual(res["verdict"], "IMPROVED")
            self.assertTrue(res["gate_passed"])
            self.assertTrue(res["comparison"]["target_met"])
            # Warmup pair (A, B), then alternating pairs (A, B), (B, A), (A, B), (B, A)
            order = trace.read_text(encoding="utf-8").splitlines()
            self.assertEqual(order, ["A", "B", "A", "B", "B", "A", "A", "B", "B", "A"])
            self.assertEqual(json.loads(b_out.read_text(encoding="utf-8"))["workload"]["measurement_mode"], "interleaved")
            self.assertTrue(c_out.is_file())
            self.assertTrue(cmp_out.is_file())


if __name__ == "__main__":
    unittest.main()
