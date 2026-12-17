# codex skill：让 Claude Code 把改代码的任务交给 GPT

记录日期：2026-12-16。这是一个 Claude Code 的用户级 skill。Claude 遇到改代码的任务（审查后的修复清单、功能、重构、补测试）和需要跑命令的检查（测试、构建、git 历史）时，调用本机的 OpenAI Codex CLI（`codex exec`，默认模型 GPT-6.3 Astra，推理等级 ultra）去做，再自己核对它的结果。它和 [agy skill](../agy-skill/README.md) 分工：长时间的只读审查和调研仍交给 agy（Gemini）。

审查和检查在 Codex 的只读沙箱里运行。改代码时，Codex 只在单独的 git worktree 里写，改完得到一份补丁，Claude 审查后，经用户同意才应用到工作区。

`codex/` 里的 skill 正文写给 Claude 看，用英文；这份说明写给人看。

## 推理等级 ultra 是什么

ultra 不是比 `max` 更深的推理，是 Codex 自己的别名。按 `codex debug models` 给出的模型目录和 Codex 的源码，对 GPT-6.3 Astra 它实际发送的是 `xhigh`，同时让主代理不经要求就派生子代理。能拆开的大任务适合 ultra；单个难题要最深的推理时，调用时加 `-Effort max`。

## 目录

| 路径 | 内容 |
| --- | --- |
| `codex/` | skill 本体，装好后就是 `~\.claude\skills\codex`：`SKILL.md`，`references/codex-cli.md`（Codex 命令行的实测笔记），`scripts/Invoke-Codex.ps1`（调用 Codex 的封装脚本） |
| `install.ps1` | 安装或更新 skill，并检查 Codex CLI 是否可用 |
| `tests/` | 封装脚本的回归测试：用 `fake-codex.js` 代替真的 Codex，不耗配额 |

## 前提

- Windows（在 Windows 11 上测试），PowerShell 7.3 或更高（`pwsh`）；skill 正文里的 worktree 流程要 7.4 或更高。封装脚本不能在 Windows PowerShell 5.1 下运行。
- 执行策略允许运行本地脚本。PowerShell 7 安装时自带的设置是 RemoteSigned（`Get-ExecutionPolicy` 查看），用 `git clone` 取得的脚本可以直接运行。若是从 GitHub 下载 ZIP 解压的，文件通常带有“来自 Internet”的标记，RemoteSigned 会拦下它们：先在解压出的目录里执行 `Get-ChildItem -Recurse -File | Unblock-File`。
- 已安装 Claude Code 和 git。
- 已安装 Node.js 和 Codex CLI（`npm install -g @openai/codex`，在 `codex-cli` 0.178.0 上测试），并已登录：执行 `codex login`，或在 `~\.codex\config.toml` 里配置模型提供方。`codex login status` 返回 0 即可。脚本依次找环境变量 `CODEX_EXE`、`codex.cmd` 旁边的 `node_modules\@openai\codex\bin\codex.js`、`PATH` 里的 `codex.exe`。
- 所配置的提供方能用 `gpt-6.3-astra`。用不了时，调用时用 `-Model` 换一个。
- 回归测试要用 `node.exe` 和 `git.exe`。

## 安装

新电脑上先克隆本仓库（已有则 `git pull`），再在仓库根目录执行：

```powershell
pwsh -NoProfile -File .\devai\codex-skill\install.ps1 -Test
```

脚本依次做这几件事，整个过程约 10 秒，其中回归测试约 8 秒：

