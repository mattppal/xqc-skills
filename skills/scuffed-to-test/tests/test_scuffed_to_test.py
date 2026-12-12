import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL_ROOT = Path(__file__).resolve().parents[1]
REGRESSION_GATE = SKILL_ROOT / "scripts" / "regression_gate.py"


def run_gate(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REGRESSION_GATE), *args],
        cwd=str(cwd or SKILL_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )


def init_git_repo(repo: Path) -> None:
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test User")
    run_git(repo, "config", "commit.gpgsign", "false")
    run_git(repo, "config", "core.fsmonitor", "false")


def commit_all(repo: Path, message: str) -> str:
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", message)
    return run_git(repo, "rev-parse", "HEAD").stdout.strip()


def worktree_count(repo: Path) -> int:
    out = run_git(repo, "worktree", "list", "--porcelain").stdout
    return sum(1 for line in out.splitlines() if line.startswith("worktree "))


class TestProveSubcommand(unittest.TestCase):
    def _make_buggy_repo(self, repo: Path) -> str:
        init_git_repo(repo)
        (repo / "app").mkdir()
        (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
        # Bug: muted=True still plays notification sound AND boop (Game Boy Pocket regression).
        (repo / "app" / "notify.py").write_text(
            "def emit_sounds(muted: bool, push_boop: bool) -> list[str]:\n"
            "    sounds = ['notification']\n"
            "    if push_boop:\n"
            "        sounds.append('boop')\n"
            "    return sounds\n",
            encoding="utf-8",
        )
        return commit_all(repo, "baseline buggy notification emitter")

    def test_true_red_to_green_proof_and_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            base_sha = self._make_buggy_repo(repo)

            # Fix the bug and add a property-style behavioral regression test.
            (repo / "app" / "notify.py").write_text(
                "def emit_sounds(muted: bool, push_boop: bool) -> list[str]:\n"
                "    if muted:\n"
                "        return ['boop'] if push_boop else []\n"
                "    sounds = ['notification']\n"
                "    if push_boop:\n"
                "        sounds.append('boop')\n"
                "    return sounds\n",
                encoding="utf-8",
            )
            (repo / "tests").mkdir()
            (repo / "tests" / "test_notify.py").write_text(
                "import unittest\n"
                "from app.notify import emit_sounds\n\n"
                "class TestNotifyInvariant(unittest.TestCase):\n"
                "    def test_muted_never_emits_notification(self) -> None:\n"
                "        for push_boop in (False, True):\n"
                "            sounds = emit_sounds(muted=True, push_boop=push_boop)\n"
                "            self.assertNotIn('notification', sounds)\n"
                "            expected = ['boop'] if push_boop else []\n"
                "            self.assertEqual(sounds, expected)\n",
                encoding="utf-8",
            )
            head_sha = commit_all(repo, "fix muted notifications with property regression test")

            receipt_path = root / "receipts" / "proof.json"
            proc = run_gate(
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    f"{sys.executable} -m unittest tests/test_notify.py",
                    "--test-paths",
                    "tests/test_notify.py",
                    "--out",
                    str(receipt_path),
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "PROVEN")
            self.assertTrue(data["ok"])
            self.assertEqual(data["base_sha"], base_sha)
            self.assertEqual(data["head_sha"], head_sha)
            self.assertEqual(data["overlaid_files"], ["tests/test_notify.py"])
            self.assertEqual(data["base_run"]["status"], "FAILED_AS_EXPECTED")
            self.assertNotEqual(data["base_run"]["exit_code"], 0)
            self.assertEqual(data["head_run"]["status"], "PASSED")
            self.assertEqual(data["head_run"]["exit_code"], 0)

            self.assertTrue(receipt_path.is_file())
            written = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(written, data)
            self.assertEqual(worktree_count(repo), 1)

    def test_rejects_tautological_test_that_passes_on_buggy_base(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = self._make_buggy_repo(repo)

            # Fix production code, but write a theater test that never observes the bug.
            (repo / "app" / "notify.py").write_text(
                "def emit_sounds(muted: bool, push_boop: bool) -> list[str]:\n"
                "    return [] if muted else ['notification']\n",
                encoding="utf-8",
            )
            (repo / "tests").mkdir()
            (repo / "tests" / "test_theater.py").write_text(
                "import unittest\n"
                "from app.notify import emit_sounds\n\n"
                "class TestTheater(unittest.TestCase):\n"
                "    def test_returns_a_list(self) -> None:\n"
                "        self.assertIsInstance(emit_sounds(muted=True, push_boop=False), list)\n",
                encoding="utf-8",
            )
            head_sha = commit_all(repo, "fix with tautological test")

            proc = run_gate(
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    f"{sys.executable} -m unittest tests/test_theater.py",
                    "--test-paths",
                    "tests/test_theater.py",
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "REJECTED_TAUTOLOGICAL")
            self.assertFalse(data["ok"])
            self.assertEqual(data["base_run"]["status"], "PASSED_UNEXPECTEDLY")
            self.assertEqual(data["base_run"]["exit_code"], 0)
            self.assertEqual(data["head_run"]["status"], "PASSED")
            self.assertEqual(worktree_count(repo), 1)

    def test_rejects_test_still_failing_on_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = self._make_buggy_repo(repo)

            # Leave the bug unfixed while adding the regression test.
            (repo / "tests").mkdir()
            (repo / "tests" / "test_notify.py").write_text(
                "import unittest\n"
                "from app.notify import emit_sounds\n\n"
                "class TestNotify(unittest.TestCase):\n"
                "    def test_muted_silent(self) -> None:\n"
                "        self.assertEqual(emit_sounds(muted=True, push_boop=False), [])\n",
                encoding="utf-8",
            )
            head_sha = commit_all(repo, "add regression test without actually fixing bug")

            proc = run_gate(
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    f"{sys.executable} -m unittest tests/test_notify.py",
                    "--test-paths",
                    "tests/test_notify.py",
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "REJECTED_STILL_FAILING")
            self.assertFalse(data["ok"])
            self.assertEqual(data["base_run"]["status"], "FAILED_AS_EXPECTED")
            self.assertEqual(data["head_run"]["status"], "FAILED")
            self.assertEqual(worktree_count(repo), 1)

    def test_rejects_inverted_test_and_missing_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = self._make_buggy_repo(repo)

            # Break behavior on head so test passes on base and fails on head.
            (repo / "app" / "notify.py").write_text(
                "def emit_sounds(muted: bool, push_boop: bool) -> list[str]:\n"
                "    return []\n",
                encoding="utf-8",
            )
            (repo / "tests").mkdir()
            (repo / "tests" / "test_inverted.py").write_text(
                "import unittest\n"
                "from app.notify import emit_sounds\n\n"
                "class TestInverted(unittest.TestCase):\n"
                "    def test_old_behavior(self) -> None:\n"
                "        self.assertIn('notification', emit_sounds(muted=True, push_boop=False))\n",
                encoding="utf-8",
            )
            head_sha = commit_all(repo, "inverted commit")

            inverted = run_gate(
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    f"{sys.executable} -m unittest tests/test_inverted.py",
                    "--test-paths",
                    "tests/test_inverted.py",
                    "--json",
                ]
            )
            self.assertEqual(inverted.returncode, 1)
            self.assertEqual(json.loads(inverted.stdout)["verdict"], "REJECTED_INVERTED")

            missing_cmd = run_gate(
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "nonexistent_test_runner_xyz_98765",
                    "--test-paths",
                    "tests/test_inverted.py",
                    "--json",
                ]
            )
            self.assertEqual(missing_cmd.returncode, 1)
            cmd_data = json.loads(missing_cmd.stdout)
            self.assertEqual(cmd_data["verdict"], "REJECTED_CMD_ERROR")
            self.assertEqual(cmd_data["base_run"]["status"], "CMD_NOT_FOUND")
            self.assertEqual(worktree_count(repo), 1)

    def test_directory_in_test_paths_expands_and_proves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = self._make_buggy_repo(repo)

            (repo / "app" / "notify.py").write_text(
                "def emit_sounds(muted: bool, push_boop: bool) -> list[str]:\n"
                "    return ([] if muted else ['notification']) + (['boop'] if push_boop else [])\n",
                encoding="utf-8",
            )
            (repo / "tests" / "regression").mkdir(parents=True)
            (repo / "tests" / "regression" / "test_mute.py").write_text(
                "import unittest\n"
                "from app.notify import emit_sounds\n\n"
                "class TestMute(unittest.TestCase):\n"
                "    def test_mute_blocks_notification(self) -> None:\n"
                "        self.assertEqual(emit_sounds(True, True), ['boop'])\n",
                encoding="utf-8",
            )
            head_sha = commit_all(repo, "fix with nested test directory")

            proc = run_gate(
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    f"{sys.executable} -m unittest discover -s tests/regression",
                    "--test-paths",
                    "tests/regression",
                    "--json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "PROVEN")
            self.assertEqual(data["overlaid_files"], ["tests/regression/test_mute.py"])
            self.assertEqual(worktree_count(repo), 1)

    def test_bad_inputs_exit_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            non_git = root / "plain"
            non_git.mkdir()

            repo = root / "repo"
            repo.mkdir()
            base_sha = self._make_buggy_repo(repo)
            (repo / "tests").mkdir()
            (repo / "tests" / "test_ok.py").write_text("import unittest\n", encoding="utf-8")
            head_sha = commit_all(repo, "add test")

            bad_cases = [
                # Non-existent repo
                [
                    "prove",
                    "--repo",
                    str(root / "does-not-exist"),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "pytest",
                    "--test-paths",
                    "tests/test_ok.py",
                ],
                # Non-git directory
                [
                    "prove",
                    "--repo",
                    str(non_git),
                    "--base-ref",
                    "HEAD~1",
                    "--head-ref",
                    "HEAD",
                    "--test-cmd",
                    "pytest",
                    "--test-paths",
                    "tests/test_ok.py",
                ],
                # Unknown base ref
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    "nonexistent-ref-xyz",
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "pytest",
                    "--test-paths",
                    "tests/test_ok.py",
                ],
                # Identical base and head
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    head_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "pytest",
                    "--test-paths",
                    "tests/test_ok.py",
                ],
                # Missing test path at head
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "pytest",
                    "--test-paths",
                    "tests/no_such_test.py",
                ],
                # Path traversal outside repo
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "pytest",
                    "--test-paths",
                    "../plain/file.py",
                ],
                # No-op command
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    "true",
                    "--test-paths",
                    "tests/test_ok.py",
                ],
                # Non-positive timeout
                [
                    "prove",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_sha,
                    "--test-cmd",
                    f"{sys.executable} -m unittest",
                    "--test-paths",
                    "tests/test_ok.py",
                    "--timeout",
                    "0",
                ],
            ]

            for argv in bad_cases:
                with self.subTest(argv=argv):
                    proc = run_gate(argv)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertEqual(worktree_count(repo), 1)


