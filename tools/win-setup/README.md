# Windows 11 x64 换机

**尚未在干净的 Windows 11 电脑上做过首次真机安装。**

1. 本机使用 PowerShell 7.4 或更高版本。启动 Clash Verge，确认 WIN TUN 上游可用，双击 `导出安装包.cmd`，按提示输入两次至少 8 位的密码。导出时先在仓库的 `tools\` 下找安装程序，再查本机缓存，缺少的会经上游下载。
2. 用 U 盘或局域网把桌面的整个 `XQ一键安装包-年月日-时分` 文件夹复制到新电脑的本地磁盘。关闭所有 [TUN] 终端，普通用户双击包内的 `一键安装.cmd`，输入密码。若列出要覆盖的文件，核对后确认一次。全新安装通常有两次 UAC 提示，缺少合适的 PowerShell 7 时共三次。

安装程序随包携带。新电脑安装时需要网络连接，Windows 可能要为签名安装程序取得根证书，最后的公网验证也需要联网。请保留 Windows 11 自带的 WebView2，缺少时 Clash Verge 安装器会尝试联网。重启后手动启动 Clash Verge，再在新 PowerShell 窗口运行 `xq_wintun on`。

| 项目 | 恢复内容 | 不带走的内容 |
| --- | --- | --- |
| Clash Verge Rev | 本机已安装的版本、订阅配置、提供方缓存、节点选择。新电脑已有更新版本会保留 | 窗口位置、日志、源机安装盘。首次安装用默认目录，升级沿用目标机原目录 |
| WIN TUN | ProxiFyre、驱动、启动壳、托盘、规则、路由和已有的界面设置 | `direct` 路由背后的程序，默认 `v2rayn` 的 16880 端口需另行提供 |
| PowerShell 7 | 已有的 `Microsoft.PowerShell_profile.ps1` 和 `xq_common.ps1`。前者没有加载 `xq_local.ps1` 时会补上加载语句（末尾是数字签名等无法追加时给出提示），其余原样复制 | `xq_local.ps1`（只属于本机的命令，目标电脑已有的也不覆盖）、oh-my-posh 等外部程序。脚本中写死的路径需自行核对 |

- 浏览器或聊天程序传来的安装包可能带有下载标记。如果看到“Windows 已保护你的电脑”，确认是自己导出的可信副本后，点“更多信息”，再点“仍要运行”。
- 安装完成后可以删除整个安装包。包内含加密的私人配置，保留时请妥善存放。
- 若目标机安装了 Proxifier，安装器会用 `-StopProxifier` 结束 Proxifier 进程并停用其驱动。

包内的 `app\xq-config.enc` 含加密的订阅、密钥和个人脚本。密码与安装包分开保管，切勿提交安装包。只运行自己导出且传递过程可信的副本。清单可以查出复制损坏，不能证明来源。

## 遇到问题

- 只查看计划时，在包根目录运行 `pwsh -NoProfile -ExecutionPolicy Bypass -File .\app\setup.ps1 -Check`，需要 PowerShell 7.4 以上版本。
- 智能应用控制开启时会阻止未签名的启动壳和托盘。请先核对设备策略。端口占用时，按提示退出占用程序。网络盘或共享目录请先复制到本地。
- 新电脑没有签名安装程序所需的根证书时，先连接网络（无需代理），让 Windows 更新根证书，再重新运行安装。
- Windows 防火墙询问 `verge-mihomo` 时，若局域网或 WSL 需要访问这些端口，在相应的可信网络上允许访问。
- 预检、只读检查和取消安装均不写日志。开始安装后，进度、结果和处理建议会写入 `%LOCALAPPDATA%\xq-setup\setup-*.log`。排除问题后再双击安装。
- 原配置在同目录备份为 `.bak-时间戳`，旧控制脚本按 WIN TUN 的规则备份为 `xq_wintun.ps1.bak`。备份也含私人信息。重跑会保留后来选的正常节点。

## 更新与测试

升级本机的 Clash Verge 后，重新导出即可。本地没有对应版本的安装程序时，会从官方 GitHub 发布页下载，并核对 GitHub 公布的文件大小和 SHA-256。

更新其他安装程序时，从官方来源取得新版，核对文件大小、SHA-256 和签名，更新 [package.ps1](package.ps1) 中的对应条目，再重新导出。升级 PowerShell 时同步更新 `一键安装.cmd` 引用的文件名。升级驱动或 ProxiFyre 时，还要按 [WIN TUN 说明](../../WIKI/WIN_PROXIFYRE/README.md) 同步两份安装脚本。

在仓库根目录依次运行离线测试。

```powershell
pwsh -NoProfile -File .\tests\test_win_setup.ps1
pwsh -NoProfile -File .\tests\test_win_install.ps1
pwsh -NoProfile -File .\tests\test_win_proxifyre.ps1
```