1. 把 `codex\` 装到 `~\.claude\skills\codex`。装好后两边逐个文件一致，目标里多出的文件不保留；已是最新时什么都不改。
2. 目标已有其他版本时，旧版整个移到 `~\.claude\skill-backups\codex-<时间>-<随机>`。备份不放在 `skills` 目录下，免得 Claude Code 把它当成第二个 codex skill。新版先复制到备份目录里核对，无误才换上去，换上后再核对一次；中途出错或被 Ctrl+C 打断时，撤掉放了一半的新版，把旧版放回原处，放不回时脚本会说出它在哪。
3. 检查能否找到 Codex CLI、是否已登录、模型目录里有没有默认模型。缺什么只提示，不中断。模型目录是 Codex 自带的，所配置的提供方是否真的提供这个模型，要靠下面“验证”里的真实调用确认。
4. 带 `-Test` 时，对装好的封装脚本跑回归测试，74 项都要 PASS；有不通过的，脚本以退出码 1 结束。

装好后新开的 Claude Code 会话即可使用，已打开的会话通常也会自动读到新版本。`-Destination` 可以换安装目录，但不能为空或只有空格，也不能是盘符或共享的根目录。目标是空目录时直接换掉，不留备份。旧版里有文件正被占用（例如有终端停在这个目录里）时，安装报错退出，旧版留在原处，关掉占用后重跑即可。以下情况脚本不处理，报错退出：`~\.claude\skills\codex` 是指向别处的链接；目标目录里有内容却没有 `SKILL.md`（多半是 `-Destination` 写错了，脚本不把这样的目录移走）。

## 使用时会发生什么

- 子代理要用到保存的 Codex 会话。每轮成功后，脚本保存运行记录，再删除会话。可能要续跑时，从第一轮起加 `-KeepSession`，用 `-Resume <id>` 续跑，最后一轮省去 `-KeepSession`。失败时会话保留，不再需要时可单独用 `-DeleteSession <id>` 删除。
- 每次运行临时关掉 `config.toml` 里配置的 MCP 服务器，省内存和启动时间；配置文件本身不改。要保留时，调用时加 `-WithMcp`。
- 运行记录在 `%TEMP%\codex-runs` 下，每次一个目录，超过 7 天的在下次运行时删除。
- Windows 的 elevated 沙箱靠 ACL 授权，授权会一直留着：以前用 Codex 打开过的仓库，沙箱里的命令通常仍然写得进去。所以改代码一律在单独的 worktree 里进行，并用 `-ProtectRepo` 检查工作区在运行期间有没有被动过。这个检查看不到被 git 忽略的文件。
- 简报和 Codex 读到的文件，都会发给 `config.toml` 里配置的模型提供方。不要让它读密钥。

## 建议一起带到新电脑的设置

这几项不属于 skill，按需手工处理：

- `~\.codex\config.toml`：Codex 自己的配置（提供方、默认模型、沙箱、MCP 服务器）。里面有密钥，不要放进仓库。
- `~\.codex\AGENTS.md`：给 Codex 的全局规则，Codex 每次运行都会读。
- `~\.claude\CLAUDE.md` 里分配子代理的这一行。有了它，Claude 才会把改代码的任务交给 Codex，长时间的只读审查仍交给 agy：

  ```
  - 子代理：长任务、耗 token 多的独立任务（审查、调研、第二意见），通过 agy skill 交给 agy（Gemini 4 Neon XHigh），因为 Claude 子代理太慢。改代码（审查修复清单、功能、重构、补测试）和需要跑命令的检查（测试、构建、git 历史），通过 codex skill 交给 Codex（GPT-6.3 Astra，ultra）：它在独立的 git worktree 里改，改完由 Claude 审查补丁，我同意后再应用到工作区。短任务可以开 Claude 子代理或 workflow。
  ```

## 验证

- 回归测试（不耗配额，约 8 秒）：`pwsh -NoProfile -File .\devai\codex-skill\tests\run-fake-tests.ps1` 测仓库里的副本；加上 `-Script "$HOME\.claude\skills\codex\scripts\Invoke-Codex.ps1"` 测已安装的副本。临时文件都放在 `%TEMP%` 下的新目录里，测完删除。
- 真实调用一次（用少量配额，约 10 到 30 秒）：

  ```powershell
  & "$HOME\.claude\skills\codex\scripts\Invoke-Codex.ps1" '只回答一个数字：1+1 等于几？' -Effort low
  ```

  报告第一行是 `codex run: status=SUCCESS exit=0 ...` 即可。报告 `saved:` 行指向的运行目录里，`events.jsonl` 是 Codex 逐步输出的事件。

## 更新和卸载

- 更新：`git pull` 后重跑 `install.ps1`。
- 卸载：删除 `~\.claude\skills\codex`。旧版备份在 `~\.claude\skill-backups`，不需要时一并删除。

## 维护

skill 的开发副本在原电脑的 `~\.claude\skill-drafts\codex`，只有 skill 本体。修改时先改开发副本，再把 `SKILL.md`、`references\`、`scripts\` 同步到这里的 `codex\`，然后跑 `install.ps1 -Test`。回归测试只放在这里。`install.ps1` 里“安装 skill”这一步与 `devai\agy-skill\install.ps1` 逐行相同，只有名字不同：改其中一个时，另一个也照改。