class TestAuditPrSubcommand(unittest.TestCase):
    def _init_base_repo(self, repo: Path) -> str:
        init_git_repo(repo)
        (repo / "src").mkdir()
        (repo / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_one(self): pass\n",
            encoding="utf-8",
        )
        (repo / "AGENTS.md").write_text(
            "# Repo\n\n- Keep changes small.\n- Old obsolete rule.\n",
            encoding="utf-8",
        )
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        return commit_all(repo, "initial commit")

    def test_flags_prose_only_fixes_in_agents_skill_and_rules(self) -> None:
        prose_targets = [
            ("AGENTS.md", "# Repo\n\n- Never break notifications again.\n"),
            (".cursor/rules/no-bugs.mdc", "---\nalwaysApply: true\n---\n- Never emit sound when muted.\n"),
            ("skills/demo/SKILL.md", "---\nname: demo\ndescription: demo\n---\n- Always mute boop.\n"),
        ]
        for rel_path, content in prose_targets:
            with self.subTest(rel_path=rel_path):
                with tempfile.TemporaryDirectory() as tmp:
                    repo = Path(tmp) / "repo"
                    repo.mkdir()
                    base_sha = self._init_base_repo(repo)

                    target = repo / rel_path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                    head_sha = commit_all(repo, f"prose fix in {rel_path}")

                    proc = run_gate(
                        [
                            "audit-pr",
                            "--repo",
                            str(repo),
                            "--base-ref",
                            base_sha,
                            "--head-ref",
                            head_sha,
                            "--json",
                        ]
                    )
                    self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
                    data = json.loads(proc.stdout)
                    self.assertEqual(data["verdict"], "PROSE_ONLY_FIX")
                    self.assertFalse(data["ok"])
                    self.assertIn(rel_path, data["findings"][0]["files"])

    def test_flags_code_fix_without_test_or_with_only_deleted_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = self._init_base_repo(repo)

            (repo / "src" / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
            head_code_only = commit_all(repo, "fix add without test")

            proc1 = run_gate(
                [
                    "audit-pr",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_code_only,
                    "--json",
                ]
            )
            self.assertEqual(proc1.returncode, 1)
            self.assertEqual(json.loads(proc1.stdout)["verdict"], "CODE_WITHOUT_TEST")

            # Also add a prose rule AND delete the existing test file: still rejected!
            (repo / "AGENTS.md").write_text(
                "# Repo\n\n- Keep changes small.\n- Always cast inputs to int.\n",
                encoding="utf-8",
            )
            (repo / "tests" / "test_app.py").unlink()
            head_code_prose = commit_all(repo, "add prose rule and delete test")

            proc2 = run_gate(
                [
                    "audit-pr",
                    "--repo",
                    str(repo),
                    "--base-ref",
                    base_sha,
                    "--head-ref",
                    head_code_prose,
                    "--json",
                ]
            )
            self.assertEqual(proc2.returncode, 1)
            self.assertEqual(json.loads(proc2.stdout)["verdict"], "CODE_AND_PROSE_WITHOUT_TEST")

    def test_passes_code_paired_with_test_or_lint_and_pure_prose_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Case 1: Code fix paired with test update -> CLEAN.
            repo1 = root / "repo1"
            repo1.mkdir()
            base1 = self._init_base_repo(repo1)
            (repo1 / "src" / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
            (repo1 / "tests" / "test_app.py").write_text(
                "import unittest\nfrom src.app import add\n"
                "class T(unittest.TestCase):\n    def test_str(self): self.assertEqual(add('1', '2'), 3)\n",
                encoding="utf-8",
            )
            head1 = commit_all(repo1, "fix add with regression test")
            proc1 = run_gate(["audit-pr", "--repo", str(repo1), "--base-ref", base1, "--head-ref", head1, "--json"])
            self.assertEqual(proc1.returncode, 0, proc1.stdout + proc1.stderr)
            self.assertEqual(json.loads(proc1.stdout)["verdict"], "CLEAN")

            # Case 2: Code fix paired with lint config -> CLEAN.
            repo2 = root / "repo2"
            repo2.mkdir()
            base2 = self._init_base_repo(repo2)
            (repo2 / "src" / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
            (repo2 / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
            head2 = commit_all(repo2, "fix with ruff lint gate")
            proc2 = run_gate(["audit-pr", "--repo", str(repo2), "--base-ref", base2, "--head-ref", head2])
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
            self.assertIn("PR Structural Encoding Audit: CLEAN", proc2.stdout)

            # Case 3: Pure prose deletion in AGENTS.md -> CLEAN (Subtract Before You Add).
            repo3 = root / "repo3"
            repo3.mkdir()
            base3 = self._init_base_repo(repo3)
            (repo3 / "AGENTS.md").write_text("# Repo\n\n- Keep changes small.\n", encoding="utf-8")
            head3 = commit_all(repo3, "delete stale rule from AGENTS.md")
            proc3 = run_gate(["audit-pr", "--repo", str(repo3), "--base-ref", base3, "--head-ref", head3, "--json"])
            self.assertEqual(proc3.returncode, 0, proc3.stdout + proc3.stderr)
            self.assertEqual(json.loads(proc3.stdout)["verdict"], "CLEAN")

    def test_audit_pr_bad_inputs_exit_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            base_sha = self._init_base_repo(repo)

            bad_cases = [
                ["audit-pr", "--repo", str(root / "missing"), "--base-ref", base_sha],
                ["audit-pr", "--repo", str(root), "--base-ref", "main"],
                ["audit-pr", "--repo", str(repo), "--base-ref", "no-such-branch"],
                ["audit-pr", "--repo", str(repo), "--base-ref", base_sha, "--head-ref", base_sha],
            ]
            for argv in bad_cases:
                with self.subTest(argv=argv):
                    proc = run_gate(argv)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
