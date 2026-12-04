"""用临时 Git 仓库验证跨仓任务的隔离与收尾，不修改真实工程。"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "max-git.py"


class MaxGitFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="max-git-e2e-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "Max"
        self.root.mkdir()
        self.init(self.root)
        (self.root / "scripts").mkdir()
        shutil.copyfile(SCRIPT, self.root / "scripts/max-git.py")
        (self.root / ".gitignore").write_text("/.worktrees/\n")
        for name in ["orca", "magic-link"]:
            repo = self.root / name
            repo.mkdir()
            self.init(repo)
            (repo / "code.txt").write_text(f"{name} base\n")
            self.git(repo, "add", "code.txt")
            self.git(repo, "commit", "-m", "base")
            self.git(self.root, "config", "-f", ".gitmodules", f"submodule.{name}.path", name)
            self.git(self.root, "config", "-f", ".gitmodules", f"submodule.{name}.url", str(repo))
            head = self.head(repo)
            self.git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{head},{name}")
        self.git(self.root, "add", ".gitignore", ".gitmodules", "scripts/max-git.py")
        self.git(self.root, "commit", "-m", "workspace")

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def init(self, repo):
        self.git(repo, "init", "-b", "main")
        for key, value in [("user.name", "Max Git Test"), ("user.email", "test@example.invalid"),
                           ("commit.gpgSign", "false"), ("core.hooksPath", "/dev/null")]:
            self.git(repo, "config", key, value)

    def head(self, repo):
        return self.git(repo, "rev-parse", "HEAD")

    def command(self, root, *args, success=True, env=None):
        result = subprocess.run([sys.executable, str(root / "scripts/max-git.py"), *args],
                                capture_output=True, text=True, env=env)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def start(self):
        self.command(self.root, "start", "sample", "orca", "magic-link")
        return self.root / ".worktrees/sample"

    def change_and_commit(self, task):
        for name in ["orca", "magic-link"]:
            (task / name / "code.txt").write_text(f"{name} task\n")
        self.command(task, "commit", "-m", "task change")

    def test_isolate_diff_commit_merge_and_clean(self):
        original = {name: self.head(self.root / name) for name in ["orca", "magic-link"]}
        parent_index = self.git(self.root, "ls-files", "--stage")
        task = self.start()
        (task / "orca/code.txt").rename(task / "orca/renamed.txt")
        (task / "magic-link/code.txt").write_text("changed\n")
        (task / "magic-link/new.txt").write_text("new file\n")
        (task / "magic-link/binary.dat").write_bytes(bytes(range(256)))
        output = self.command(task, "diff").stdout
        for value in ["=== orca", "=== magic-link", "renamed.txt", "new file", "GIT binary patch"]:
            self.assertIn(value, output)
        for name in original:
            self.assertEqual(self.head(self.root / name), original[name])
            self.assertEqual((self.root / name / "code.txt").read_text(), f"{name} base\n")
        self.command(task, "commit", "-m", "cross-repository change")
        self.assertIn("changed", self.command(task, "diff").stdout)
        self.assertIn("任务提交：1", self.command(task, "status").stdout)
        self.command(task, "merge")
        self.assertEqual((self.root / "magic-link/new.txt").read_text(), "new file\n")
        self.assertTrue((self.root / "orca/renamed.txt").exists())
        self.assertEqual(self.git(self.root, "ls-files", "--stage"), parent_index)
        self.command(task, "clean")
        self.assertFalse(task.exists())
        for name in original:
            self.assertEqual(len(self.git(self.root / name, "worktree", "list").splitlines()), 1)
            self.git(self.root / name, "rev-parse", "refs/heads/codex/max/sample")

    def test_dirty_original_is_not_copied_or_partially_merged(self):
        before = self.head(self.root / "magic-link")
        (self.root / "orca/code.txt").write_text("pending original\n")
        task = self.start()
        self.assertEqual((task / "orca/code.txt").read_text(), "orca base\n")
        self.change_and_commit(task)
        result = self.command(task, "merge", "magic-link", "orca", success=False)
        self.assertIn("原工作区有未提交改动", result.stderr)
        self.assertEqual(self.head(self.root / "magic-link"), before)
        self.assertEqual((self.root / "orca/code.txt").read_text(), "pending original\n")
        self.command(task, "clean", success=False)
        self.assertTrue((task / "magic-link/.git").exists())

    def test_cleanup_keeps_all_uncommitted_worktrees(self):
        task = self.start()
        (task / "magic-link/new.txt").write_text("unfinished\n")
        self.command(task, "cleanup", success=False)
        for name in ["orca", "magic-link"]:
            self.assertTrue((task / name / ".git").exists())
        self.assertEqual((task / "magic-link/new.txt").read_text(), "unfinished\n")

    def test_codex_setup_cleanup_and_restore(self):
        task = Path(self.temp.name) / "Native"
        self.git(self.root, "worktree", "add", "--detach", str(task), "HEAD")
        self.command(task, "setup")
        self.command(task, "setup")
        for name in ["orca", "magic-link"]:
            self.assertEqual(len(self.git(self.root / name, "worktree", "list").splitlines()), 2)
        self.change_and_commit(task)
        branch = self.git(task / "orca", "branch", "--show-current")
        commit = self.head(task / "orca")
        self.command(task, "cleanup")
        self.assertTrue(task.exists())
        self.assertEqual(self.git(self.root / "orca", "rev-parse", branch), commit)
        self.command(task, "setup")
        self.assertEqual(self.head(task / "orca"), commit)
        self.command(task, "merge")
        self.command(task, "clean")
        self.assertTrue(task.exists())
        self.assertFalse((task / "orca").exists())

    def test_diverged_original_requires_explicit_resolution(self):
        task = self.start()
        self.change_and_commit(task)
        (self.root / "orca/other.txt").write_text("another task\n")
        self.git(self.root / "orca", "add", "other.txt")
        self.git(self.root / "orca", "commit", "-m", "other change")
        result = self.command(task, "merge", success=False)
        self.assertIn("分支分歧", result.stderr)
        self.assertEqual((self.root / "orca/code.txt").read_text(), "orca base\n")

    def test_changed_original_branch_requires_return_to_target(self):
        task = self.start()
        self.change_and_commit(task)
        self.git(self.root / "orca", "switch", "-c", "other")
        result = self.command(task, "merge", success=False)
        self.assertIn("切回任务启动时的分支 main", result.stderr)

    def test_parent_notes_survive_cleanup_refusal(self):
        task = self.start()
        (task / "notes.md").write_text("keep this note\n")
        result = self.command(task, "clean", success=False)
        self.assertIn("Max 父仓有未提交文件", result.stderr)
        self.assertEqual((task / "notes.md").read_text(), "keep this note\n")

    def test_status_lists_existing_and_managed_worktrees(self):
        native = Path(self.temp.name) / "ExistingCodexWorktree"
        self.git(self.root, "worktree", "add", "--detach", str(native), "HEAD")
        task = self.start()
        output = self.command(self.root, "status").stdout
        self.assertIn(str(native), output)
        self.assertIn(str(task / "orca"), output)
        self.assertIn("codex/max/sample", output)

    def hook(self, repo, name, content):
        hooks = Path(self.temp.name) / (repo.name + "-hooks")
        hooks.mkdir(exist_ok=True)
        self.git(repo, "config", "core.hooksPath", str(hooks))
        path = hooks / name
        path.write_text("#!/bin/sh\n" + content + "\n")
        path.chmod(0o755)
        return path

    def record(self):
        directory = self.root / ".git/max-tasks"
        return json.loads(next(directory.glob("*.json")).read_text())

    def test_second_commit_failure_and_repeat_recovery(self):
        task = self.start()
        for name in ["orca", "magic-link"]:
            (task / name / "code.txt").write_text("changed\n")
        hook = self.hook(self.root / "magic-link", "pre-commit", "exit 1")
        result = self.command(task, "commit", "-m", "batch", success=False)
        self.assertIn("已完成：orca", result.stdout)
        self.assertIn("失败/中断：magic-link", result.stdout)
        first = self.head(task / "orca")
        self.assertEqual((task / "magic-link/code.txt").read_text(), "changed\n")
        hook.unlink()
        self.command(task, "recover")
        second = self.head(task / "magic-link")
        self.command(task, "recover")
        self.assertEqual(self.head(task / "orca"), first)
        self.assertEqual(self.head(task / "magic-link"), second)
        for name in ["orca", "magic-link"]:
            self.assertEqual(self.git(task / name, "rev-list", "--count", "HEAD"), "2")

    def test_interrupted_commit_never_repeats(self):
        task = self.start()
        (task / "orca/code.txt").write_text("changed\n")
        (task / "magic-link/code.txt").write_text("pending\n")
        # Kill the Python coordinator after Git commits, before the result is saved.
        hook = self.hook(self.root / "orca", "post-commit",
                         'kill -KILL "$(ps -o ppid= -p "$PPID" | tr -d " ")"')
        result = self.command(task, "commit", "-m", "interrupted", success=False)
        self.assertEqual(result.returncode, -9, result.stderr)
        first = self.head(task / "orca")
        self.assertEqual(self.record()["operation"]["steps"]["orca"]["state"], "running")
        hook.unlink()
        for _ in range(2):
            result = self.command(task, "recover", success=False)
            self.assertIn("不会重复提交", result.stderr)
            self.assertEqual(self.head(task / "orca"), first)
        self.assertEqual((task / "magic-link/code.txt").read_text(), "pending\n")
        self.command(task, "recover", "--abandon")
        self.command(task, "commit", "-m", "remaining")
        self.assertEqual(self.head(task / "orca"), first)

    def test_lock_contention_parent_and_child(self):
        task = self.start()
        for directory in [self.root / ".git", self.root / "orca/.git"]:
            with (directory / "max-task.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = self.command(task, "commit", "-m", "blocked", success=False)
                self.assertIn("另一个 Max 操作正在运行", result.stderr)
        self.assertEqual(self.record()["operation"]["kind"], "attach")

    def test_merge_rechecks_second_ref_after_first_merge(self):
        task = self.start()
        self.change_and_commit(task)
        original = self.head(self.root / "magic-link")
        # Advance second source from a hook during the first fast-forward.
        second = self.root / "magic-link"
        moved = self.git(second, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "outside")
        self.hook(self.root / "orca", "post-merge",
                  f'git -C "{second}" update-ref refs/heads/main {moved} {original}')
        result = self.command(task, "merge", success=False)
        self.assertIn("目标分支已移动", result.stderr)
        self.assertIn("已完成：orca", result.stdout)
        self.assertEqual(self.head(self.root / "orca"), self.head(task / "orca"))
        self.assertEqual(self.head(second), moved)
        self.command(task, "recover", success=False)
        self.assertEqual(self.head(second), moved)

    def test_partial_attach_and_cleanup_recover(self):
        # Block second worktree creation after first succeeds using post-checkout.
        hook = self.hook(self.root / "magic-link", "post-checkout", "exit 1")
        result = self.command(self.root, "start", "sample", success=False)
        task = self.root / ".worktrees/sample"
        self.assertTrue((task / "orca/.git").exists())
        self.assertIn("失败/中断：magic-link", result.stdout)
        hook.unlink()
        self.command(self.root, "recover", "sample")
        self.command(task, "recover")
        self.assertEqual(self.record()["operation"]["state"], "done")
        # Use Git's worktree lock for deterministic second-repository failure.
        self.git(self.root / "magic-link", "worktree", "lock", str(task / "magic-link"))
        result = self.command(task, "cleanup", success=False)
        self.assertIn("已完成：orca", result.stdout)
        self.assertFalse((task / "orca/.git").exists())
        self.assertTrue((task / "magic-link/.git").exists())
        self.git(self.root / "magic-link", "worktree", "unlock", str(task / "magic-link"))
        self.command(task, "recover")
        self.command(task, "recover")
        self.assertFalse(self.record()["active"])
        self.command(task, "setup")
        self.assertTrue((task / "orca/.git").exists())

    def test_verification_combination_and_staleness(self):
        task = self.start()
        self.assertIn("验证：未配置", self.command(task, "summary").stdout)
        config = Path(self.temp.name) / "checks.json"
        config.write_text(json.dumps([
            {"name": "orca-check", "repos": ["orca"], "cwd": "orca",
             "argv": [sys.executable, "-c", "assert open('code.txt').read()"]},
            {"name": "link-check", "repos": ["magic-link"], "cwd": "magic-link",
             "argv": [sys.executable, "-c", "assert open('code.txt').read()"]},
            {"name": "combined", "repos": ["orca", "magic-link"], "cwd": "@task",
             "argv": [sys.executable, "-c",
                      "assert open('orca/code.txt').read() == open('magic-link/code.txt').read()"]},
        ]))
        result = self.command(task, "verify", "--config", str(config), "--configure-only")
        self.assertIn("combined：未运行", result.stdout)
        result = self.command(task, "verify", success=False)
        self.assertIn("orca-check：通过", result.stdout)
        self.assertIn("link-check：通过", result.stdout)
        self.assertIn("combined：失败", result.stdout)
        self.assertIn(self.head(task / "orca"), result.stdout)
        (task / "orca/code.txt").write_text("magic-link base\n")
        result = self.command(task, "summary")
        self.assertIn("orca-check：已失效", result.stdout)
        self.assertIn("link-check：通过", result.stdout)
        self.assertIn("combined：已失效", result.stdout)
        self.command(task, "verify")
        self.assertIn("含未提交修改", self.command(task, "summary").stdout)
        self.command(task, "commit", "-m", "make combination pass")
        self.assertIn("combined：已失效", self.command(task, "summary").stdout)
        self.command(task, "verify")
        (task / "magic-link/new.txt").write_text("untracked")
        self.assertIn("combined：已失效", self.command(task, "summary").stdout)
        self.command(task, "pr", "orca", "https://github.com/example/demo/pull/1")
        self.assertIn("PR 未知 / CI 未知", self.command(task, "summary").stdout)

    def test_start_from_original_head_not_gitlink(self):
        repo = self.root / "orca"
        base = self.head(repo)
        (repo / "code.txt").write_text("new source HEAD\n")
        self.git(repo, "add", "code.txt")
        self.git(repo, "commit", "-m", "source advanced")
        current = self.head(repo)
        self.assertNotEqual(current, base)
        self.git(repo, "switch", "--detach", current)
        task = self.start()
        self.assertEqual(self.head(task / "orca"), current)
        self.assertEqual(self.record()["repos"]["orca"]["base"], current)
        self.assertEqual(self.record()["repos"]["orca"]["target_branch"], "")
        self.command(task, "merge", success=False)

    def test_failed_setup_before_parent_creation_can_recover(self):
        repo = self.root / "magic-link"
        moved = Path(self.temp.name) / "unavailable"
        repo.rename(moved)
        result = self.command(self.root, "start", "sample", success=False)
        self.assertIn("未执行：@parent, orca", result.stdout)
        self.assertFalse((self.root / ".worktrees/sample").exists())
        moved.rename(repo)
        self.command(self.root, "recover", "sample")
        self.assertTrue((self.root / ".worktrees/sample/magic-link/.git").exists())

    def test_recovery_refuses_new_user_changes(self):
        task = self.start()
        for name in ["orca", "magic-link"]:
            (task / name / "code.txt").write_text("changed\n")
        hook = self.hook(self.root / "magic-link", "pre-commit", "exit 1")
        self.command(task, "commit", "-m", "batch", success=False)
        hook.unlink()
        (task / "magic-link/code.txt").write_text("new user edit\n")
        self.command(task, "recover", success=False)
        self.assertEqual((task / "magic-link/code.txt").read_text(), "new user edit\n")
        self.assertEqual(self.git(task / "magic-link", "rev-list", "--count", "HEAD"), "1")

    def test_cleanup_keeps_ignored_files_and_staged_gitlink(self):
        task = self.start()
        self.change_and_commit(task)
        self.command(task, "merge")
        self.git(task, "add", "orca")
        result = self.command(task, "clean", success=False)
        self.assertIn("Max 父仓有未提交文件", result.stderr)
        self.assertTrue((task / "orca/.git").exists())
        self.git(task, "restore", "--staged", "orca")
        self.git(task / "orca", "config", "core.excludesFile", str(Path(self.temp.name) / "ignore"))
        (Path(self.temp.name) / "ignore").write_text("local.txt\n")
        (task / "orca/local.txt").write_text("do not delete")
        self.command(task, "cleanup", success=False)
        self.assertEqual((task / "orca/local.txt").read_text(), "do not delete")
        self.assertTrue((task / "magic-link/.git").exists())

    def test_pr_status_explicit_query_and_unavailable(self):
        task = self.start()
        self.command(task, "pr", "orca", "https://github.com/example/demo/pull/1")
        bin_dir = Path(self.temp.name) / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text("#!/bin/sh\nprintf '%s\\n' '"
                      '{"state":"OPEN","statusCheckRollup":[{"conclusion":"SUCCESS"}]}'
                      "'\n")
        gh.chmod(0o755)
        env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"])
        self.assertIn("PR 未知 / CI 未知", self.command(task, "summary", env=env).stdout)
        self.assertIn("PR OPEN / CI 通过", self.command(task, "summary", "--remote", env=env).stdout)
        gh.write_text("#!/bin/sh\nexit 1\n")
        self.assertIn("PR 未知 / CI 未知", self.command(task, "summary", "--remote", env=env).stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
