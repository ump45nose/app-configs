# Max 多仓工作区

`max` 是父仓库，各工程通过 Git submodule 保持独立历史。父仓库记录工程的远端地址和当前提交版本。

开发导航见 [AGENTS.md](./AGENTS.md)，外部项目的附加说明按其中的规则读取。

## 工程

| 目录 | 工程 |
| --- | --- |
| `aide-detective` | AIDE Detective |
| `beluga` | Beluga |
| `magic-code-server` | Magic Code Server |
| `magic-link` | Magic Link |
| `magic-workspace` | Magic Workspace，包含自身的 submodule |
| `mermaid` | Mermaid |
| `official-toolkit` | Official Toolkit |
| `orca` | Orca |
| `sandking` | Sandking |

远端地址见 [.gitmodules](./.gitmodules)。

## 新克隆

为父仓配置并推送远端后，可以克隆整个工作区：

```sh
git clone <max-父仓地址>
cd <max-父仓目录>
git submodule update --init
```

已有父仓克隆可以初始化子仓：

```sh
git submodule update --init
```

新克隆的子仓通常处于 detached HEAD。任务仍可从这个 HEAD 开始，但没有可供 `merge` 使用的原分支。需要本地合并时，先在原仓选择明确的开发分支（例如 `git -C orca switch <已有开发分支>`，或经确认从当前提交创建分支），核对 HEAD 和工作区后再创建任务。任务起点是原仓当前 HEAD，**不是父仓 gitlink**；不会自动 fetch、切分支或同步远端。

需要初始化 `magic-workspace` 内部的子仓时，在该工程内执行：

```sh
git -C magic-workspace submodule update --init --recursive
```

`beluga` 当前提交含有 `.worktrees/remove-parent-code` Git 链接，但没有对应的 `.gitmodules` 配置。在该工程修正之前，从 `max` 执行全量 `--recursive` 操作会在 `beluga` 处失败。

## 日常开发

### 跨仓任务

Codex 中选择 **Worktree** 和 **Max 跨仓开发** 环境。新 worktree 会从各原仓当前 HEAD 创建独立子仓工作副本和任务分支；原目录的未提交修改留在原处。首次初始化只处理 9 个顶层子仓。嵌套子仓不会自动建立任务 worktree、提交、合并或清理；在对应仓内独立处理。未初始化的顶层子仓会阻止操作，而不会退回到父仓执行 Git。

只涉及部分工程时，在 Max 主目录创建任务：

```sh
python3 scripts/max-git.py start fix-workspace orca magic-link
cd .worktrees/fix-workspace
```

打开输出的任务目录继续开发，在该目录内执行：

```sh
python3 scripts/max-git.py status
python3 scripts/max-git.py diff
python3 scripts/max-git.py summary
python3 scripts/max-git.py commit -m "fix: workspace lifecycle"
python3 scripts/max-git.py merge
python3 scripts/max-git.py clean
```

- `setup <子仓...>`：向当前 worktree 加入子仓。重复执行会复用已登记工作副本；若上次操作中断，先恢复。
- `status`：按仓查看 worktree、分支、任务提交数和工作区状态；从主目录执行也会列出运行中的任务。
- `diff`：展示任务启动以来的已提交、已暂存、未暂存和新增文件差异。
- `commit`：在各子仓任务分支提交，使用同一提交说明；可追加子仓名限制范围。
- `merge`：先检查所选原仓，再快进合并到启动任务时的开发分支。原仓有未提交修改、分支切换或提交分歧时，整理后再执行。
- `clean`：确认任务已合并且工作区干净后移除工作副本，保留任务分支。脚本创建的父仓 worktree 一并移除；Codex 创建的父仓由 Codex 管理。

[environment.toml](./.codex/environments/environment.toml) 配置了跨仓状态、差异、提交、合并、清理、摘要、恢复和验证操作入口。脚本不调用模型。交互提交入口通过终端读取提交说明。当前归档只验证了命令行及配置语法，未实测 Codex 实际环境中的 setup/cleanup 钩子调度、操作栏显示、交互输入及原生 Git 面板行为；不代表已安装或部署。

Codex 清理钩子使用 `cleanup`：仅移除干净的子仓工作副本，始终保留子仓任务分支。清理前先提交；不要用原生 Handoff 搬运跨仓任务。任务记录保存在父仓 Git 公共目录的 `max-tasks/`，不会进入源码提交。

父仓原生 Git 操作针对父仓和 gitlink（不是对子仓文件批量提交或合并）；脚本 diff 展示各任务子仓相对启动 base 的文件级差异，包括未跟踪文件。原生 Handoff 不替代脚本的任务恢复。脚本不更新父仓 gitlink，也不推送远端；合并后如需固定版本，再按下面的方式更新父仓。

修改管理脚本后，在最后阶段运行 `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_max_git.py`。


### 任务状态和中断恢复

