#!/usr/bin/env python3
"""Behavior tests for skills/do-the-git-thing/scripts/checkpoint_guard.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPT_PATH = SKILL_DIR / "scripts" / "checkpoint_guard.py"


def load_module():
    spec = importlib.util.spec_from_file_location("checkpoint_guard", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test Engineer")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")
    git(path, "config", "core.fsmonitor", "false")
    (path / "README.md").write_text("# Demo\n\nInitial state.\n", encoding="utf-8")
    (path / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-m", "initial commit")
    return git(path, "rev-parse", "HEAD").stdout.strip()


class TestPreflight(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="git-thing-preflight-"))
        self.repo = self.tmp / "repo"
        self.initial_sha = init_repo(self.repo)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_clean_repo_passes_and_reports_head_branch_worktree(self) -> None:
        proc = run_cli("preflight", "--repo", str(self.repo), "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], "CLEAN")
        self.assertEqual(data["branch"], "main")
        self.assertEqual(data["head_sha"], self.initial_sha)
        self.assertFalse(data["is_dirty"])
        self.assertEqual(data["dirty_files"], [])
        self.assertEqual(data["untracked_files"], [])
        self.assertEqual(len(data["worktrees"]), 1)
        self.assertFalse(data["worktrees"][0]["stale"])

    def test_dirty_tracked_and_untracked_fail_without_allow_dirty(self) -> None:
        (self.repo / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (self.repo / "scratch.txt").write_text("temp notes\n", encoding="utf-8")

        proc = run_cli("preflight", "--repo", str(self.repo), "--json")
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertTrue(data["is_dirty"])
        self.assertIn("app.py", data["dirty_files"])
        self.assertIn("scratch.txt", data["untracked_files"])

        allowed = run_cli("preflight", "--repo", str(self.repo), "--allow-dirty", "--json")
        self.assertEqual(allowed.returncode, 0, allowed.stderr + allowed.stdout)
        allowed_data = json.loads(allowed.stdout)
        self.assertTrue(allowed_data["ok"])
        self.assertEqual(allowed_data["status"], "DIRTY_ALLOWED")
        self.assertTrue(allowed_data["is_dirty"])

    def test_stale_worktree_detected_when_base_advances(self) -> None:
        wt_dir = self.tmp / "wt-worker-a"
        git(self.repo, "worktree", "add", "-b", "worker-a", str(wt_dir), "main")

        # Fresh worktree at base passes preflight.
        fresh = run_cli("preflight", "--repo", str(self.repo), "--base", "main", "--json")
        self.assertEqual(fresh.returncode, 0, fresh.stderr + fresh.stdout)
        self.assertEqual(json.loads(fresh.stdout)["stale_worktrees"], [])

        # Advance main by one commit so wt-worker-a falls behind.
        (self.repo / "README.md").write_text("# Demo\n\nMain moved forward.\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-m", "advance main")

        stale = run_cli("preflight", "--repo", str(self.repo), "--base", "main", "--json")
        self.assertEqual(stale.returncode, 1)
        data = json.loads(stale.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(len(data["stale_worktrees"]), 1)
        self.assertEqual(data["stale_worktrees"][0]["branch"], "worker-a")
        self.assertEqual(data["stale_worktrees"][0]["behind_base"], 1)

        # Running preflight from inside the stale worktree itself also catches it.
        from_wt = run_cli("preflight", "--repo", str(wt_dir), "--json")
        self.assertEqual(from_wt.returncode, 1)
        self.assertEqual(len(json.loads(from_wt.stdout)["stale_worktrees"]), 1)

    def test_shared_uncommitted_edits_across_worktrees_fail(self) -> None:
        wt_dir = self.tmp / "wt-worker-b"
        git(self.repo, "worktree", "add", "-b", "worker-b", str(wt_dir), "main")

        # Both main and worker-b modify app.py without committing.
        (self.repo / "app.py").write_text("def greet():\n    return 'main edit'\n", encoding="utf-8")
        (wt_dir / "app.py").write_text("def greet():\n    return 'worker edit'\n", encoding="utf-8")

        # Even with --allow-dirty, shared uncommitted edits across worktrees must fail.
        proc = run_cli("preflight", "--repo", str(self.repo), "--allow-dirty", "--json")
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertIn("app.py", data["shared_uncommitted_edits"])
        self.assertEqual(len(data["shared_uncommitted_edits"]["app.py"]), 2)

    def test_worktree_ahead_of_base_is_not_stale(self) -> None:
        wt_dir = self.tmp / "wt-ahead"
        git(self.repo, "worktree", "add", "-b", "worker-ahead", str(wt_dir), "main")
        (wt_dir / "feature.py").write_text("VALUE = 42\n", encoding="utf-8")
        git(wt_dir, "add", "feature.py")
        git(wt_dir, "commit", "-m", "worker feature")

        proc = run_cli("preflight", "--repo", str(self.repo), "--base", "main", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["stale_worktrees"], [])
        wt_entry = next(w for w in data["worktrees"] if w["branch"] == "worker-ahead")
        self.assertEqual(wt_entry["ahead_base"], 1)
        self.assertEqual(wt_entry["behind_base"], 0)
        self.assertFalse(wt_entry["stale"])


class TestCheckpoint(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="git-thing-ckpt-"))
        self.repo = self.tmp / "repo"
        self.initial_sha = init_repo(self.repo)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_atomic_checkpoint_creates_commit_and_tag(self) -> None:
        (self.repo / "cars.py").write_text("CARS = ['sedan', 'coupe', 'truck']\n", encoding="utf-8")

        proc = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "wave-1",
            "--message",
            "three cars verified",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertNotEqual(data["checkpoint_sha"], self.initial_sha)
        self.assertEqual(data["checkpoint_sha"], git(self.repo, "rev-parse", "HEAD").stdout.strip())
        self.assertTrue(data["tag"].startswith("checkpoint/wave-1-"))
        self.assertEqual(
            git(self.repo, "rev-parse", data["tag"]).stdout.strip(),
            data["checkpoint_sha"],
        )
        self.assertIn("cars.py", data["files_committed"])
        self.assertEqual(data["rollback_cmd"], f"git reset --hard {data['checkpoint_sha']}")

        # Working tree is clean after atomic checkpoint.
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")

    def test_refuses_empty_commit_when_clean(self) -> None:
        proc = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "noop",
            "--json",
        )
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.initial_sha)

    def test_refuses_zero_byte_and_whitespace_empty_files(self) -> None:
        (self.repo / "empty.py").write_text("", encoding="utf-8")
        (self.repo / "spaces.txt").write_text("   \n\t\n", encoding="utf-8")

        proc = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--message",
            "should fail",
            "--json",
        )
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(sorted(data["empty_files"]), ["empty.py", "spaces.txt"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.initial_sha)
        # Ensure nothing was staged when refused.
        self.assertEqual(git(self.repo, "diff", "--cached", "--name-only").stdout.strip(), "")

    def test_refuses_conflict_markers_before_committing(self) -> None:
        (self.repo / "app.py").write_text(
            "def greet():\n"
            "<<<<<<< HEAD\n"
            "    return 'main'\n"
            "=======\n"
            "    return 'worker'\n"
            ">>>>>>> worker-a\n",
            encoding="utf-8",
        )

        proc = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "bad-merge",
            "--json",
        )
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertIn("app.py", data["conflict_marker_files"])
        self.assertIn(2, data["conflict_marker_files"]["app.py"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.initial_sha)
        self.assertEqual(git(self.repo, "diff", "--cached", "--name-only").stdout.strip(), "")

    def test_allows_setext_markdown_heading_without_conflict_markers(self) -> None:
        (self.repo / "NOTES.md").write_text("Section Title\n=======\n\nBody text.\n", encoding="utf-8")

        proc = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "docs",
            "--no-tag",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertIsNone(data["tag"])

    def test_refuses_duplicate_explicit_tag_without_creating_commit(self) -> None:
        (self.repo / "a.txt").write_text("first\n", encoding="utf-8")
        first = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "first",
            "--tag",
            "v-snap-1",
            "--json",
        )
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        first_sha = json.loads(first.stdout)["checkpoint_sha"]

        (self.repo / "b.txt").write_text("second\n", encoding="utf-8")
        dup = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "second",
            "--tag",
            "v-snap-1",
            "--json",
        )
        self.assertEqual(dup.returncode, 1)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), first_sha)

    def test_paths_checkpoints_only_selected_slice(self) -> None:
        (self.repo / "slice.py").write_text("SLICE = 1\n", encoding="utf-8")
        (self.repo / "unrelated.py").write_text("UNRELATED = 2\n", encoding="utf-8")

        proc = run_cli(
            "checkpoint",
            "--repo",
            str(self.repo),
            "--label",
            "slice-only",
            "--paths",
            "slice.py",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["files_committed"], ["slice.py"])
        self.assertIn("unrelated.py", git(self.repo, "status", "--porcelain").stdout)


class TestConflictCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="git-thing-conflict-"))
        self.repo = self.tmp / "repo"
        self.initial_sha = init_repo(self.repo)

        # Create three worker branches off main.
        git(self.repo, "checkout", "-b", "worker-cars")
        (self.repo / "cars.py").write_text("CARS = 3\n", encoding="utf-8")
        git(self.repo, "add", "cars.py")
        git(self.repo, "commit", "-m", "add cars")

        git(self.repo, "checkout", "main")
        git(self.repo, "checkout", "-b", "worker-biomes")
        (self.repo / "biomes.py").write_text("BIOMES = ['forest', 'desert']\n", encoding="utf-8")
        git(self.repo, "add", "biomes.py")
        git(self.repo, "commit", "-m", "add biomes")

        git(self.repo, "checkout", "main")
        git(self.repo, "checkout", "-b", "worker-overlap-a")
        (self.repo / "app.py").write_text("def greet():\n    return 'from worker A'\n", encoding="utf-8")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-m", "worker A edits app.py")

        git(self.repo, "checkout", "main")
        git(self.repo, "checkout", "-b", "worker-overlap-b")
        (self.repo / "app.py").write_text("def greet():\n    return 'from worker B'\n", encoding="utf-8")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-m", "worker B edits app.py")

        git(self.repo, "checkout", "main")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_disjoint_branches_pass_without_mutating_working_tree(self) -> None:
        # Leave an uncommitted local edit to prove conflict-check never touches working tree.
        (self.repo / "local_draft.txt").write_text("do not touch\n", encoding="utf-8")
        before_status = git(self.repo, "status", "--porcelain").stdout
        before_head = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        proc = run_cli(
            "conflict-check",
            "--repo",
            str(self.repo),
            "--base",
            "main",
            "worker-cars",
            "worker-biomes",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], "CLEAN")
        self.assertEqual(data["conflicting_files"], [])
        self.assertEqual(data["pairs_checked"], 3)

        # Working tree and HEAD are completely untouched.
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, before_status)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), before_head)
        self.assertEqual((self.repo / "local_draft.txt").read_text(encoding="utf-8"), "do not touch\n")

    def test_overlapping_worker_branches_detected_non_destructively(self) -> None:
        (self.repo / "app.py").write_text("def greet():\n    return 'dirty local'\n", encoding="utf-8")
        before_app = (self.repo / "app.py").read_text(encoding="utf-8")
        before_status = git(self.repo, "status", "--porcelain").stdout
        before_head = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        proc = run_cli(
            "conflict-check",
            "--repo",
            str(self.repo),
            "--base",
            "main",
            "worker-overlap-a",
            "worker-overlap-b",
            "--json",
        )
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(data["status"], "CONFLICT")
        self.assertEqual(data["conflicting_files"], ["app.py"])

        # Pairwise check caught worker-overlap-a <-> worker-overlap-b conflict.
        conflicting = [p for p in data["pair_results"] if not p["clean"]]
        self.assertEqual(len(conflicting), 1)
        self.assertEqual({conflicting[0]["ref_a"], conflicting[0]["ref_b"]}, {"worker-overlap-a", "worker-overlap-b"})

        # Working tree, dirty file contents, and HEAD were NOT mutated!
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), before_app)
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, before_status)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), before_head)

        # Human-readable mode also prints the conflicting file path clearly.
        text_proc = run_cli(
            "conflict-check",
            "--repo",
            str(self.repo),
            "worker-overlap-a",
            "worker-overlap-b",
        )
        self.assertEqual(text_proc.returncode, 1)
        self.assertIn("CONFLICT-CHECK: CONFLICT", text_proc.stdout)
        self.assertIn("app.py", text_proc.stdout)

    def test_older_git_version_exits_2_cleanly_without_fallback(self) -> None:
        mod = load_module()
        with mock.patch.object(mod, "get_git_version", return_value=(2, 34, 1)):
            with self.assertRaises(mod.GuardUsageError) as ctx:
                mod.run_conflict_check(str(self.repo), ["worker-cars", "worker-biomes"])
            self.assertIn("2.38+", str(ctx.exception))


class TestBadInputsExitCode2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="git-thing-bad-"))
        self.non_git = self.tmp / "plain-dir"
        self.non_git.mkdir()
        self.repo = self.tmp / "repo"
        init_repo(self.repo)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_non_git_directory_exits_2_for_all_subcommands(self) -> None:
        for args in [
            ("preflight", "--repo", str(self.non_git)),
            ("checkpoint", "--repo", str(self.non_git), "--label", "x"),
            ("conflict-check", "--repo", str(self.non_git), "main", "dev"),
        ]:
            proc = run_cli(*args)
            self.assertEqual(proc.returncode, 2, f"Expected exit 2 for {args}, got {proc.returncode}")

    def test_missing_directory_exits_2(self) -> None:
        missing = self.tmp / "does-not-exist"
        proc = run_cli("preflight", "--repo", str(missing))
        self.assertEqual(proc.returncode, 2)

    def test_unborn_git_repo_exits_2(self) -> None:
        unborn = self.tmp / "unborn"
        unborn.mkdir()
        git(unborn, "init", "-b", "main")
        git(unborn, "config", "core.fsmonitor", "false")
        proc = run_cli("preflight", "--repo", str(unborn))
        self.assertEqual(proc.returncode, 2)

    def test_bad_cli_arguments_and_refs_exit_2(self) -> None:
        # Fewer than 2 refs on conflict-check
        p1 = run_cli("conflict-check", "--repo", str(self.repo), "main")
        self.assertEqual(p1.returncode, 2)

        # Invalid ref name on conflict-check
        p2 = run_cli("conflict-check", "--repo", str(self.repo), "main", "nonexistent-branch")
        self.assertEqual(p2.returncode, 2)

        # Invalid --base ref on preflight
        p3 = run_cli("preflight", "--repo", str(self.repo), "--base", "does-not-exist")
        self.assertEqual(p3.returncode, 2)

        # Missing both --label and --message on checkpoint
        p4 = run_cli("checkpoint", "--repo", str(self.repo))
        self.assertEqual(p4.returncode, 2)

        # Invalid git tag name on checkpoint
        p5 = run_cli("checkpoint", "--repo", str(self.repo), "--label", "ok", "--tag", "bad..tag")
        self.assertEqual(p5.returncode, 2)

        # Combining --tag with --no-tag
        p6 = run_cli("checkpoint", "--repo", str(self.repo), "--label", "ok", "--tag", "v1", "--no-tag")
        self.assertEqual(p6.returncode, 2)

        # Unknown flag
        p7 = run_cli("preflight", "--not-a-real-flag")
        self.assertEqual(p7.returncode, 2)


if __name__ == "__main__":
    unittest.main()
