# Linux 版 Codex CLI 与 app-server daemon 更新命令

参考 Windows 侧 [WIKI/WIN_PROXY/scripts/xq_common.ps1](../../WIKI/WIN_PROXY/scripts/xq_common.ps1) 的 `xq_codex_update`，提供适用于 Linux（Docker TUN / WSL TUN / VPS TUN）的独立 Bash 可执行命令 [xq_codex_update](xq_codex_update)。

## 特点

- **适配透明 TUN**：默认直接走系统路由（Docker TUN / WSL TUN / VPS TUN 无需传代理）；需要临时走显式代理时可传 `--proxy http://127.0.0.1:3066` 或 `--proxy socks5h://...`，仅作用于本次子进程。
- **双组件独立判断，绝不降级**：分别检查 npm 全局 `@openai/codex@latest` 与官方稳定版 daemon（主源 `releases.openai.com`，失败或无效版本标签自动回退 GitHub Releases）。本地版本高于发布版时保留本地版本。
- **校验与锁保护**：
  - 安装前用非阻塞 `flock` 检查 `~/.codex/packages/app-server-daemon/install.lock`，若官方后台自动更新器正在写入，立即拒绝并保留原进程与临时文件；
  - 强制 HTTPS，下载官方 `install.sh` 后按发布元数据校验 SHA-256（主源下载失败或摘要不符时自动回退备用源，两源均失败则中止执行）；
  - 使用官方托管环境变量（`CODEX_RELEASE=latest`、`CODEX_INSTALL_DAEMON_ONLY=1`、`CODEX_MANAGED_BY_NPM=1` 等），**保留官方 `latest` 自动更新通道**，不使用会固定版本的 `--from-cli`。
- **运行状态与安全重启**：
  - 仅在已安装的 daemon 新于运行中版本时询问是否重启（`[y/N]`，或传 `-y` 免交互）；daemon 未运行时不主动启动；
  - Linux 上 daemon 停止且遗留 `app-server-control.sock` 返回 `Connection refused` / `ENOENT` 时，交叉核对 `daemon.lock` 未被持有后才判为 `[未运行]`，其他报错保留脱敏摘要并标为运行状态未知。

## 安装与使用

复制到已在 `$PATH` 中的用户目录（如 `~/.local/bin`）：

```bash
install -m 0755 devai/codex-update/xq_codex_update ~/.local/bin/xq_codex_update
```

日常命令：

```bash
xq_codex_update --check          # 仅联网检查 CLI、daemon 包与运行状态（亦兼容 -Check）
xq_codex_update                  # 按需更新落后的组件，运行中 daemon 落后时询问重启
xq_codex_update -y               # 更新并在需要时自动重启运行中的 daemon
xq_codex_update --proxy http://127.0.0.1:3066 --check
```

## 离线回归测试

不联网、不改动真实 `~/.codex` 或全局 npm：

```bash
python3 -B devai/codex-update/tests/test_xq_codex_update.py
```
