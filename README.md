# vpsinit

自用服务器和自建服务的脚本、源码与部署记录。每个主题一份文档或一个目录，这里是入口。

| 文档 | 内容 |
| --- | --- |
| [vpsinit.md](vpsinit.md) | VPS 初始化脚本 `vps_setup.sh`，适用于 Debian 12+ / Ubuntu 22.04+：用法和 13 项功能的说明，包括 Root 密钥登录、UFW、Fail2ban、Swap、BBR、Docker、DNS 加固等 |
| [email.md](email.md) | 个人域名邮箱：用 MoeMail 和 Cloudflare 搭的网页邮箱。工作原理、日常使用、更新部署、换机器恢复和从零重建；源码在 `moemail/` |
| [WIKI/VPS_TUN/](WIKI/VPS_TUN/README.md) | Linux 主机上的用户级 TUN 代理：一键部署、便携安装包、验收和排错记录；也收着一份和 WSL_TUN 相同的 WSL 全流量代理部署记录，新装 WSL 看 WSL_TUN |
| [WIKI/WSL_TUN/](WIKI/WSL_TUN/README.md) | WSL 全流量代理：从零复现指南、开发工具配置、配套脚本和部署记录；已经装过的机器用其中的 `upgrade.py` 原地升级，不要再次运行首次安装器 |
| [WIKI/DOCKER_TUN/](WIKI/DOCKER_TUN/README.md) | Docker Ubuntu 开发容器的 TUN 代理：公网 TCP/UDP 和 DNS 走 SOCKS5，局域网直连，保留原 SSH 入口和家目录挂载；新机用 `install.sh` 首次部署，本机已有 `:checked` 镜像且容器名空闲时用 `~/docwork.sh` 新建，现有容器启停用 `docker start`/`restart`，保留容器内软件和配置重建用 `rebuild.sh`（仅换脚本文件用 `upgrade.sh`） |
| [WIKI/WIN_PROXY/](WIKI/WIN_PROXY/README.md) | Windows 11 PowerShell 7.3+ 窗口级代理与 npm 全局配置。通过 `xq_common.ps1` 单点管理代理环境变量、局部时区 `PST8PDT` 与语言还原，使用 `xq_codex_update` 检查或更新 Codex CLI 与 daemon；另附 `~/.npmrc` 独立全局 `prefix` 与 `npm 12+` 的 `allow-scripts` 白名单配置 |
| [WIKI/WIN_PROXIFYRE/](WIKI/WIN_PROXIFYRE/README.md) | Windows 11 原生单会话透明代理（PowerShell 7.3+、ProxiFyre 和 ETW 进程树）。不经 WSL、不建虚拟网卡、不改系统路由，只把 `xq_wintun shell`/`run` 派生的子孙进程树（含不认环境变量的裸 TCP + 裸 UDP）透明转发到本机 Karing SOCKS5 并阻断匹配进程 IPv6 防泄漏，宿主微信与游戏保持直连；含一键安装/验收/回退脚本与本机 6 项实测记录 |
| [tools/win-setup/](tools/win-setup/README.md) | Windows 11 x64 换机。在本机导出安装包（安装程序随包携带，个人配置加密），到另一台电脑双击安装，即可装好 Clash Verge、WIN TUN、托盘和 PowerShell 7，并恢复个人配置 |
| [WIKI/TUN方案对比.md](WIKI/TUN方案对比.md) | 上面三套 Linux TUN 方案与两套 Windows 原生代理方案的对比：各适合什么场景、怎样防直连、互相学到了什么、还有哪些待办 |
| [devai/agy-skill/](devai/agy-skill/README.md) | Claude Code 的 agy skill：把审查、调研、第二意见这类长任务交给 Google Antigravity CLI（Gemini 4 Neon XHigh），默认只读。换电脑时用其中的 `install.ps1` 安装，附不耗配额的回归测试 |
| [devai/codex-update/](devai/codex-update/README.md) | Linux 版 Codex CLI 与 `app-server daemon` 更新命令 `xq_codex_update`（参考 `WIKI/WIN_PROXY`）：适配 Docker/WSL/VPS 透明 TUN（支持可选 `--proxy`），双源查版本、SHA-256 校验官方 `install.sh`、`flock` 锁保护并保留 `latest` 自动更新通道，附 17 项离线回归测试 |

## VPS 初始化脚本：快速开始

用 root 登录 VPS，执行：

```bash
cd /root
git clone https://github.com/soloxyq/vpsinit.git
cd vpsinit
chmod +x vps_setup.sh
./vps_setup.sh
```

首次运行后会添加别名 `xqvinit`，重新登录后在任意目录输入它就能启动脚本。

运行前先读 [vpsinit.md](vpsinit.md)，尤其是这几处：

- 第 1 项“配置 Root 密钥登录”的**默认公钥是仓库作者的**，别人使用时要换成自己的公钥。
- 第 13 项“安装哪吒探针 Agent”的**默认面板是仓库作者的**，别人使用时要选自定义配置。
- 有 7 项会下载并运行第三方脚本，见 vpsinit.md 的“第三方脚本”一节。
