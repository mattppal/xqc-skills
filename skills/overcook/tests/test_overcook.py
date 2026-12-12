import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
PROSE_TAX = SCRIPTS_DIR / "prose_tax.py"
DIFF_OVERCOOK = SCRIPTS_DIR / "diff_overcook.py"
FACTORY_READINESS = SCRIPTS_DIR / "factory_readiness.py"


def run_script(script: Path, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd or SKILL_ROOT,
        capture_output=True,
        text=True,
    )


def init_git_repo(repo: Path) -> None:
    def git(*args: str) -> None:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        _ = proc

    git("init", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test User")


def commit_all(repo: Path, message: str) -> None:
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", message],
        cwd=repo,
        check=True,
        capture_output=True,
    )


class TestProseTax(unittest.TestCase):
    def test_clean_repo_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            (repo / "tests").mkdir()
            (repo / "tests" / "test_app.py").write_text("def test_ok(): pass\n", encoding="utf-8")
            (repo / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "ci.yml").write_text(
                "on: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest\n",
                encoding="utf-8",
            )
            (repo / "AGENTS.md").write_text(
                "# Repo\n\nSee `src/app.py` and run `pytest`.\n",
                encoding="utf-8",
            )
            (repo / "skills" / "tiny").mkdir(parents=True)
            (repo / "skills" / "tiny" / "SKILL.md").write_text(
                "---\nname: tiny\ndescription: Small focused skill.\n---\n\n# Tiny\n\nKeep it small.\n",
                encoding="utf-8",
            )

            proc = run_script(PROSE_TAX, [str(repo), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "CLEAN")
            self.assertEqual(data["findings"], [])
            self.assertGreaterEqual(data["summary"]["enforcer_count"], 3)

            text_proc = run_script(PROSE_TAX, [str(repo)])
            self.assertEqual(text_proc.returncode, 0)
            self.assertIn("Prose Tax Audit: CLEAN", text_proc.stdout)

    def test_overcooked_prose_repo_flags_bloat_repeats_stale_and_unencoded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # Stub npm test script should NOT count as a real enforcer.
            (repo / "package.json").write_text(
                json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}),
                encoding="utf-8",
            )
            rules_block = "\n".join(
                [
                    "- Never silently swallow database timeout errors in handlers.",
                    "- Always validate external webhook payloads strictly at entrypoints.",
                    "- Must delete unused legacy feature flags before opening pull requests.",
                    "- Never commit hardcoded production credentials into config files.",
                    "- Always format telemetry events with explicit schema version fields.",
                    "- Do not introduce single caller wrapper helpers around standard fetch.",
                    "- Must verify real rendered screenshots before closing visual review items.",
                    "- Never bypass migration checksum checks during local schema updates.",
                ]
            )
            filler = "verbose policy rationale " * 300
            (repo / "AGENTS.md").write_text(
                f"# Giant Rules\n\nSee `scripts/missing_tool.py`.\n\n{rules_block}\n\n{filler}\n",
                encoding="utf-8",
            )
            (repo / ".cursor" / "rules").mkdir(parents=True)
            (repo / ".cursor" / "rules" / "repeat.mdc").write_text(
                "---\nalwaysApply: true\n---\n\n"
                "- Never silently swallow database timeout errors in handlers.\n",
                encoding="utf-8",
            )
            (repo / "skills" / "bloated").mkdir(parents=True)
            long_body = "\n".join(f"line {i}" for i in range(260))
            (repo / "skills" / "bloated" / "SKILL.md").write_text(
                f"---\nname: bloated\ndescription: Way too long.\n---\n\n{long_body}\n",
                encoding="utf-8",
            )

            proc = run_script(
                PROSE_TAX,
                [str(repo), "--json", "--max-always-on-tokens", "500"],
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "OVERCOOKED")
            kinds = {f["kind"] for f in data["findings"]}
            self.assertIn("always_on_bloat", kinds)
            self.assertIn("skill_over_budget", kinds)
            self.assertIn("repeated_imperative_rule", kinds)
            self.assertIn("stale_path_reference", kinds)
            self.assertIn("unencoded_prose_heavy", kinds)
            self.assertEqual(data["summary"]["enforcer_count"], 0)
            repeated = [
                r for r in data["rule_to_enforcer_table"] if r["status"] == "REPEATED_UNENCODED"
            ]
            self.assertTrue(repeated)

    def test_conditional_cursor_rule_not_counted_as_always_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".cursor" / "rules").mkdir(parents=True)
            (repo / ".cursor" / "rules" / "scoped.mdc").write_text(
                "---\nalwaysApply: false\n---\n\n" + ("word " * 800),
                encoding="utf-8",
            )
            proc = run_script(
                PROSE_TAX,
                [str(repo), "--json", "--max-always-on-tokens", "200"],
            )
            self.assertEqual(proc.returncode, 0)
            data = json.loads(proc.stdout)
            self.assertEqual(data["summary"]["always_on_tokens_est"], 0)

    def test_symlinked_claude_md_not_double_counted_and_root_skill_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "AGENTS.md").write_text(
                "# Repo\n\n- Always run unit tests before pushing changes.\n",
                encoding="utf-8",
            )
            (repo / "CLAUDE.md").symlink_to(repo / "AGENTS.md")
            (repo / "SKILL.md").write_text(
                "---\nname: solo\ndescription: Standalone skill.\n---\n\n# Solo\n",
                encoding="utf-8",
            )
            proc = run_script(PROSE_TAX, [str(repo), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["summary"]["prose_file_count"], 2)
            self.assertEqual(data["summary"]["skill_count"], 1)
            self.assertEqual(data["findings"], [])

    def test_missing_repo_returns_exit_2(self) -> None:
        proc = run_script(PROSE_TAX, ["/nonexistent/overcook/repo/path"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error:", proc.stderr)


class TestDiffOvercook(unittest.TestCase):
    def test_clean_diff_file_is_al_dente(self) -> None:
        clean_diff = "\n".join(
            [
                "diff --git a/src/calc.py b/src/calc.py",
                "--- a/src/calc.py",
                "+++ b/src/calc.py",
                "@@ -1,6 +1,5 @@",
                "-def old_wrapper(x):",
                "-    return x + 1",
                "-",
                " def compute_total(items):",
                "-    return old_wrapper(sum(items))",
                "+    return sum(items)",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            diff_file = Path(tmp) / "clean.diff"
            diff_file.write_text(clean_diff, encoding="utf-8")

            proc = run_script(DIFF_OVERCOOK, ["--diff-file", str(diff_file), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "AL_DENTE")
            self.assertEqual(data["findings"], [])
            self.assertEqual(data["cut_list"], [])

    def test_overcooked_diff_file_detects_all_patterns_and_orders_cut_list(self) -> None:
        sections: list[str] = []
        # 14 files to trigger scope_explosion (expected 3) and diff_bloat (max_files 12)
        py_slop = [
            "diff --git a/src/service.py b/src/service.py",
            "--- /dev/null",
            "+++ b/src/service.py",
            "@@ -0,0 +1,26 @@",
            "+# Import the json module",
            "+import json",
            "+# Define the wrapper function",
            "+def fetch_user_wrapper(user_id):",
            "+    return load_user(user_id)",
            "+",
            "+# Return the parsed payload",
            "+def parse_payload(raw):",
            "+    try:",
            "+        return json.loads(raw)",
            "+    except Exception:",
            "+        return None",
            "+",
            "+# Handle the legacy compat shim",
            "+def legacy_entry(x):",
            "+    # temporary fallback for old callers",
            "+    return x",
        ]
        sections.extend(py_slop)

        js_slop = [
            "diff --git a/src/client.ts b/src/client.ts",
            "--- /dev/null",
            "+++ b/src/client.ts",
            "@@ -0,0 +1,8 @@",
            "+export function getOrderWrapper(id: string) { return fetchOrder(id); }",
            "+export function safeLoad(raw: string) {",
            "+  // @ts-ignore temporary bypass",
            "+  try { return JSON.parse(raw); } catch (e) { return null; }",
            "+}",
        ]
        sections.extend(js_slop)

        # Add 12 extra files with enough lines to exceed pure-accretion threshold (>= 150 added, 0 deleted)
        for i in range(12):
            sections.extend(
                [
                    f"diff --git a/src/extra_{i}.py b/src/extra_{i}.py",
                    "--- /dev/null",
                    f"+++ b/src/extra_{i}.py",
                    "@@ -0,0 +1,14 @@",
                    *[f"+VALUE_{i}_{j} = {j}" for j in range(14)],
                ]
            )

        with tempfile.TemporaryDirectory() as tmp:
            diff_file = Path(tmp) / "overcooked.diff"
            diff_file.write_text("\n".join(sections) + "\n", encoding="utf-8")

            proc = run_script(
                DIFF_OVERCOOK,
                ["--diff-file", str(diff_file), "--expected-items", "3", "--json"],
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "CHARRED")
            kinds = {f["kind"] for f in data["findings"]}
            self.assertIn("scope_explosion", kinds)
            self.assertIn("diff_bloat", kinds)
            self.assertIn("no_subtraction_ratio", kinds)
            self.assertIn("single_caller_wrapper", kinds)
            self.assertIn("quiet_fallback", kinds)
            self.assertIn("compat_shim_or_suppression", kinds)
            self.assertIn("comment_slop", kinds)

            # Verify cut_list prioritizes quiet_fallback before comment_slop
            cut_kinds = [item["kind"] for item in data["cut_list"]]
            self.assertLess(cut_kinds.index("quiet_fallback"), cut_kinds.index("comment_slop"))

            text_proc = run_script(
                DIFF_OVERCOOK,
                ["--diff-file", str(diff_file), "--expected-items", "3"],
            )
            self.assertEqual(text_proc.returncode, 1)
            self.assertIn("## Deletion-First Cut List", text_proc.stdout)

    def test_git_repo_detects_premise_loop_and_clean_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / "billing.py").write_text("def charge(n):\n    return n\n", encoding="utf-8")
            commit_all(repo, "feat: initial billing")

            for i in range(1, 4):
                (repo / "billing.py").write_text(
                    f"def charge(n):\n    return n + {i}\n", encoding="utf-8"
                )
                commit_all(repo, f"fix: retry billing edge case {i}")

            subprocess.run(
                ["git", "checkout", "-b", "feature/more-billing"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            (repo / "billing.py").write_text(
                "def charge(n):\n    return n + 4\n", encoding="utf-8"
            )
            commit_all(repo, "fix: fourth billing patch")

            proc = run_script(
                DIFF_OVERCOOK,
                ["--repo", str(repo), "--base", "main", "--head", "HEAD", "--json"],
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            kinds = [f["kind"] for f in data["findings"]]
            self.assertIn("premise_loop", kinds)
            self.assertEqual(data["cut_list"][0]["kind"], "premise_loop")

    def test_invalid_inputs_return_exit_2(self) -> None:
        missing_diff = run_script(DIFF_OVERCOOK, ["--diff-file", "/nonexistent/nope.diff"])
        self.assertEqual(missing_diff.returncode, 2)
        self.assertIn("error:", missing_diff.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            non_git = run_script(DIFF_OVERCOOK, ["--repo", tmp])
            self.assertEqual(non_git.returncode, 2)
            self.assertIn("error:", non_git.stderr)


class TestFactoryReadiness(unittest.TestCase):
    def test_ready_repo_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "tests").mkdir()
            (repo / "tests" / "test_core.py").write_text("def test_x(): assert True\n", encoding="utf-8")
            (repo / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
            (repo / "scripts").mkdir()
            (repo / "scripts" / "verify_e2e.py").write_text("print('ok')\n", encoding="utf-8")
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "validate.yml").write_text(
                "on: [pull_request]\njobs:\n  ci:\n    steps:\n      - run: pytest\n",
                encoding="utf-8",
            )

            proc = run_script(FACTORY_READINESS, [str(repo), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "READY")
            self.assertTrue(all(data["pillars"].values()))
            self.assertEqual(data["missing_foundations"], [])

    def test_premature_factory_buy_hard_trap_exits_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "package.json").write_text(
                json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}),
                encoding="utf-8",
            )
            (repo / "factory").mkdir()
            (repo / "factory" / "orchestrator.py").write_text("# swarm router\n", encoding="utf-8")
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "agent-swarm.yml").write_text(
                "on:\n  schedule:\n    - cron: '0 * * * *'\njobs:\n  swarm:\n    steps:\n      - run: echo swarm\n",
                encoding="utf-8",
            )

            proc = run_script(FACTORY_READINESS, [str(repo), "--json"])
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "PREMATURE_FACTORY")
            self.assertIn("Buy-hard trap", data["diagnosis"])
            self.assertTrue(data["signals"]["factory_signals"])
            self.assertTrue(data["signals"]["stub_test_warnings"])
            self.assertFalse(data["pillars"]["tests_present"])

            text_proc = run_script(FACTORY_READINESS, [str(repo)])
            self.assertEqual(text_proc.returncode, 1)
            self.assertIn("PREMATURE_FACTORY", text_proc.stdout)

    def test_not_ready_bare_repo_exits_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")

            proc = run_script(FACTORY_READINESS, [str(repo), "--json"])
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "NOT_READY")
            self.assertEqual(len(data["missing_foundations"]), 4)

    def test_ci_workflow_path_mentioning_agent_not_flagged_as_factory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "tests").mkdir()
            (repo / "tests" / "test_x.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
            (repo / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "validate.yml").write_text(
                "on: [push]\njobs:\n  validate:\n    steps:\n"
                "      - run: pytest\n"
                "      - run: bash -n skills/agent-bootstrap/scripts/show.sh\n",
                encoding="utf-8",
            )
            proc = run_script(FACTORY_READINESS, [str(repo), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict"], "READY")
            self.assertEqual(data["signals"]["factory_signals"], [])

    def test_missing_repo_returns_exit_2(self) -> None:
        proc = run_script(FACTORY_READINESS, ["/nonexistent/factory/path"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error:", proc.stderr)


if __name__ == "__main__":
    unittest.main()
