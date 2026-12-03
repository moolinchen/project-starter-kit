"""Quality gates 1.2.0: approval, exit codes, layered config, safe output, init, upgrade."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "template/management"))
sys.path.insert(0, str(BASE / "tools"))
import cli  # noqa: E402
import quality  # noqa: E402
import upgrade_project  # noqa: E402

YES, NO, NO_TTY = (lambda steps: True), (lambda steps: False), (lambda steps: None)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "management").mkdir()
        (self.root / "30-work").mkdir()

    def write(self, rel, data):
        (self.root / rel).write_text(json.dumps(data), encoding="utf-8")

    def config(self, steps, rel=quality.SHARED, **extra):
        self.write(rel, dict({"schemaVersion": 1, "steps": steps}, **extra))

    def step(self, name, tier, code, timeout=15):
        return {"name": name, "level": tier, "cwd": "30-work",
                "argv": [sys.executable, "-c", code], "timeout": timeout}

    def approved_config(self, steps, **extra):
        self.config(steps, **extra)
        self.assertEqual(quality.approve(self.root, YES)[0]["status"], "approved")


class ApprovalAndExitCodes(Base):
    def test_not_enabled(self):
        for fn in (quality.plan, quality.run):
            result, code = fn(self.root, "quick")
            self.assertEqual((result["status"], code), ("not-configured", 2))

    def test_plan_is_exit_3_and_never_executes(self):
        self.approved_config([self.step("write", "quick", "open('marker','w').close()")])
        result, code = quality.plan(self.root, "quick")
        self.assertEqual((result["status"], code, result["approved"]), ("plan", 3, True))
        self.assertIn("run quick", result["next"])
        self.assertFalse((self.root / "30-work/marker").exists())

    def test_ai_written_config_does_not_run_without_human_approval(self):
        self.config([self.step("write", "quick", "open('marker','w').close()")])
        result, code = quality.run(self.root, "quick")
        self.assertEqual((result["status"], code), ("needs-approval", 3))
        self.assertIn("approve", result["next"])
        self.assertFalse((self.root / "30-work/marker").exists())

    def test_approval_requires_a_terminal_and_a_yes(self):
        self.config([self.step("ok", "quick", "pass")])
        self.assertEqual(quality.approve(self.root, NO_TTY)[:2][1], 3)
        self.assertEqual(quality.approve(self.root, NO)[0]["status"], "cancelled")
        self.assertFalse((self.root / quality.STATE).exists())
        self.assertEqual(quality.run(self.root, "quick")[1], 3)
        self.assertEqual(quality.approve(self.root, YES)[1], 0)
        self.assertEqual(quality.run(self.root, "quick")[1], 0)
        self.assertTrue(quality.approve(self.root, NO)[0]["unchanged"])

    def test_any_change_invalidates_approval(self):
        self.approved_config([self.step("ok", "quick", "pass")])
        self.config([self.step("ok", "quick", "import os")])
        self.assertEqual(quality.run(self.root, "quick")[0]["status"], "needs-approval")
        self.approved_config([self.step("ok", "quick", "pass")])
        self.write(quality.LOCAL, {"schemaVersion": 1, "programs": {"x": "/bin/x"}})
        self.assertEqual(quality.run(self.root, "quick")[0]["status"], "needs-approval")

    def test_cli_approve_refuses_without_terminal_and_passes_exit_codes(self):
        self.config([self.step("ok", "quick", "pass")])
        cli_py = BASE / "template/management/cli.py"

        def call(*args):
            return subprocess.run([sys.executable, str(cli_py), "--project", str(self.root), *args],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)
        approve = call("--json", "quality", "approve")
        self.assertEqual(approve.returncode, 3)
        self.assertEqual(json.loads(approve.stdout)["status"], "needs-human")
        self.assertEqual(call("quality", "verify").returncode, 3)
        self.assertEqual(call("quality", "run", "quick", "--json").returncode, 3)
        self.assertEqual(call("quality", "bogus").returncode, 1)
        quality.approve(self.root, YES)
        ok = call("quality", "run", "quick", "--json")
        self.assertEqual((ok.returncode, json.loads(ok.stdout)["status"]), (0, "pass"))

    def test_legacy_entry_still_works(self):
        project = self.root / "p"
        shutil.copytree(self.root / "management", project / "management")
        shutil.copy2(BASE / "template/management/quality.py", project / "management/quality.py")
        out = subprocess.run([sys.executable, str(project / "management/quality.py"), "quick"],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, json.loads(out.stdout)["status"]), (2, "not-configured"))


class Levels(Base):
    def test_quick_does_not_run_verify(self):
        self.approved_config([self.step("ok", "quick", "print('success')"),
                              self.step("fail", "verify", "raise SystemExit(7)")])
        result, code = quality.run(self.root, "quick")
        self.assertEqual((result["status"], code), ("pass", 0))
        self.assertNotIn("output", result["steps"][0])

    def test_missing_prerequisite_never_executes(self):
        marker = self.root / "30-work/marker"
        for omitted in quality.LEVELS:
            with self.subTest(omitted=omitted):
                self.approved_config([self.step(t, t, "open('marker','w').close()")
                                      for t in quality.LEVELS if t != omitted])
                result, code = quality.run(self.root, "release")
                self.assertEqual((result["status"], code), ("incomplete", 2))
                self.assertEqual(result["missingLevels"], [omitted])
                self.assertFalse(marker.exists())

    def test_missing_release_suggests_verify(self):
        self.config([self.step("q", "quick", "pass"), self.step("v", "verify", "pass")])
        self.assertIn("改跑 verify", quality.plan(self.root, "release")[0]["next"])

    def test_tiers_run_in_order(self):
        def step(name, tier):
            return self.step(name, tier, f"open('trace','a').write({name!r}+chr(10))")
        self.approved_config([step("r", "release"), step("v2", "verify"), step("q", "quick"),
                              step("v1", "verify")])
        self.assertEqual(quality.run(self.root, "release")[1], 0)
        self.assertEqual((self.root / "30-work/trace").read_text().splitlines(),
                         ["q", "v2", "v1", "r"])

    def test_fail_stops(self):
        self.approved_config([self.step("fail", "quick", "raise SystemExit(7)"),
                              self.step("later", "quick", "raise AssertionError()")])
        result, code = quality.run(self.root, "quick")
        self.assertEqual((code, result["notRun"], result["steps"][0]["exitCode"]), (1, ["later"], 7))


class SafeOutput(Base):
    def test_output_keeps_head_and_tail_within_budget(self):
        code = "print('FIRST-ERROR'); print('x'*20000); print('LAST-LINE'); raise SystemExit(1)"
        self.approved_config([self.step("big", "quick", code)])
        item = quality.run(self.root, "quick")[0]["steps"][0]
        self.assertTrue(item["truncated"])
        self.assertIn("FIRST-ERROR", item["output"])
        self.assertIn("LAST-LINE", item["output"])
        self.assertLess(len(item["output"]), quality.HEAD_BYTES + quality.TAIL_BYTES + 60)

    def test_secrets_ansi_and_progress_are_removed(self):
        code = ("import os,sys; print('t='+os.environ['GITHUB_TOKEN']); print('k=ghp_'+'A'*30);"
                "print('\\x1b[31mred\\x1b[0m'); sys.stdout.write('10%\\r50%\\r100%\\n');"
                "print('color='+os.environ.get('NO_COLOR','')); raise SystemExit(1)")
        self.approved_config([self.step("leak", "quick", code)])
        old = os.environ.get("GITHUB_TOKEN")
        os.environ["GITHUB_TOKEN"] = "s3cret-value-123"
        try:
            out = quality.run(self.root, "quick")[0]["steps"][0]["output"]
        finally:
            if old is None:
                del os.environ["GITHUB_TOKEN"]
            else:
                os.environ["GITHUB_TOKEN"] = old
        self.assertNotIn("s3cret-value-123", out)
        self.assertNotIn("AAAAAAAAAA", out)
        self.assertNotIn("\x1b", out)
        self.assertIn("red", out)
        self.assertIn("100%", out)
        self.assertNotIn("50%", out)
        self.assertIn("color=1", out)

    @unittest.skipIf(os.name == "nt", "process groups are POSIX here")
    def test_timeout_kills_child_processes(self):
        marker = self.root / "30-work/orphan"
        code = ("import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',"
                "\"import time; time.sleep(2); open('orphan','w').close()\"]); time.sleep(30)")
        self.approved_config([self.step("slow", "quick", code, timeout=1)])
        result, code = quality.run(self.root, "quick")
        self.assertEqual((result["steps"][0]["status"], code), ("timeout", 1))
        time.sleep(2.5)
        self.assertFalse(marker.exists())

    def test_unknown_program_is_unavailable_and_shown_in_plan(self):
        step = {"name": "x", "level": "quick", "cwd": "30-work", "argv": ["no-such-tool-xyz"]}
        self.approved_config([step])
        self.assertIsNone(quality.plan(self.root, "quick")[0]["steps"][0]["program"])
        self.assertEqual(quality.run(self.root, "quick")[0]["steps"][0]["status"], "unavailable")


class Config(Base):
    @unittest.skipIf(os.name == "nt", "uses a POSIX shell wrapper as the fake engine")
    def test_local_programs_and_extra_steps(self):
        fake = self.root / "tools-bin/engine"
        fake.parent.mkdir()
        fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        fake.chmod(0o755)
        self.config([{"name": "engine", "level": "quick", "cwd": "30-work",
                      "argv": ["engine", "-c", "open('shared','w').close()"]}])
        self.write(quality.LOCAL, {"schemaVersion": 1, "programs": {"engine": str(fake)},
                                   "steps": [self.step("mine", "quick", "open('local','w').close()")]})
        plan = quality.plan(self.root, "quick")[0]
        self.assertEqual(plan["steps"][0]["program"], str(fake))
        self.assertTrue(plan["steps"][1]["localOnly"])
        quality.approve(self.root, YES)
        self.assertEqual(quality.run(self.root, "quick")[1], 0)
        self.assertTrue((self.root / "30-work/shared").exists() and (self.root / "30-work/local").exists())

    def test_rejections(self):
        cases = {
            "traversal": [dict(self.step("a", "quick", "pass"), cwd="../")],
            "absolute": [dict(self.step("a", "quick", "pass"), cwd="/tmp")],
            "drive": [dict(self.step("a", "quick", "pass"), cwd="C:/x")],
            "level": [self.step("a", "nightly", "pass")],
            "timeout": [self.step("a", "quick", "pass", timeout=0)],
        }
        for label, steps in cases.items():
            with self.subTest(label):
                self.config(steps)
                with self.assertRaises(ValueError):
                    quality.plan(self.root, "quick")
        self.config([self.step("dup", "quick", "pass")])
        self.config([self.step("dup", "quick", "pass")], rel=quality.LOCAL)
        with self.assertRaises(ValueError):
            quality.plan(self.root, "quick")
        (self.root / quality.LOCAL).unlink()
        self.config([], programs={"x": "/bin/x"})
        with self.assertRaises(ValueError):
            quality.plan(self.root, "quick")

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlink_cwd_and_state_rejected(self):
        (self.root / "30-work/link").symlink_to(self.root / "30-work")
        self.config([dict(self.step("a", "quick", "pass"), cwd="30-work/link")])
        with self.assertRaises(ValueError):
            quality.plan(self.root, "quick")
        self.config([self.step("a", "quick", "pass")])
        (self.root / quality.STATE).symlink_to(self.root / "elsewhere.json")
        with self.assertRaises(ValueError):
            quality.approve(self.root, YES)

    def test_backslash_cwd_and_missing_directory(self):
        self.config([dict(self.step("a", "quick", "pass"), cwd="30-work\\game")])
        plan = quality.plan(self.root, "quick")[0]
        self.assertEqual(plan["steps"][0]["cwd"], "30-work/game")
        self.assertFalse(plan["steps"][0]["cwdExists"])
        quality.approve(self.root, YES)
        self.assertEqual(quality.run(self.root, "quick")[0]["status"], "configuration-error")
        (self.root / "30-work/game").mkdir()
        self.assertEqual(quality.run(self.root, "quick")[1], 0)


class Init(Base):
    def test_draft_from_package_scripts(self):
        game = self.root / "30-work/game"
        game.mkdir()
        (game / "package.json").write_text(json.dumps({"scripts": {
            "lint": "eslint .", "test": "vitest", "build": "vite build", "dev": "vite"}}))
        (game / "pnpm-lock.yaml").write_text("")
        godot = self.root / "30-work/godot"
        godot.mkdir()
        (godot / "project.godot").write_text("")
        preview, code = quality.init_draft(self.root, write=False)
        self.assertEqual((code, preview["written"]), (0, False))
        self.assertFalse((self.root / quality.SHARED).exists())
        result, _ = quality.init_draft(self.root)
        steps = {s["name"]: s for s in result["steps"]}
        self.assertEqual(set(steps), {"game:lint", "game:test", "game:build"})
        self.assertEqual(steps["game:lint"]["argv"], ["pnpm", "run", "lint"])
        self.assertEqual(steps["game:build"]["level"], "release")
        self.assertTrue(any("Godot" in n for n in result["notes"]))
        self.assertEqual(quality.plan(self.root, "verify")[0]["approved"], False)
        self.assertEqual(quality.init_draft(self.root)[0]["status"], "exists")

    def test_npm_placeholder_test_is_skipped(self):
        (self.root / "30-work/package.json").write_text(json.dumps({"scripts": {
            "test": "echo \"Error: no test specified\" && exit 1"}}))
        result, _ = quality.init_draft(self.root)
        self.assertEqual(result["steps"], [])
        self.assertTrue(result["notes"])


class GitIgnoreUpgrade(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "p"
        shutil.copytree(BASE / "example-星港窗户演示", self.root,
                        ignore=shutil.ignore_patterns("__pycache__", ".server.lock", "recovery"))
        self.rule = upgrade_project.ignore_rules()

    def upgrade(self, **kw):
        with redirect_stdout(io.StringIO()):
            return upgrade_project.upgrade(self.root, log=lambda *a: None, **kw)

    def test_template_rule_covers_local_files_but_not_shared_config(self):
        self.assertEqual(self.rule, ["/management/quality.*.json"])

    def test_rule_anywhere_in_file_is_not_duplicated(self):
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"/management/quality.*.json\r\n*.tmp")
        self.assertEqual(self.upgrade()["gitignoreAdded"], [])
        self.assertEqual(ignore.read_bytes(), b"/management/quality.*.json\r\n*.tmp")

    def test_missing_rules_are_appended_keeping_content_and_newlines(self):
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"*.tmp\r\n/management/quality.local.json")
        dry = self.upgrade(dry_run=True)
        self.assertEqual(dry["gitignoreAdded"], self.rule)
        self.assertEqual(ignore.read_bytes(), b"*.tmp\r\n/management/quality.local.json")
        self.upgrade()
        self.assertEqual(ignore.read_bytes(),
                         b"*.tmp\r\n/management/quality.local.json\r\n/management/quality.*.json\r\n")
        self.assertEqual(self.upgrade()["gitignoreAdded"], [])

    def test_created_when_absent(self):
        ignore = self.root / ".gitignore"
        if ignore.exists():
            ignore.unlink()
        self.upgrade()
        self.assertEqual(ignore.read_text(), "/management/quality.*.json\n")

    def test_removed_flag_is_gone(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                open(os.devnull, "w") as null:
            sys_stderr, sys.stderr = sys.stderr, null
            try:
                sys.argv = ["upgrade_project.py", str(self.root), "--apply-git-ignore"]
                upgrade_project.main()
            finally:
                sys.stderr = sys_stderr


if __name__ == "__main__":
    unittest.main()
