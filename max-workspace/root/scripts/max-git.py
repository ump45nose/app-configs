#!/usr/bin/env python3
"""Max 跨仓任务：隔离开发、记录进度、安全恢复及组合验证。"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOCKS = []
PARENT_COMMON = None


def run(argv, **kwargs):
    # Git 子进程尚未退出时，即使 Python 被终止也继续持有锁。
    return subprocess.run(argv, pass_fds=tuple(LOCKS), **kwargs)


def git(repo, *args, capture=False, check=True):
    return run(["git", "-C", str(repo), *args], check=check, text=True,
               stdout=subprocess.PIPE if capture else None)


def read(repo, *args):
    return git(repo, *args, capture=True).stdout.rstrip("\n")


def stop(message):
    raise RuntimeError(message)


def common_dir(repo=ROOT):
    if repo == ROOT and PARENT_COMMON is not None:
        return PARENT_COMMON
    return Path(read(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def projects():
    lines = read(ROOT, "config", "-f", str(ROOT / ".gitmodules"),
                 "--get-regexp", r"^submodule\..*\.path$")
    return [line.split(" ", 1)[1] for line in lines.splitlines()]


@contextlib.contextmanager
def lock(directory):
    path = directory / "max-task.lock"
    with path.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            stop(f"另一个 Max 操作正在运行，请稍后重试：{path}")
        LOCKS.append(file.fileno())
        try:
            yield
        finally:
            LOCKS.remove(file.fileno())
            # 不主动 LOCK_UN：仍在运行的子进程可能继承了此描述符。


def task_path(root):
    key = hashlib.sha256(str(root).encode()).hexdigest()[:12]
    return common_dir() / "max-tasks" / f"{key}.json"


def save(task):
    path = task_path(Path(task["root"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".task-")
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(task, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def load(root):
    path = task_path(root)
    if not path.exists():
        return None
    task = json.loads(path.read_text())
    for entry in task["repos"].values():
        entry.setdefault("branch", task["branch"])
        entry.setdefault("operations", {})
        entry.setdefault("attached_once", "history" not in task)
    return task


def current_task():
    return load(ROOT)


def find_task(name=None):
    if name is None:
        task = current_task()
    else:
        if ROOT != common_dir().parent:
            stop("指定任务名时请在主工作区执行。")
        task = load(ROOT / ".worktrees" / name)
    if task is None:
        stop("未找到任务记录。")
    return task


def require_task():
    task = find_task()
    if not task["active"]:
        stop("请在已初始化的 Max 任务目录内执行此操作。")
    return task


def selected(args, task):
    names = list(dict.fromkeys(args.repos or (list(task["repos"]) if task else projects())))
    allowed = task["repos"] if task else projects()
    for name in names:
        if name not in allowed:
            stop(f"{name} 不在所选工程范围内，先执行 setup {name}。")
    return names


def ref(repo, branch):
    if not branch:
        return None
    result = git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}",
                 capture=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def head(repo):
    return read(repo, "rev-parse", "HEAD")


def branch(repo):
    return read(repo, "branch", "--show-current")


def dirty(repo):
    return read(repo, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")


def parent_dirty(repo, ignored=False):
    args = ["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=all"]
    if ignored:
        args.append("--ignored")
    # Ignore working submodule HEADs, but never ignore a staged gitlink update.
    return (read(repo, *args)
            or read(repo, "diff", "--cached", "--name-only", "--ignore-submodules=none", "HEAD"))


def worktrees(repo):
    return {Path(item.split("\0")[0].removeprefix("worktree ")):
            item.split("\0")[1:] for item in
            read(repo, "worktree", "list", "--porcelain", "-z").split("\0\0") if item}


def check_repo(repo):
    if not repo.is_dir() or Path(read(repo, "rev-parse", "--show-toplevel")) != repo:
        stop(f"{repo}: 不是已初始化的独立 Git 工作区。")


def attached(source, target, expected_branch):
    check_repo(source)
    registered = worktrees(source).get(target)
    if registered is None:
        if (target / ".git").exists():
            stop(f"{target}: 存在非登记的工作副本，请人工检查。")
        return False
    check_repo(target)
    if common_dir(target) != common_dir(source) or branch(target) != expected_branch:
        stop(f"{target}: 工作副本或分支已变化，请人工检查。")
    return True


def fingerprint(repo):
    """绑定 HEAD、暂存区、工作区和非忽略新增文件，不写 Git 对象。"""
    check_repo(repo)
    sha = head(repo)
    status = read(repo, "status", "--porcelain=v2", "-z", "--untracked-files=all", "--ignore-submodules=none")
    # 嵌套子仓的未提交内容不属于顶层仓检查范围，不能伪装成完整快照。
    for line in status.split("\0"):
        if line.startswith(("1 ", "2 ", "u ")) and line.split(" ")[2].startswith("S"):
            sub = line.split(" ")[2]
            if sub[2:] != "..":
                stop(f"{repo}: 嵌套子仓有未提交内容，请先在嵌套仓处理。")
    digest = hashlib.sha256()
    def add(value):
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    add(status.encode("utf-8", "surrogateescape"))
    for args in [("diff", "--binary", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "HEAD", "--"),
                 ("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "HEAD", "--")]:
        add(run(["git", "-C", str(repo), *args], check=True, stdout=subprocess.PIPE).stdout)
    files = run(["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard", "-z"],
                check=True, stdout=subprocess.PIPE).stdout
    for name in sorted(files.split(b"\0")):
        if name:
            path = repo / os.fsdecode(name)
            add(name)
            add(str(path.lstat().st_mode).encode())
            if path.is_symlink():
                add(os.fsencode(os.readlink(path)))
            elif path.is_file():
                add(path.read_bytes())
            else:
                stop(f"{path}: 未登记的嵌套仓或特殊文件，无法验证内容。")
    return {"sha": sha, "dirty": bool(status), "content": digest.hexdigest()}


def new_task(root, name, task_branch, owned):
    return {"root": str(root), "name": name, "branch": task_branch,
            "owned_parent": owned, "active": True, "repos": {}, "history": []}


def entry_for(task, name):
    source = common_dir().parent / name
    check_repo(source)
    entry = {"source": str(source), "base": head(source), "target_branch": branch(source),
             "branch": task["branch"], "operations": {}}
    if dirty(source):
        print(f"{name}: 原目录的未提交改动保留，新任务从 HEAD 启动。", flush=True)
    task["repos"][name] = entry
    return entry


def ancestor(repo, before, after):
    result = git(repo, "merge-base", "--is-ancestor", before, after, check=False)
    if result.returncode not in (0, 1):
        stop(f"{repo}: 无法检查提交祖先关系。")
    return result.returncode == 0


def pending(task):
    return task.get("operation", {}).get("state") in ("running", "failed")


def begin(task, kind, names, **options):
    if pending(task):
        stop("上一次操作尚未完成，请先执行 recover；不覆盖已有任务记录。")
    if "operation" in task:
        task.setdefault("history", []).append(task["operation"])
    task["operation"] = {"kind": kind, "state": "running",
                         "steps": {name: {"state": "pending"} for name in names}, **options}
    save(task)
    execute(task)


def report(task):
    op = task.get("operation")
    if not op:
        return
    print(f"操作 {op['kind']}：{op['state']}", flush=True)
    for label, states in [("已完成", ("done",)), ("失败/中断", ("failed", "running")),
                          ("未执行", ("pending",))]:
        print(f"{label}：{', '.join(n for n, s in op['steps'].items() if s['state'] in states) or '无'}",
              flush=True)
    for name, step in op["steps"].items():
        if step.get("error"):
            print(f"  {name}: {step['error']}", flush=True)
    if pending(task):
        print("恢复：检查上述仓库实际状态后运行 recover；若明确放弃本次操作，"
              "运行 recover --abandon（仅结束记录，不回滚 Git）。", flush=True)


def mark(task, name, step, state, **details):
    step.update(state=state, **details)
    if state != "failed":
        step.pop("error", None)
    if name in task["repos"]:
        task["repos"][name]["operations"][task["operation"]["kind"]] = dict(step)
    save(task)


def preflight(task, name, step):
    kind = task["operation"]["kind"]
    root = Path(task["root"])
    if name == "@parent":
        if kind == "attach":
            source = common_dir().parent
            step.setdefault("before", head(source))
        else:
            if parent_dirty(root, ignored=True):
                stop("Max 父仓有未提交文件，先整理后再清理。")
            step.setdefault("before", head(root))
        return
    entry = task["repos"].get(name)
    if kind == "attach" and entry is None:
        entry = entry_for(task, name)
        step["new_entry"] = True
    source, target = Path(entry["source"]), root / name
    exists = attached(source, target, entry["branch"])
    current = ref(source, entry["branch"])
    if kind == "attach":
        if "before" not in step:
            # 新任务不接管同名的外部分支；重新 setup 可复用自己登记的分支。
            if current and (step.get("new_entry") or (not entry.get("attached_once") and not exists)):
                stop(f"{name}: 同名任务分支已存在，请选择其他任务名。")
            step["before"] = current or entry["base"]
        elif current and current != step["before"] and not exists:
            stop(f"{name}: 任务分支已移动，停止恢复。")
        return
    if not exists:
        stop(f"{name}: 工作副本不存在，请检查任务记录。")
    if kind == "commit":
        step.setdefault("before", fingerprint(target))
        return
    if dirty(target):
        stop(f"{name}: 任务有未提交改动，先执行 commit。")
    if kind in ("clean", "cleanup") and read(target, "status", "--porcelain",
            "--untracked-files=all", "--ignored", "--ignore-submodules=none"):
        stop(f"{name}: 工作副本仍有文件（含忽略文件），请人工整理后再清理。")
    if kind in ("merge", "clean"):
        destination = ref(source, entry["target_branch"])
        if kind == "clean":
            if not destination or not ancestor(source, current, destination):
                stop(f"{name}: 任务提交尚未合并，保留任务工作副本。")
        elif not destination or not ancestor(source, current, destination):
            if dirty(source):
                stop(f"{name}: 原工作区有未提交改动，整理后再合并。")
            if not destination or branch(source) != entry["target_branch"]:
                stop(f"{name}: 原工作区需切回任务启动时的分支 {entry['target_branch']}。")
            if not ancestor(source, destination, current):
                stop(f"{name}: 原分支已有其他提交，请先处理分支分歧。")
        step.setdefault("target_sha", destination)
    step.setdefault("before", current)


def apply_step(task, name, step):
    op = task["operation"]
    kind = op["kind"]
    root = Path(task["root"])
    before = step["before"]
    if name == "@parent":
        source = common_dir().parent
        exists = attached(source, root, task["branch"])
        if kind == "attach":
            current = ref(source, task["branch"])
            if current not in (None, before):
                stop("父仓任务分支已移动。")
            if not exists:
                if current:
                    git(source, "worktree", "add", str(root), task["branch"])
                else:
                    root.parent.mkdir(exist_ok=True)
                    git(source, "worktree", "add", "-b", task["branch"], str(root), before)
            return head(root)
        if ref(source, task["branch"]) != before:
            stop("父仓任务分支已移动，停止清理。")
        if exists:
            if head(root) != before or read(root, "status", "--porcelain",
                                           "--ignore-submodules=all", "--ignored"):
                stop("Max 父仓有未提交文件或版本已变化，停止清理。")
            for name in projects():
                path = root / name
                if path.is_symlink() or (path.exists() and (not path.is_dir() or any(path.iterdir()))):
                    stop(f"{path}: 目录仍有内容，停止清理父仓。")
            # Git 不允许普通 remove 移除包含 submodule 的父仓。
            git(source, "worktree", "remove", "--force", str(root))
        elif root.exists():
            stop("父仓路径仍存在，请人工检查。")
        return before
    entry = task["repos"][name]
    source, target = Path(entry["source"]), root / name
    current = ref(source, entry["branch"])
    exists = attached(source, target, entry["branch"])
    if kind == "attach":
        if exists:
            if current != before:
                stop(f"{name}: 任务分支已移动，停止恢复。")
        elif current == before:
            git(source, "worktree", "add", str(target), entry["branch"])
        elif current is None:
            git(source, "worktree", "add", "-b", entry["branch"], str(target), before)
        else:
            stop(f"{name}: 任务分支已移动，停止恢复。")
        entry["attached_once"] = True
        return head(target)
    if kind == "commit":
        if not exists or fingerprint(target) != step.get("staged", before):
            stop(f"{name}: 提交前的版本或内容已变化（可能已提交），请人工检查；不会重复提交。")
        if before["dirty"]:
            git(target, "add", "--all")
            step["staged"] = fingerprint(target)
            mark(task, name, step, "running", phase="staged")
            git(target, "commit", "-m", op["message"])
        else:
            print(f"{name}: 没有待提交文件。", flush=True)
        return head(target)
    if current != before:
        stop(f"{name}: 任务分支已移动，停止操作。")
    if kind == "merge":
        destination = ref(source, entry["target_branch"])
        expected = step["target_sha"]
        if not exists or dirty(target):
            stop(f"{name}: 任务工作副本变化，停止合并。")
        # 此仓上次已快进但进程在落盘前中断，可识别确切的结果。
        if destination == before and step.get("phase") == "merging":
            return before
        if destination != expected:
            stop(f"{name}: 目标分支已移动，停止合并。")
        if not ancestor(source, before, destination):
            if branch(source) != entry["target_branch"] or head(source) != expected or dirty(source):
                stop(f"{name}: 原工作区已变化，停止合并。")
            mark(task, name, step, "running", phase="merging")
            if (ref(source, entry["branch"]) != before
                    or ref(source, entry["target_branch"]) != expected
                    or branch(source) != entry["target_branch"]):
                stop(f"{name}: 合并前引用已移动，停止合并。")
            git(source, "merge", "--ff-only", before)
            if ref(source, entry["target_branch"]) != before:
                stop(f"{name}: 合并后目标分支异常，请人工检查。")
        return ref(source, entry["target_branch"])
    if kind == "clean" and ref(source, entry["target_branch"]) != step["target_sha"]:
        stop(f"{name}: 目标分支已移动，停止清理。")
    if exists:
        if read(target, "status", "--porcelain", "--untracked-files=all",
                "--ignored", "--ignore-submodules=none"):
            stop(f"{name}: 工作区有未提交或忽略文件，停止清理。")
        git(source, "worktree", "remove", str(target))
    elif target.exists() and any(target.iterdir()):
        stop(f"{name}: 工作副本路径仍有文件，请人工检查。")
    return before


def execute(task):
    op = task["operation"]
    steps = op["steps"]
    op["state"] = "running"
    save(task)
    name = None
    try:
        # 全体预检后才修改任何仓；恢复时保留原操作的 refs/内容快照。
        for name, step in steps.items():
            if step["state"] == "done" or step.get("prepared"):
                continue
            mark(task, name, step, "running", phase="preflight")
            preflight(task, name, step)
            step["prepared"] = True
            mark(task, name, step, "pending", phase="prepared")
        for name, step in steps.items():
            if step["state"] == "done":
                continue
            mark(task, name, step, "running")
            mark(task, name, step, "done", phase="finished", sha=apply_step(task, name, step))
        op["state"] = "done"
        task["active"] = op["kind"] not in ("clean", "cleanup")
        save(task)
    except (RuntimeError, OSError, subprocess.CalledProcessError, KeyboardInterrupt) as error:
        op["state"] = "failed"
        if name is not None:
            mark(task, name, steps[name], "failed", error=str(error) or "进程中断")
        report(task)
        raise
    report(task)


def start(args):
    primary = common_dir().parent
    if ROOT != primary:
        stop("start 从 Max 主工作区执行；Codex 创建的 worktree 使用 setup。")
    task_branch = f"codex/max/{args.name}"
    git(ROOT, "check-ref-format", "--branch", task_branch, capture=True)
    target = primary / ".worktrees" / args.name
    if target.exists() or load(target) or ref(ROOT, task_branch):
        stop("任务目录、记录或分支已存在；请使用 recover 或选择其他任务名。")
    task = new_task(target, args.name, task_branch, True)
    begin(task, "attach", ["@parent", *selected(args, None)])
    print(f"任务目录：{target}", flush=True)


def setup(args):
    if ROOT == common_dir().parent:
        print("当前是 Max 主工作区；使用 start 创建任务，或在 Codex 中选择 Worktree。")
        return
    key = task_path(ROOT).stem
    task = current_task() or new_task(ROOT, key, f"codex/max/{key}", False)
    begin(task, "attach", selected(args, None))


def recover(args):
    task = find_task(args.name)
    if not pending(task):
        report(task)
        return
    if args.abandon:
        task["operation"]["state"] = "abandoned"
        save(task)
        report(task)
        return
    execute(task)


def commit(args):
    task = require_task()
    begin(task, "commit", selected(args, task), message=args.message)


def merge(args):
    task = require_task()
    begin(task, "merge", selected(args, task))


def cleanup(args):
    task = current_task()
    if task and task["active"]:
        begin(task, "cleanup", list(task["repos"]))


def clean(args):
    task = require_task()
    # 父仓文件必须在移除任何子仓工作副本前检查。
    if parent_dirty(ROOT, ignored=task["owned_parent"]):
        stop("Max 父仓有未提交文件，先整理后再清理。")
    names = list(task["repos"])
    if task["owned_parent"]:
        names.append("@parent")
    begin(task, "clean", names)


def diff(args):
    task = current_task()
    if task and not task["active"]:
        stop("任务工作副本已清理，提交保留在各子仓任务分支。")
    for name in selected(args, task):
        repo = ROOT / name
        check_repo(repo)
        base = task["repos"][name]["base"] if task else "HEAD"
        print(f"\n=== {name} | 相对 {base[:12]} ===", flush=True)
        git(repo, "--no-pager", "diff", "--binary", base, "--")
        files = read(repo, "ls-files", "--others", "--exclude-standard", "-z")
        for file in files.split("\0"):
            if file:
                result = git(repo, "--no-pager", "diff", "--no-index", "--binary",
                             "--", "/dev/null", file, check=False)
                if result.returncode not in (0, 1):
                    stop(f"{name}: 无法读取新增文件 {file}。")


def combination(task, names):
    root = Path(task["root"])
    result = {}
    for name in names:
        entry = task["repos"][name]
        if not attached(Path(entry["source"]), root / name, entry["branch"]):
            stop(f"{name}: 工作副本未挂接。")
        result[name] = fingerprint(root / name)
    return result


def validate_config(task, config):
    if not isinstance(config, list) or not config:
        stop("验证配置必须是非空 JSON 数组。")
    ids = set()
    for check in config:
        if not isinstance(check, dict):
            stop("每项检查必须是 JSON 对象。")
        name, repos, cwd, argv = (check.get(k) for k in ("name", "repos", "cwd", "argv"))
        if (not isinstance(name, str) or not name or name in ids
                or not isinstance(repos, list) or not repos
                or not all(isinstance(r, str) and r in task["repos"] for r in repos)
                or len(set(repos)) != len(repos)
                or cwd not in ["@task", *repos]
                or not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) and a for a in argv)):
            stop("检查须有唯一 name、已加入任务的 repos、cwd（参与仓或 @task）及 argv。")
        ids.add(name)


def verify(args):
    task = require_task()
    if pending(task):
        stop("有未完成的 Git 操作，请先 recover。")
    if args.config:
        config = json.loads(Path(args.config).read_text())
        validate_config(task, config)
        task["checks"] = [{"config": item, "state": "not-run"} for item in config]
    checks = task.get("checks", [])
    if args.configure_only:
        if not args.config:
            stop("--configure-only 需要 --config。")
        save(task)
        show_checks(task)
        return
    if not checks:
        stop("验证未配置：先执行 verify --config <JSON 文件>。")
    for check in checks:
        check["state"] = "not-run"
        check.pop("versions", None)
        check.pop("returncode", None)
        check.pop("error", None)
    save(task)
    failed = False
    for check in checks:
        config = check["config"]
        root = Path(task["root"])
        cwd = root if config["cwd"] == "@task" else root / config["cwd"]
        try:
            versions = combination(task, config["repos"])
        except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
            check.update(state="failed", error=str(error))
            save(task)
            failed = True
            continue
        check.update(state="running", versions=versions)
        save(task)
        print(f"验证 {config['name']} | {config['repos']} | {config['argv']}", flush=True)
        try:
            result = run(config["argv"], cwd=cwd, check=False)
            check.update(state="passed" if result.returncode == 0 else "failed",
                         returncode=result.returncode)
        except OSError as error:
            check.update(state="failed", error=str(error))
        try:
            if combination(task, config["repos"]) != versions:
                check["state"] = "stale"
        except (RuntimeError, OSError, subprocess.CalledProcessError):
            check["state"] = "stale"
        save(task)
        failed |= check["state"] != "passed"
    show_checks(task)
    if failed or any(check["state"] != "passed" for check in checks):
        stop("存在未通过或已失效的检查。")


def show_checks(task):
    checks = task.get("checks", [])
    if not checks:
        print("验证：未配置")
    for i, check in enumerate(checks, 1):
        config = check["config"]
        state = check["state"]
        versions = check.get("versions")
        if versions:
            try:
                if combination(task, config["repos"]) != versions:
                    state = "stale"
            except (RuntimeError, OSError, subprocess.CalledProcessError):
                state = "stale"
        if state == "stale" and check["state"] != "stale":
            check["state"] = "stale"
            save(task)
        labels = {"not-run": "未运行", "running": "中断/未完成", "passed": "通过",
                  "failed": "失败", "stale": "已失效"}
        print(f"检查 {i}. {config['name']}：{labels[state]} | {config['repos']} | "
              f"cwd={config['cwd']} | argv={config['argv']}")
        if "returncode" in check:
            print(f"  退出码：{check['returncode']}")
        if check.get("error"):
            print(f"  错误：{check['error']}")
        if versions:
            for name, version in versions.items():
                print(f"  {name}: {version['sha']} "
                      f"{'含未提交修改（非提交组合验收）' if version['dirty'] else '干净'}")


def associate_pr(args):
    task = find_task()
    if args.repo not in task["repos"]:
        stop("该仓未加入任务。")
    from urllib.parse import urlsplit
    url = urlsplit(args.url)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        stop("请提供不含凭据、查询参数或片段的 HTTPS PR URL。")
    task["repos"][args.repo]["pr"] = args.url
    save(task)


def show_pr(entry, remote=False):
    url = entry.get("pr")
    if not url:
        return
    status = "PR 未知 / CI 未知"
    # 仅显式查询；本地 merge 不能代表托管端的状态。
    if remote and url.startswith("https://github.com/"):
        try:
            result = run(["gh", "pr", "view", url, "--json", "state,statusCheckRollup"],
                         check=True, capture_output=True, text=True, timeout=20)
            info = json.loads(result.stdout)
            checks = info.get("statusCheckRollup") or []
            outcomes = [c.get("conclusion") or c.get("state") or c.get("status") for c in checks]
            if any(o in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STALE") for o in outcomes):
                ci = "失败"
            elif outcomes and all(o in ("SUCCESS", "NEUTRAL", "SKIPPED") for o in outcomes):
                ci = "通过"
            elif any(o in ("PENDING", "QUEUED", "IN_PROGRESS", "EXPECTED", "REQUESTED", "WAITING") for o in outcomes):
                ci = "未完成"
            else:
                ci = "未知"
            status = f"PR {info.get('state', '未知')} / CI {ci}"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    print(f"  PR: {url} | {status}")


def show_task(task, remote=False, names=None):
    print(f"任务：{task['name']}，{'活动/待恢复' if task['active'] else '已清理'}")
    report(task)
    for name in names if names is not None else task["repos"]:
        entry = task["repos"][name]
        source, target = Path(entry["source"]), Path(task["root"]) / name
        print(f"\n=== {name} | {entry['branch']} ===", flush=True)
        print(f"  base={entry['base']} target={entry['target_branch'] or 'detached HEAD'}")
        try:
            current = ref(source, entry["branch"])
            destination = ref(source, entry["target_branch"])
            print(f"  任务 SHA={current} 目标 SHA={destination}")
            if current and destination:
                print("  本地目标分支：" + ("包含任务提交" if ancestor(source, current, destination)
                                             else "尚未包含任务提交"))
            if current:
                print(f"任务提交：{read(source, 'rev-list', '--count', entry['base'] + '..' + current)}")
            if attached(source, target, entry["branch"]):
                print(f"  已挂接：{target}")
                print(dirty(target) or "工作区干净")
            else:
                print("  未挂接")
        except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
            print(f"  工作副本异常：{error}")
        for kind, step in entry["operations"].items():
            print(f"  {kind}: {step['state']} / {step.get('phase', '-')} / SHA={step.get('sha', '-')}")
        show_pr(entry, remote)
    show_checks(task)


def summary(args):
    if args.name is not None or current_task():
        show_task(find_task(args.name), args.remote)
    else:
        for path in sorted((common_dir() / "max-tasks").glob("*.json")):
            show_task(load(Path(json.loads(path.read_text())["root"])), args.remote)


def status(args):
    task = current_task()
    print(f"Max: {ROOT}", flush=True)
    print("父仓 worktrees：", flush=True)
    git(ROOT, "worktree", "list")
    if task:
        show_task(task, names=selected(args, task))
        return
    for path in sorted((common_dir() / "max-tasks").glob("*.json")):
        item = json.loads(path.read_text())
        if item["active"]:
            print(f"任务 {item['name']}: {item['root']}", flush=True)
    for name in selected(args, None):
        repo = ROOT / name
        check_repo(repo)
        print(f"\n=== {name} | {branch(repo) or 'detached HEAD'} | {head(repo)} ===", flush=True)
        git(repo, "worktree", "list")
        print(dirty(repo) or "工作区干净", flush=True)


def main():
    global PARENT_COMMON
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("start", "创建 Max 任务 worktree"), ("setup", "初始化 Codex worktree 的子仓"),
        ("status", "查看各仓状态和任务"), ("diff", "查看完整跨仓差异"),
        ("commit", "按仓提交任务改动"), ("merge", "快进合并到原开发分支"),
    ]:
        command = commands.add_parser(name, help=help_text)
        if name == "start":
            command.add_argument("name", help="任务名")
        if name == "commit":
            command.add_argument("-m", "--message", required=True)
        command.add_argument("repos", nargs="*", metavar="REPO")
    commands.add_parser("clean", help="合并后清理任务工作副本，保留分支")
    commands.add_parser("cleanup", help="Codex 清理钩子：移除干净的子仓工作副本，保留分支")
    command = commands.add_parser("recover", help="恢复上次未完成的 Git 操作")
    command.add_argument("name", nargs="?", help="从主工作区恢复脚本创建的任务")
    command.add_argument("--abandon", action="store_true", help="仅放弃操作记录，不回滚 Git")
    command = commands.add_parser("summary", help="任务摘要、版本、验证和 PR 状态")
    command.add_argument("name", nargs="?")
    command.add_argument("--remote", action="store_true", help="显式查询 GitHub PR/CI")
    command = commands.add_parser("verify", help="运行任务检查")
    command.add_argument("--config", help="JSON 检查配置文件")
    command.add_argument("--configure-only", action="store_true", help="仅登记检查，不执行")
    command = commands.add_parser("pr", help="关联已有 PR URL（不创建 PR）")
    command.add_argument("repo")
    command.add_argument("url")
    args = parser.parse_args()
    handlers = {"start": start, "setup": setup, "status": status, "diff": diff,
                "commit": commit, "merge": merge, "clean": clean, "cleanup": cleanup,
                "recover": recover, "summary": summary, "verify": verify, "pr": associate_pr}
    PARENT_COMMON = common_dir()
    with contextlib.ExitStack() as stack:
        stack.enter_context(lock(PARENT_COMMON))
        # 同一个父仓的所有脚本串行；子仓共享 Git 目录也加锁，防止跨父仓操作。
        directories = set()
        for name in projects():
            repo = PARENT_COMMON.parent / name
            if repo.is_dir() and (repo / ".git").exists():
                check_repo(repo)
                directories.add(common_dir(repo))
        for directory in sorted(directories - {PARENT_COMMON}):
            stack.enter_context(lock(directory))
        handlers[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError, KeyboardInterrupt) as error:
        sys.exit(str(error) or "操作中断")