任务记录保存在父仓 Git 公共目录的 `max-tasks/` 下：包括每仓启动 base、目标分支、任务分支、操作前引用/内容、各阶段结果与完整 SHA，以及以前操作记录。摘要会检查实际 worktree 登记和分支，并显示失败/中断、已完成和未执行的仓库。旧格式任务可继续读取。

- 每次操作先持有父仓和共享子仓 Git 目录的排他锁；竞争立即拒绝，稍后重试。任务记录先写临时文件、同步再原子替换。锁只协调此脚本，不阻止用户直接运行 Git；不要并行手动修改同一任务或目标分支。
- 提交、合并、清理不是跨仓事务；已完成仓保留、不撤销。合并逐仓再次核对任务分支及目标 SHA、工作区干净状态，再对固定 SHA 执行快进；外部引用变化则停止。Git 自身负责单仓操作的锁，不能把外部 Git 操作与多仓任务变成跨仓原子事务。
- 失败后检查实际仓库与摘要，修复报错原因，再执行 `python3 scripts/max-git.py recover`。已完成的步骤不重复执行。脚本创建的任务即使父目录还没有创建或已经移除，也可以在主目录执行 `python3 scripts/max-git.py summary <任务名>` 和 `python3 scripts/max-git.py recover <任务名>`。
- 提交中断若 SHA 或待提交内容已变化（例如 Git 已提交但状态未落盘），恢复会阻止重复提交。检查实际提交和文件后，可显式运行 `recover --abandon` 结束本次操作记录（不撤销任何修改），再发起新操作。外部分支移动也必须先人工核对，不自动 reset、强推、删除分支或覆盖修改。
- `cleanup` 保留未合并任务分支，`clean` 则要求已合并；部分清理后摘要仍显示真实挂接情况。清理也会拒绝工作副本里的忽略文件，避免误删本地资料或构建产物。完成清理后，可以重新 setup 恢复已登记分支。恢复过程中不要手工删除 worktree 登记。

### 任务组合验证

检查由用户显式配置和运行，不与提交、合并或远端 CI 混为一谈。准备任务专用 JSON 文件（例如工作区内的 `checks.json`，命令和参与仓由任务决定）：

```json
[
  {"name": "orca 检查", "repos": ["orca"], "cwd": "orca", "argv": ["git", "diff", "--check"]},
  {"name": "两仓组合检查", "repos": ["orca", "magic-link"], "cwd": "@task", "argv": ["python3", "check-integration.py"]}
]
```

第二项命令是示例，需提供对应任务的真实组合检查脚本。配置仅执行明确提供的 argv，不自动运行任何项目命令；`@task` 表示任务父目录，否则 cwd 必须是参与仓之一。

```sh
python3 scripts/max-git.py verify --config checks.json --configure-only
python3 scripts/max-git.py verify
python3 scripts/max-git.py summary
```

也可用 `verify --config checks.json` 一次登记并执行。按数组顺序逐项执行（单项失败仍执行后续检查），记录命令、退出结果、每个参与仓的完整 SHA 和内容指纹。未配置、未运行、中断、失败、通过及失效分别显示。参与仓 HEAD、暂存区、已跟踪内容或非忽略新增文件变化都会使对应结果失效；含未提交修改的结果只代表当前工作副本，不代表某组已提交版本通过验证。检查运行中改变上述内容也会使结果失效。忽略文件（构建缓存等）、外部环境和未声明的依赖不属于指纹范围；嵌套子仓未提交内容会阻止指纹计算。组合检查须声明所有实际参与的顶层仓。

关联已有 PR 并查看状态：

```sh
python3 scripts/max-git.py pr orca https://github.com/example/project/pull/123
python3 scripts/max-git.py summary --remote
```

默认摘要不访问网络，PR/CI 显示未知；显式 `--remote` 用本机 gh 查询 GitHub PR 和检查状态，未安装、权限不足、连接失败或其他托管平台均显示未知。不创建 PR、不推送、不触发远端 CI、不自动合并远端 PR；本地快进也不代表远端 PR 合并或 CI 通过。

### 工程版本

进入对应工程，按该工程自己的规则修改、提交和推送。需要更新父仓记录的工程版本时，在 `max` 目录执行：

```sh
git add <工程目录>
git commit -m "chore: update submodule revision"
```

查看父仓及子仓状态：

```sh
git status
git submodule status
git submodule foreach 'git status --short'
```

## 现有目录

本次登记采用各工程当前的 HEAD，保留原有分支、未提交文件和 `.git` 位置。部分工程的 `.git` 还供其他 worktree 使用，因此保留现有布局。

父仓提交不会包含子仓的未提交修改。`git status` 中子仓显示 `modified content` 或 `untracked content` 时，进入该子仓查看详情。

`*-upstream-2026-10-10` 是现有工程的 worktree，保留在本地，不作为额外 submodule。

根目录现有的资料文件，以及 `aide-cli-prototype/`、`aide-interface-docs/`，尚未纳入父仓提交。
