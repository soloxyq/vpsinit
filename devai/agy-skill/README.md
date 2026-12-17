# agy skill：让 Claude Code 把长任务交给 Gemini

记录日期：2026-12-14，2026-12-16 更新。这是一个 Claude Code 的用户级 skill。Claude 遇到审查代码、跨多个文件调研、第二意见这类长任务、耗 token 多的独立任务时，调用 Google 的 Antigravity CLI（`agy`，默认模型 Gemini 4 Neon XHigh）去做，再自己核对它的结论。审查和调研以只读方式运行。用户已允许 agy 写文件：改代码的任务交给它时直接放开写权限，但只在一次性目录或单独的 git worktree 里改，不动当前工作区，改完由 Claude 把 diff 给用户看。

封装脚本让 agy 以 stream-json 格式边做边输出事件，逐条存进运行目录的 `events.jsonl`：长任务在后台跑时能看到进度；agy 没给出最终回答就停下时，报告里给出它已经写出的部分。

每轮成功后，脚本保存运行记录，再删除 agy 会话。可能要追问时，从第一轮起加 `-KeepConversation`，用 `-Conversation <id>` 续问，最后一轮省去 `-KeepConversation`。失败时会话保留，不再需要时可单独用 `-DeleteConversation <id>` 删除。

`agy/` 里的 skill 正文写给 Claude 看，用英文；这份说明写给人看。

## 目录

| 路径 | 内容 |
| --- | --- |
| `agy/` | skill 本体，装好后就是 `~\.claude\skills\agy`：`SKILL.md`，`references/agy-cli.md`（agy 命令行的实测笔记），`scripts/Invoke-Agy.ps1`（调用 agy 的封装脚本） |
| `install.ps1` | 安装或更新 skill，并检查 agy 是否可用 |
| `tests/` | 封装脚本的回归测试：用 `fake-agy.cs` 编译出的假 agy 代替真的，不耗 Gemini 配额 |

## 前提

- Windows（在 Windows 11 上测试），PowerShell 7.2 或更高（`pwsh`）。封装脚本不能在 Windows PowerShell 5.1 下运行。
- 执行策略允许运行本地脚本。PowerShell 7 安装时自带的设置是 RemoteSigned（`Get-ExecutionPolicy` 查看），用 `git clone` 取得的脚本可以直接运行。若是从 GitHub 下载 ZIP 解压的，文件通常带有“来自 Internet”的标记，RemoteSigned 会拦下它们：先在解压出的目录里执行 `Get-ChildItem -Recurse -File | Unblock-File`。
- 已安装 Claude Code。
- 已安装 agy 并执行过 `agy login`，`agy login --status` 返回 0。脚本依次在环境变量 `AGY_EXE`、`PATH`、`%LOCALAPPDATA%\agy\bin\agy.exe` 里找 agy。
- 账号能用 `gemini-4-neon-xhigh`（`agy models` 列出可用模型）。用不了时，调用时用 `-Model` 换一个。
- 只有 `-Access Auto`（让 agy 在沙箱里执行命令）需要 Windows 11 24H2 或更高（据 agy 的更新日志）；默认的只读方式不需要。
- 回归测试要用 .NET Framework 4 自带的 `csc.exe`，Windows 10 和 11 都有。

## 安装

新电脑上先克隆本仓库（已有则 `git pull`），再在仓库根目录执行：

```powershell
pwsh -NoProfile -File .\devai\agy-skill\install.ps1 -Test
```

脚本依次做这几件事，整个过程约 35 秒，其中回归测试约 30 秒（不带 `-Test` 约 7 秒）：

1. 把 `agy\` 装到 `~\.claude\skills\agy`。装好后两边逐个文件一致，目标里多出的文件不保留；已是最新时什么都不改。
2. 目标已有其他版本时，旧版整个移到 `~\.claude\skill-backups\agy-<时间>-<随机>`。备份不放在 `skills` 目录下，免得 Claude Code 把它当成第二个 agy skill。新版先复制到备份目录里核对，无误才换上去，换上后再核对一次；中途出错或被 Ctrl+C 打断时，撤掉放了一半的新版，把旧版放回原处，放不回时脚本会说出它在哪。
3. 检查能否找到 agy、是否已登录、账号能否用默认模型。缺什么只提示，不中断。
4. 带 `-Test` 时，对装好的封装脚本跑回归测试，88 项都要 PASS；有不通过的，脚本以退出码 1 结束。

装好后新开的 Claude Code 会话即可使用，已打开的会话通常也会自动读到新版本。`-Destination` 可以换安装目录，但不能为空或只有空格，也不能是盘符或共享的根目录。目标是空目录时直接换掉，不留备份。旧版里有文件正被占用（例如有终端停在这个目录里）时，安装报错退出，旧版留在原处，关掉占用后重跑即可。以下情况脚本不处理，报错退出：`~\.claude\skills\agy` 是指向别处的链接；目标目录里有内容却没有 `SKILL.md`（多半是 `-Destination` 写错了，脚本不把这样的目录移走）。

## 建议一起带到新电脑的设置

这两项不属于 skill，按需手工复制：

- `~\.gemini\GEMINI.md`：agy 的全局规则，agy 会把它放在所有指令之前执行。原电脑的规则要求 agy 用中文回复和思考，skill 正文按这一点写；新电脑要有同样的表现，就复制这个文件。
- `~\.claude\CLAUDE.md` 里分配子代理的这一行。有了它，Claude 才会把长任务交给 agy，短任务仍可开 Claude 子代理：

  ```
  - 子代理：长任务、耗 token 多的独立任务（审查、调研、第二意见），通过 agy skill 交给 agy（Gemini 4 Neon XHigh），因为 Claude 子代理太慢。短任务可以开 Claude 子代理或 workflow。
  ```

## 验证

- 回归测试（不耗配额，约 30 秒）：`pwsh -NoProfile -File .\devai\agy-skill\tests\run-fake-tests.ps1` 测仓库里的副本；加上 `-Script "$HOME\.claude\skills\agy\scripts\Invoke-Agy.ps1"` 测已安装的副本。再加 `-Slow` 会多测一项硬性时限：假 agy 一直不退出，看封装脚本是否在 `-TimeoutMinutes` 加 3 分钟后连同它启动的进程一起结束，并返回 124，整个测试约 4 分钟。临时文件都放在 `%TEMP%` 下的新目录里，测完删除。
- 真实调用一次（用少量配额，约 10 秒）：

  ```powershell
  & "$HOME\.claude\skills\agy\scripts\Invoke-Agy.ps1" -Prompt '只回答一个数字：1+1 等于几？' -Model gemini-4-neon-high
  ```

  报告第一行是 `agy run: status=SUCCESS exit=0 ...` 即可。报告 `saved:` 行指向的运行目录里，`events.jsonl` 是 agy 逐步输出的事件。

## 更新和卸载

- 更新：`git pull` 后重跑 `install.ps1`。
- 卸载：删除 `~\.claude\skills\agy`。旧版备份在 `~\.claude\skill-backups`，不需要时一并删除。

## 维护

skill 的开发副本在原电脑的 `~\.claude\skill-drafts\agy`，比这里多一个 skill-creator 用的 `evals\`，不进仓库。修改时先改开发副本，再把 `SKILL.md`、`references\`、`scripts\` 同步到这里的 `agy\`，然后跑 `install.ps1 -Test`。
