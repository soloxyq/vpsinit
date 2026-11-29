# 个人域名邮箱（MoeMail + Cloudflare）

用自己的域名收信的网页邮箱：先在网页里建一个地址（比如 `abc@7879710.xyz`），之后发到这个地址的邮件都能在 <https://mail.7879710.xyz> 登录查看。程序是开源项目 [MoeMail](https://github.com/beilunyang/moemail)，整套东西跑在 Cloudflare 上（Pages、D1、KV、Email Routing、Workers），不需要自己的服务器。

这份文档记录它平时怎么用、怎么更新、是怎么搭起来的，以及换机器或换账号时怎么恢复。

## 概览

| 项目 | 内容 |
| --- | --- |
| 网页端 | <https://mail.7879710.xyz> |
| 邮箱后缀 | `@7879710.xyz` |
| 登录方式 | 用户名加密码，没有启用 GitHub、Google 登录 |
| 注册 | 已关闭。站长（界面里的角色名是“皇帝”）可以随时重新打开 |
| 代码 | 本仓库的 `moemail/` 目录：上游 `beilunyang/moemail` 的提交 `5722ceb` 加本地改动 |
| 线上版本 | 见文末的[部署记录](#部署记录) |
| 首次部署 | 2026-11-26 |

## 工作原理

1. 发信方把邮件投给 `7879710.xyz` 的 MX，也就是 Cloudflare Email Routing。
2. Email Routing 的 catch-all 规则把这个域名下所有地址的来信都交给 `email-receiver-worker`。
3. 这个 Worker 按收件地址找对应的邮箱。找到了就解析邮件，把发件人、主题、纯文本正文和 HTML 正文写进 D1 数据库，附件存进 KV 命名空间 `moemail-attachments`。找不到的，也就是没在 MoeMail 里建过的地址，整封信原样转发到一个私人邮箱，附件跟着信走，MoeMail 里不留。
4. 网页端从 D1 读邮件。
5. `cleanup-worker` 每小时整点删除过期的邮箱和里面的邮件，每次最多 100 个；顺带检查一部分附件（16 小时轮完一遍），删掉对应邮件已经不存在的。

| Cloudflare 资源 | 名称 | 作用 |
| --- | --- | --- |
| Pages 项目 | `moemail` | 网页端和接口。Next.js 应用，用 next-on-pages 构建后跑在 Pages Functions 上；绑定 D1（`DB`）和两个 KV（`SITE_CONFIG`、`ATTACHMENTS`），运行时密钥只有 `AUTH_SECRET` 一个 |
| D1 数据库 | `moemail-db` | 账号和角色、邮箱、邮件、分享链接、API Key、Webhook |
| KV 命名空间 | `moemail-kv` | 站点配置，也就是“网站配置”和“Resend 发件服务配置”两个面板里的设置。目前写了“网站配置”的各项：默认角色、可用域名、管理员联系方式、最大邮箱数、注册开关，以及 Turnstile 的开关和两个 Key |
| KV 命名空间 | `moemail-attachments` | 收到的附件，每个附件一个键 `att/<邮件 ID>/<序号>`；文件名、大小等记在 D1 的 `message.attachments` 列里。绑定名 `ATTACHMENTS`，网页端和两个 Worker 都绑了 |
| Worker | `email-receiver-worker` | 收信。绑定 D1 和 `ATTACHMENTS`；变量 `FORWARD_TO` 是未注册地址的转发目标，写在工作目录的 `wrangler.email.json` 里，这个文件不进仓库 |
| Worker | `cleanup-worker` | 定时清理，cron 是 `0 * * * *`。绑定 D1 和 `ATTACHMENTS` |
| Email Routing | catch-all 规则 `MoeMail catch-all` | 把所有来信交给 `email-receiver-worker`，是这个域名上唯一的路由规则 |
| Email Routing | 目标地址（Destination addresses） | 账号级的已验证邮箱。Worker 只能转发到这里验证过的地址，`FORWARD_TO` 必须是其中之一 |
| DNS | `mail` 的 CNAME，指向 Pages 项目的 `pages.dev` 子域名，开代理 | 网页端的域名 |
| DNS | 根域名的 3 条 MX 和 SPF，以及 `cf2024-1._domainkey` 的 DKIM | 收信用，由 Email Routing 生成 |
| WAF 速率限制 | `MoeMail auth POST rate limit`（`http_ratelimit` 阶段） | 针对 `mail.7879710.xyz` 下 `POST /api/auth/*`（忽略大小写），单 IP 每 10 秒超过 6 次直接边缘返回 429 拦截 10 秒，替代已关闭的 Turnstile 防撞库且不消耗 Worker/D1 额度 |

这个域名上原有的转发规则已经全部删除。从 2026-11-27 起，没在 MoeMail 里建过的地址由收信 Worker 转发到私人邮箱；要让某个地址的信进 MoeMail，在 MoeMail 里建同名的“永久”邮箱。

## 日常使用

### 建邮箱和收信

1. 打开 <https://mail.7879710.xyz/zh-CN/login> ，用用户名和密码登录。
2. 在首页点“进入邮箱”，再点左边“我的邮箱”这一栏里、邮箱数量右边的“创建邮箱”。
3. 填邮箱名，也就是地址里 `@` 前面那段；点旁边的刷新图标可以随机生成一个。可选填一句“备注”（比如“GitHub”“云服务账单”，最多 100 字）。“有效期”选 1 小时、1 天、3 天或永久，默认选中“永久”。对话框下方会显示完整的地址。
4. 点“创建”。新邮箱出现在“我的邮箱”的列表里，点它就能看到收到的邮件。邮箱打开着的时候，新邮件大约每 10 秒自动刷出来；浏览器标签页切到后台时暂停刷新，切回来马上刷新一次。

几条要知道的规则：

- 发到建好的邮箱地址的信存进 MoeMail；发到其它地址的信原样转发到私人邮箱，附件跟着信走，MoeMail 里不保存。过期了、但还没被清理掉的邮箱，来信也按这样处理。信存不进 MoeMail 时（比如数据库出错）同样转发过去。转发失败（比如私人邮箱在 Email Routing 里的验证被取消了）时 Worker 会报错，Email Routing 的活动日志里能看到；这种情况下发信方是收到退信还是过后重试，没有实测。
- 要拿一个地址去注册网站，就用“永久”邮箱，也就是对话框默认选中的那一项。有效期建好以后不能改。选了短的，地址过期被清理之后，邮箱里的邮件就没有了；那个网站之后发来的信会按未注册地址转发到私人邮箱，这个地址还可能被别的有建邮箱权限的账号建走。
- 附件存在 KV 里，列在邮件头下方，点一下就下载；正文里内嵌的图片直接显示在正文中。用的是 Workers 免费套餐自带的额度：KV 总共 1 GB，每天 1000 次写入、1000 次删除，整个 Cloudflare 账号共用。所以每天最多存 600 个附件，全部附件合计最多 800 MB，单个附件最大约 25 MB，每封信最多存 20 个（名额不够时先存附件栏里的文件，再存正文里的内嵌图片）。没存下的附件显示“未保存”，邮件本身照收。
- 删除邮件、邮箱或账号时，附件一起删除。临时邮箱的附件比邮箱晚一小时到期，由 KV 自动删除；清理 Worker 每小时检查一部分，16 小时轮完一遍，删掉漏删的。
- 通过分享链接能看到的邮件，附件也能下载。
- 打开邮件时，如果认出了验证码，邮件头下面会显示“验证码 123456”，点一下就复制。只认“验证码”“code”这类字样附近的 4 到 8 位数字或字母数字组合，跳过年份、日期和金额；认不出就不显示。
- 邮件列表右上角的“清空邮件”删除这个列表里的全部邮件和附件，不能恢复。
- 有未读邮件的邮箱，在“我的邮箱”里显示未读数，超过 9 封显示“9+”；邮件列表里，未读的邮件加粗、左边带一个圆点。打开邮件就算读过，用 API Key 读取也算，通过分享链接看不算。邮件列表右上角的“全部已读”把这个邮箱的邮件都标成已读，包括往下翻才加载出来的旧邮件；点的那一刻还没显示出来的新邮件不算在内，仍然是未读。未读数大约每 30 秒刷新一次，来了新邮件、读了邮件之后会马上刷新。这个功能上线以前收到的邮件都算已读。
- 邮箱可以写备注（创建时填写，或打开邮箱后点中栏地址旁的铅笔图标修改/清空）。左栏邮箱第二行优先显示备注：永久邮箱只显示备注，临时邮箱在备注后面接到期时间。左栏搜索框按邮箱地址或备注过滤（防抖 300 毫秒），切回标签页时自动刷新一次；中栏搜索框在当前邮箱内按主题、发件人/收件人或正文搜索（收件箱只搜纯文本、不搜 HTML；发件箱正文存在 `html` 列，按 `html` 搜索；按回车或点“搜索”触发），搜索期间暂停 10 秒轮询并隐藏“全部已读”和“清空邮件”。手机端打开邮箱或邮件再返回时保留搜索词与筛选结果。
- 没有 IMAP、POP3、SMTP，只能在网页里看，或者用 API Key 通过接口读。
- 地址不区分大小写。
- 有效期到了的邮箱，会在之后整点的清理中连同里面的邮件一起被删除。
- 删除邮箱会同时删除里面的全部邮件和附件，不能恢复。
- 每个账号最多 30 个邮箱，站长不受限制。上限可以在“网站配置”里改。

### 收不到信时

1. 先确认收件地址的邮箱已经建好，而且没有过期。发到没建的地址的信转发到了私人邮箱，去那边找；建好邮箱以后，之后的信才进 MoeMail。
2. 在 Cloudflare 控制台看这个域名的 Email Routing：状态正常，catch-all 规则是启用的，并且指向 `email-receiver-worker`。
3. 看收信 Worker 的实时日志，然后让对方重发一封。这一步要在工作目录里做（见[代码放在哪](#代码放在哪)），先导出部署凭据（见[更新和部署](#更新和部署)的第 4 步），令牌要有 Workers Tail 的读权限：

   ```bash
   pnpm exec wrangler tail --config wrangler.email.json --format pretty
   ```

   - 出现 `Email processed: 发件人 -> 收件地址`：信已经存进数据库。这里的发件人是信封上的发件人，可能和邮件里显示的不一样，按收件地址找更可靠。带附件的信后面还有 `attachments stored 存下的个数/附件总数`。
   - 出现 `Email forwarded: 发件人 -> 收件地址`：没有这个邮箱，信已转发到私人邮箱。那边没收到的话，先看垃圾箱，再到 Email Routing 的“目标地址”里确认它还是已验证状态。
   - 出现 `Email not found: 收件地址`：没有这个邮箱，`wrangler.email.json` 里也没配 `FORWARD_TO`，信已丢弃。
   - 出现 `Failed to store email`：入库时出错，后面跟着错误信息。紧接着出现 `Email forwarded after store failure` 的话，这封信已经转发到私人邮箱。
   - 什么都没出现：信没有到 Worker，回到第 2 步查 Email Routing。

### 账号和角色

注册现在是关闭的。新注册的账号默认是“平民”，没有任何权限，点“进入邮箱”时会看到“权限不足”，要站长提升之后才能用。

| 角色 | 能做什么 |
| --- | --- |
| 皇帝（站长） | 全部：邮箱、Webhook、API Key、站点配置、管理用户；邮箱数量不限 |
| 公爵 | 邮箱、Webhook、API Key |
| 骑士 | 邮箱、Webhook |
| 平民 | 什么都不能做 |

站长只有一个：部署后第一个登录并访问 `/api/roles/init-emperor` 的账号。已经有站长之后，这个地址只会报错。

骑士和公爵可以创建这个域名下任何还没被占用的地址，所以这两个角色只给信得过的人。

### 给别人开账号

程序没有替别人建账号的功能，只能临时打开注册：

1. 站长登录后点右上角的头像进个人中心，在“网站配置”里打开“允许注册新账号”，点“保存配置”。过几十秒，登录页会出现“注册”页签。
2. 对方打开 <https://mail.7879710.xyz/zh-CN/login> ，在“注册”页签填用户名、密码和确认密码，点“注册”。用户名最长 20 个字符，只能用字母、数字、下划线和横杠；密码至少 8 位。注册后会自动登录，这时进邮箱会提示“权限不足”，是正常的。
3. 站长在个人中心的“角色管理”里找到这个账号，把它右边的下拉框从“平民”改成“骑士”，选完就生效，会提示“用户角色更新成功”。要让对方自己能建 API Key，就选“公爵”。
4. 对方刷新页面，就能进邮箱了。
5. 站长回到“网站配置”，关掉“允许注册新账号”，点“保存配置”。

### 忘了密码

记得旧密码的话，在个人中心的“修改密码”里改。改完以后，所有设备上已经登录的会话都会失效，要用新密码重新登录。

程序没有重置密码的功能，忘了密码时站长可以直接改数据库里的密码，改完同样会让已登录的会话失效。在工作目录里执行，先导出部署凭据（见[更新和部署](#更新和部署)的第 4 步，下面用到的 `getenv` 也在那里定义）：

```bash
IFS= read -rs -p '新密码（至少 8 位）: ' NEWPW; echo
h=$(printf '%s%s' "$NEWPW" "$(getenv AUTH_SECRET)" | openssl dgst -sha256 -binary | base64)
pnpm exec wrangler d1 execute moemail-db --remote --command "UPDATE user SET password='$h' WHERE username='<用户名>' RETURNING username"
unset NEWPW
```

新密码至少 8 位，短了登录时会被拒绝。输出的结果里出现这个用户名才算改到了；结果是空的，就是用户名写错了。这个办法在本机的测试实例上验证过，还没有在线上用过。

### 个人中心

点右上角的头像或用户名进入个人中心。站长能看到这些面板：

| 面板 | 用途 |
| --- | --- |
| 网站配置 | 新用户默认角色、邮箱域名、管理员联系方式、每个用户最大邮箱数、允许注册新账号、Cloudflare Turnstile（登录和注册时的人机验证，已关闭）。改完要点“保存配置” |
| Resend 发件服务配置 | 发信功能，没有启用 |
| 角色管理 | 调整其他账号的角色，删除用户 |
| Webhook 配置 | 收到新邮件时把内容发到一个 URL |
| API Key 管理 | 创建、停用和删除 API Key |

所有用用户名和密码登录的账号，在账号信息下面都有“修改密码”。

“网站配置”和“Resend 发件服务配置”存在 KV 里，保存后可能要过几十秒才生效；角色、Webhook 和 API Key 存在 D1 里，改了马上生效。

开了 Turnstile 以后，如果登录框一直过不了验证、登录不进去（比如 Turnstile 本身出了故障），在 Cloudflare 控制台的 KV 命名空间 `moemail-kv` 里把 `TURNSTILE_ENABLED` 改成 `false`，过几十秒就能不经验证登录，进去以后再在“网站配置”里处理。

### API Key

1. 进个人中心，在“API Key 管理”里点“创建 API Key”。
2. 填“密钥名称”，点对话框里的“创建 API Key”。
3. 把显示出来的密钥复制下来。它只显示这一次，有效期一年。

调用接口时把它放在请求头 `X-API-Key` 里。它只能用于邮箱相关的接口（`/api/emails` 下面的全部接口）和读取站点配置（`GET /api/config`），不能改站点配置，也不能管理用户、Webhook 和 API Key。它的权限跟着主人的角色走：主人被降成平民后，邮箱接口就都用不了了，只剩读取站点配置（`GET /api/config`）还能用。要彻底作废，在“API Key 管理”里停用或删除它。

接口列表见上游文档 `moemail/README.zh-CN.md` 的“OpenAPI”一节。

### 发信、Webhook 和分享链接

- 发信：在“Resend 发件服务配置”里填 Resend 的 API Key 并启用之后才能用，目前没有启用。
- Webhook：每个账号一个地址，只允许 `https://`，收到新邮件时把发件人、主题和正文 POST 过去（10 秒超时）。通知不带签名，失败了也不重试。
- 分享链接：邮箱或单封邮件可以生成不用登录就能看的链接，可以设有效期，也可以随时删除。

## 代码放在哪

| 位置 | 内容 |
| --- | --- |
| 工作目录 `~/moemail`，在部署机（平时做构建和部署的那台电脑）上 | 上游仓库的克隆加本地改动，本地改动都是未提交的修改。带真实的 `.env` 和生成出来的 `wrangler.json`、`wrangler.email.json`、`wrangler.cleanup.json`。改代码、构建、测试、部署都在这里做 |
| 本仓库的 `moemail/` | 工作目录的镜像，用工作目录里的 `scripts/sync-to-vpsinit.sh` 同步过来。`.env` 是脱敏副本；三个 `wrangler*.json` 带资源 ID，被 `.gitignore` 忽略，不入库 |

本仓库是公开的，真实的 `.env` 只留在工作目录里。两条规矩：

- 不要在仓库的 `moemail/` 里填真实密钥：`.env` 在这里是入库文件。
- 不要直接改仓库 `moemail/` 里的文件：每次同步都会用工作目录的内容把它整个覆盖，工作目录里没有的文件会被删掉。

## 更新和部署

下面的命令都在工作目录里执行。需要 Node.js（部署时用的是 22）、jq、curl 和 rsync。pnpm 通过 corepack 使用：`package.json` 的 `packageManager` 把版本固定在 9.15.9，corepack 会自动切换。新机器上先执行一次 `corepack enable`；Node.js 25 起不再自带 corepack，要先 `npm install -g corepack`。

```bash
# 1. 检查和构建，产物在 .vercel/output/static
pnpm exec tsc --noEmit
pnpm run lint
pnpm run build:pages

# 2. 本地回归：自动校验 .vercel/output 是否最新（缺失或改过代码忘构建时会自动重跑 build:pages），不连 Cloudflare
scripts/test/run-local.sh

# 3. 同步到本仓库（.env 自动脱敏），然后到仓库里提交
scripts/sync-to-vpsinit.sh

# 4. 导出部署凭据。.env 的写法是 KEY = "value"，不能直接 source
getenv() { sed -n -E "s/^$1[[:space:]]*=[[:space:]]*\"?([^\"]*)\"?[[:space:]]*\$/\1/p" .env | head -1; }
export CLOUDFLARE_API_TOKEN="$(getenv CLOUDFLARE_API_TOKEN)"
export CLOUDFLARE_ACCOUNT_ID="$(getenv CLOUDFLARE_ACCOUNT_ID)"

# 5. 部署网页端
pnpm exec wrangler pages deploy .vercel/output/static --branch main --commit-dirty=true

# 6. 线上验证：只发匿名请求，不带凭据，不改数据
scripts/test/live-verify.sh https://mail.7879710.xyz
```

第 6 步通过以后，再自己登录走一遍：进邮箱，给一个永久邮箱发封信，确认能收到。然后：

1. 删除旧部署，见[删除旧部署和回滚](#删除旧部署和回滚)。
2. 在文末的[部署记录](#部署记录)里加一行，提交。
3. 把提交推送到 GitHub。本仓库是公开的，涉及安全修复的提交要等线上部署并验证通过之后再推送。

几点说明：

- `--branch main` 不能省。工作目录是上游仓库的克隆，当前分支叫 `master`，而 Pages 项目的生产分支是 `main`；省掉的话 wrangler 会按 `master` 部署成预览版，线上不会更新。
- Cloudflare 的部署列表里显示的提交号是上游的 `5722ceb`，也就是工作目录的 git HEAD，不是本仓库的提交。线上对应本仓库的哪个提交，以部署记录为准。
- 部署网页端不会更新两个 Worker。改了 `workers/` 下的文件、两个 Worker 都引用的 `app/lib/attachments.ts`、收信 Worker 引用的 `app/lib/schema.ts`、`app/lib/webhook.ts`、`app/config/webhook.ts`，或者升级了它打包进去的 `drizzle-orm`、`postal-mime`，要另外部署：收信 Worker 用 `pnpm exec wrangler deploy --config wrangler.email.json`，清理 Worker 用 `pnpm exec wrangler deploy --config wrangler.cleanup.json`。本地测试里，附件与转发测试会直接调用收信 Worker 的代码，但不经过真的 Email Routing；部署收信 Worker 之后按[收不到信时](#收不到信时)的第 3 步开着日志收一封信确认。
- 数据库结构有变化时（合并上游，或者像 2026-11-27 加附件那样本地改了 `app/lib/schema.ts`），在部署网页端和两个 Worker 之前执行 `pnpm run db:migrate-remote`。新代码要读写新加的列，先部署代码会出错；旧代码不碰新列，先迁移没有影响。它直接改线上的数据库，执行前先读一遍新增的迁移 SQL，并做一份备份：`pnpm exec wrangler d1 export moemail-db --remote --output <路径>`。备份文件放在工作目录和本仓库以外的地方，里面有全部邮件。这条备份命令还没有实际用过。

### 删除旧部署和回滚

每次部署之后，旧部署仍然可以通过它自己的地址访问，用的还是线上的数据库。地址是 `https://<部署短 ID>.<项目的 pages.dev 子域名>`，子域名带一段随机后缀，在控制台的 Pages 项目页能看到。所以旧部署不要留着：修了安全问题的版本，验证通过后马上删旧部署；其它情况可以等自己登录确认没问题再删。

```bash
# 列出部署。Build 一栏链接的最后一段是完整部署 ID
pnpm exec wrangler pages deployment list --project-name moemail

# 删除一个旧部署（wrangler 3.93 没有对应的命令，直接调 API）
curl -s -X DELETE -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/pages/projects/moemail/deployments/<完整部署 ID>"
```

只删不在线上的部署。平时线上就是列表里最新的那条 Production 部署；在控制台回滚过，或者最新那次部署失败了，线上就不是它，以控制台 Pages 项目页上 Production 显示的那条为准。把 ID 粘进地址之前核对一下不是它。

新版本有问题时：

- 旧部署还在：在 Cloudflare 控制台 Pages 项目的 Deployments 列表里，对旧部署选 “Rollback to this deployment”（见[官方说明](https://developers.cloudflare.com/pages/configuration/rollbacks/)）。回滚不会撤销已经执行的数据库迁移。回滚以后，出问题的那个新部署还能通过它自己的地址访问，用的也是线上数据库；确认线上已经是回滚到的版本后，按上面的命令把它删掉。
- 旧部署已经删了：删掉的部署不能回滚，要在工作目录里撤掉出问题的那个提交，再重新构建部署。本地改动的历史在本仓库里，在工作目录里执行：

  ```bash
  git -C ~/WIKI/vpsinit show --binary <出问题的提交> -- moemail ':!moemail/.env' | git apply -p2 -R
  ```

  它只撤掉这一个提交的改动，前提是工作目录和本仓库的最新提交是同步的，也不动 `.env`。报错说明后面的提交又改过同样的地方，要手工改回去。不要把整个代码退回到某个旧提交：那之后的提交大多是安全修复，会跟着一起退掉。也不要把仓库里的 `moemail/` 整个复制回工作目录，那样会用脱敏的 `.env` 盖掉真实的。撤掉之后：
  - 这个提交改过 `package.json` 或 `pnpm-lock.yaml` 的话，先执行 `pnpm install --frozen-lockfile`，否则构建用的还是 `node_modules` 里的版本。
  - 从第 1 步重新构建、测试、部署。测试脚本是按撤掉之前的代码写的，撤掉的那部分会报失败；确认失败的只有这几项，再往下做。
  - 这个提交改过 `workers/` 或收信 Worker 引用的文件，网页端部署完还要重新部署对应的 Worker。
- 收信或清理 Worker 出了问题：网页端的回滚管不到它们。在工作目录里导出部署凭据，执行 `pnpm exec wrangler rollback --config wrangler.email.json` 退回上一个版本，清理 Worker 换成 `wrangler.cleanup.json`。这条命令没有实际用过。收信 Worker 坏着的时候，来信可能存不进数据库，要尽快退。
- 回滚或撤掉提交之后，在部署记录里加一行，写明做了什么。

### 部署用的令牌

在 Cloudflare 控制台的 API 令牌页创建自定义令牌，建议设过期时间。

- 日常更新：账户级的 Cloudflare Pages、Workers Scripts、D1、Workers KV Storage 四项 Edit。要看收信日志，再加 Workers Tail 的 Read。
- 用 API 改 DNS、邮件路由或 WAF 限速规则时：再给这一个域名加区域级的 DNS、Email Routing Rules、Zone Settings、Zone WAF 四项 Edit。在控制台里手动改的话不需要。

这两份清单是按官方文档和实际用到的接口整理的，还没有实测过。wrangler 报权限错误时，先补上 Account Settings、User Details、Memberships 三项 Read。

令牌的值只在创建时显示一次，之后查不回来。丢了就新建一个，并删掉旧的。新令牌填进工作目录 `.env` 的 `CLOUDFLARE_API_TOKEN`（不是仓库里那份），部署前照[更新和部署](#更新和部署)的第 4 步导出。

### 测试脚本

| 脚本 | 用途 | 说明 |
| --- | --- | --- |
| `scripts/test/run-local.sh` | 部署前的本地回归 | 启动前自动校验 `.vercel/output` 是否与当前源码及配置一致，缺失或过期时自动执行 `pnpm run build:pages` 重建（也可传 `FORCE_BUILD=1` 强制重建，或 `BUILD_MODE=check` 仅校验不自动构建）。它用 `wrangler pages dev` 在 127.0.0.1 起一个实例（D1 和 KV 都是本地模拟的），依次跑下面三个脚本，结束后自动清理。默认端口 8792，换端口用 `PORT=8795 scripts/test/run-local.sh`；只跑其中几个用 `SUITES="sec live attachments"` 里的名字，比如 `SUITES=attachments`。输出里的“已应用迁移数”和“本地模拟器故障重试 N 次”只是统计，不算失败 |
| `scripts/test/sec-suite.sh` | 安全和功能回归 | 只允许对本机实例运行，会注册测试账号、改站点配置。最后一行报告通过和失败的数量，失败数是 0 才算通过 |
| `scripts/test/attachments-suite.sh` | 附件与转发 | 由 `run-local.sh` 调用。它用 `email-harness.ts` 直接调用收信 Worker 的代码投递测试信（D1 和 KV 是同一个本地实例的），检查附件的保存、下载权限和响应头、未注册地址的转发，删除邮件、邮箱、账号时附件一起删掉，还有未读状态、邮件列表的总数和翻页（同一毫秒的邮件跨页时不重不漏） |
| `scripts/test/live-verify.sh <地址>` | 部署后的线上验证 | 只发匿名请求。它按仓库里最新的代码检查，并且假定注册已关闭、只有密码登录；线上不是最新版，或者这两项改了，对应的检查会报失败 |

### 合并上游的新版本

还没有合并过。下面是打算采用的做法，没有实际走过：

1. 在工作目录里执行 `git stash -u` 把本地改动收起来，`git pull` 拉上游，再 `git stash pop` 放回来，逐个解决冲突。`middleware.ts` 改得最多，冲突也会最多。解决时对照[相对上游的改动](#相对上游的改动)，那里列的都要保留。
2. 执行 `pnpm install`。看 `drizzle/` 里有没有新的迁移文件，有的话按上面说的先备份、再迁移。
3. 构建，跑 `scripts/test/run-local.sh`，然后照上面的步骤部署，两个 Worker 也重新部署一遍。
4. 在部署记录里记下新的上游提交号，并把文中写死的 `5722ceb` 都改成它：概览、“几点说明”，以及换一台机器维护第 1 步的 `git reset --hard 5722ceb`。

## 换一台机器维护

工作目录丢了或者要换机器时，线上不受影响。新机器上先装好 Node.js 22、git、jq、curl 和 rsync，执行一次 `corepack enable`（Node.js 25 起要先 `npm install -g corepack`），再把本仓库克隆下来：`git clone https://github.com/soloxyq/vpsinit.git ~/WIKI/vpsinit`。然后按下面的步骤恢复出一个和原来一样的工作目录，也就是上游克隆加未提交的本地改动：

```bash
REPO=~/WIKI/vpsinit        # 本仓库在这台机器上的位置

# 1. 克隆上游并退到当时的提交，再把本仓库的 moemail/ 盖上去。
#    三条用 && 连着：~/moemail 已经存在时克隆会失败，后面两条就不会执行。先把它挪开再来
git clone https://github.com/beilunyang/moemail.git ~/moemail &&
  cd ~/moemail && git reset --hard 5722ceb &&
  rsync -a "$REPO/moemail/" ~/moemail/

# 2. 编辑 ~/moemail/.env（不是仓库里那份）：删掉开头三行脱敏说明，
#    把 CLOUDFLARE_API_TOKEN、CLOUDFLARE_ACCOUNT_ID 和 AUTH_SECRET 的 "xxxxxx" 换成真实值

# 3. 装依赖
pnpm install --frozen-lockfile

# 4. 导出部署凭据（同“更新和部署”的第 4 步），然后从模板生成三个 wrangler 配置。
#    FORWARD_TO 填 Email Routing 目标地址里那个私人邮箱（未注册地址的来信转发到这里），它不写进仓库
FORWARD_TO=""
D1_ID=$(pnpm exec wrangler d1 list --json | jq -r '.[] | select(.name=="moemail-db") | .uuid')
KV_ID=$(pnpm exec wrangler kv namespace list | jq -r '.[] | select(.title=="moemail-kv") | .id')
ATT_ID=$(pnpm exec wrangler kv namespace list | jq -r '.[] | select(.title=="moemail-attachments") | .id')
if [ -n "$D1_ID" ] && [ -n "$KV_ID" ] && [ -n "$ATT_ID" ] && [ -n "$FORWARD_TO" ]; then
  for f in wrangler wrangler.email wrangler.cleanup; do
    jq --arg id "$D1_ID" '.d1_databases[0].database_name = "moemail-db" | .d1_databases[0].database_id = $id' "$f.example.json" > "$f.json"
  done
  jq --arg id "$KV_ID" --arg att "$ATT_ID" '.kv_namespaces[0].id = $id | .kv_namespaces += [{"binding": "ATTACHMENTS", "id": $att}]' wrangler.json > wrangler.json.tmp && mv wrangler.json.tmp wrangler.json
  jq --arg att "$ATT_ID" --arg to "$FORWARD_TO" '.kv_namespaces = [{"binding": "ATTACHMENTS", "id": $att}] | .vars = {"FORWARD_TO": $to}' wrangler.email.json > wrangler.email.json.tmp && mv wrangler.email.json.tmp wrangler.email.json
  jq --arg att "$ATT_ID" '.kv_namespaces = [{"binding": "ATTACHMENTS", "id": $att}]' wrangler.cleanup.json > wrangler.cleanup.json.tmp && mv wrangler.cleanup.json.tmp wrangler.cleanup.json
else
  echo "取不到 D1 或 KV 的 ID，或者没填 FORWARD_TO：先检查凭据和第一行。三个 wrangler 配置没有改"
fi
```

第 2 步的三个真实值从哪里来：

- `AUTH_SECRET`：从另存的那一份里取。它必须是原来的值，见[密钥](#密钥)。
- `CLOUDFLARE_API_TOKEN`：不用找回，按[部署用的令牌](#部署用的令牌)新建一个，再到 Cloudflare 的 API 令牌页删掉旧机器上用的那个。
- `CLOUDFLARE_ACCOUNT_ID`：在 Cloudflare 控制台域名概览页的 API 一栏能看到。

之后就可以照[更新和部署](#更新和部署)做了。几点注意：

- 同步脚本默认写到 `~/WIKI/vpsinit/moemail`。仓库不在这个位置时，把仓库里 `moemail` 子目录的完整路径作为第一个参数传给它。注意不是仓库根目录，也不是工作目录：脚本会用 `rsync --delete` 把目标目录变成工作目录的镜像，传错了会删掉目标里的其它文件。拿不准就先加 `DRY_RUN=1` 跑一遍，看它要改什么。
- 不要为了省事去跑上游的部署脚本 `scripts/deploy/index.ts`。它每次都会把 `.env` 文件里的 `AUTH_SECRET` 重新推到线上；`.env` 里还是 `xxxxxx` 的话，线上的会话密钥就变成了这个公开的值，所有账号的密码也立刻失效。
- 上游仓库哪天不在了，第 1 步改成直接复制 `$REPO/moemail` 也能构建和部署，只是工作目录不再是 git 仓库，没法用 git 合并上游。

## 从零部署

这一节用于在一个还没有这套资源的 Cloudflare 账号上重新搭一套，步骤是根据 2026-11-26 的操作整理的。搭出来的是一套空的系统，原来的账号和邮件不会跟过去。前提是域名已经托管在 Cloudflare。

同一个账号里只是换域名或加域名，不要用这一节，看后面的[同一个账号里换域名或加域名](#同一个账号里换域名或加域名)。

1. **准备令牌。** 见[部署用的令牌](#部署用的令牌)。第 5、7 步打算用 API 做的话，要带上区域级的三项权限。
2. **取代码，装依赖。** 照[换一台机器维护](#换一台机器维护)开头的准备工作和第 1 步（连同 `REPO=` 那一行）恢复出工作目录，执行 `pnpm install --frozen-lockfile`。
3. **写 `.env`。** 编辑工作目录里的 `.env`，不要改仓库里的 `moemail/.env`。先删掉开头三行脱敏说明，再填这几项：
   - `CLOUDFLARE_API_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`：新账号的 ID，在控制台域名概览页的 API 一栏能看到
   - `CUSTOM_DOMAIN`：网页端的域名，不带 `https://`
   - `NEXT_PUBLIC_BASE_URL`：`https://` 加网页端的域名。它在构建时写进页面的元数据，不设的话会指向上游的 `moemail.app`
   - `AUTH_SECRET`：用 `openssl rand -hex 32` 新生成一个，并另外存一份
   - `AUTH_GITHUB_*`、`AUTH_GOOGLE_*` 留空，表示只用用户名密码登录
4. **运行上游的部署脚本。** 先做两项检查，再运行：

   ```bash
   grep -n xxxxxx .env                                # 必须没有输出
   unset CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID   # 免得用上终端里残留的旧账号凭据
   pnpm exec tsx ./scripts/deploy/index.ts
   ```

   脚本推到线上的是 `.env` 文件里的 `AUTH_SECRET`，留着 `xxxxxx` 就会把这个公开的值设成线上的会话密钥。它依次做这些事：从模板生成三个 `wrangler*.json`，建 D1 数据库并执行迁移，建 KV 命名空间，建 Pages 项目并登记自定义域名，把 `AUTH_SECRET` 设成 Pages 的密钥，构建并部署网页端，部署两个 Worker。它不配置 DNS 和 Email Routing，也不写站点配置。两点要留意：Worker 部署失败时它只打印错误，最后仍然报成功，跑完要确认两个 Worker 确实在；它推密钥和部署 Worker 用的是 `pnpm dlx wrangler`，会临时下载最新版的 wrangler，不是锁文件里的版本。
5. **网页端的域名。** 让 `mail` 的 CNAME 指向 Pages 项目的 `pages.dev` 子域名，并打开代理。这个名字上原来有别的记录的话要改掉，否则 Pages 里的自定义域名会一直停在 “CNAME record not set”。改完等一两分钟，状态变成 active 就能访问了。
6. **建站长账号，关闭注册。** 域名一生效就做，照[建站长账号和第一个邮箱](#建站长账号和第一个邮箱)的前三步。
7. **Email Routing。** 在控制台里做，上游文档 `moemail/README.zh-CN.md` 的“Cloudflare 邮件路由配置”一节有说明：
   - 在域名的“电子邮件”→“电子邮件路由”里启用，并让它添加 MX、SPF、DKIM 记录。域名上已经有别家邮件服务的 MX 的话，这一步之后根域名的信会改由 Cloudflare 接收，先想好再做。
   - 把 Catch-all 规则启用，动作选“发送到 Worker”，目标选 `email-receiver-worker`。
   - 域名上原有的、针对具体地址的规则优先于 catch-all。这些地址以后要进 MoeMail 的话，先在 MoeMail 里给它们各建一个“永久”邮箱，再删规则；也可以保留规则，让它们照旧转发。
8. **附件和转发。** 上游的部署脚本不管这两样，要自己补：
   - 建存附件的 KV：`pnpm exec wrangler kv namespace create moemail-attachments`，按[换一台机器维护](#换一台机器维护)第 4 步那样把 `ATTACHMENTS` 绑定加进三个 wrangler 配置，把 `FORWARD_TO` 加进 `wrangler.email.json`。
   - 在 Email Routing 的“目标地址”里添加那个私人邮箱，到它的收件箱里点验证链接。
   - 执行 `pnpm run db:migrate-remote`，再重新部署网页端和两个 Worker（命令见[更新和部署](#更新和部署)）。
9. **建第一个邮箱，发测试信。** 照[建站长账号和第一个邮箱](#建站长账号和第一个邮箱)的后两步。
10. **收尾。** 删掉这次用的令牌，以后部署另建一个只有日常更新权限的。

### 建站长账号和第一个邮箱

下面的地址是这套部署的；在别的域名上做，就换成那里的网页端域名。部署脚本跑完以后，注册对所有人开放，谁先做完前两步，谁就是站长，所以网页端域名一生效就马上做前三步。

1. 打开 <https://mail.7879710.xyz/zh-CN/login> ，在“注册”页签建账号。密码请用长的随机密码（从零部署尚未配 WAF 速率限制规则前，程序自身对登录没有限速）。
2. 登录后在同一浏览器访问 <https://mail.7879710.xyz/api/roles/init-emperor> ，看到“登基成功”即可。这个账号从此就是站长。
3. 点右上角的头像进个人中心，在“网站配置”里把“邮箱域名”改成收信的根域名 `7879710.xyz`，关掉“允许注册新账号”，点“保存配置”。注意邮箱域名不是网页端的 `mail.7879710.xyz`；有多个域名时用英文逗号隔开，不加空格。过几十秒，开一个浏览器无痕窗口打开 <https://mail.7879710.xyz/zh-CN/login> ，确认“注册”页签不见了。已经登录的窗口打开登录页会直接跳回首页，看不到页签。
4. 回到原来的窗口，先刷新一次页面，再回首页点“进入邮箱”，创建一个邮箱，有效期选“永久”。不刷新的话，页面用的还是保存前的配置，建邮箱时会提示“无效的域名”。
5. 从别的邮箱给这个地址发一封信，确认能在网页里看到。

### 同一个账号里换域名或加域名

这两件事都没有实际做过，下面是按程序的行为整理的做法。都不要运行部署脚本，`AUTH_SECRET` 保持不变。

- 加一个收信域名：在新域名上照上面第 7 步配好 Email Routing，catch-all 指向同一个 `email-receiver-worker`；然后在“网站配置”的“邮箱域名”里加上它，多个域名用英文逗号隔开，不加空格。保存后刷新页面，建邮箱的对话框里才会出现新域名。
- 网页端换地址：在 Pages 项目里加上新的自定义域名并配好 CNAME，把工作目录 `.env` 里的 `CUSTOM_DOMAIN` 和 `NEXT_PUBLIC_BASE_URL` 改成新地址，再按[更新和部署](#更新和部署)重新构建部署。

### 当时实际是怎么做的

2026-11-26 的做法和上面的步骤有几处不同，记在这里备查：

- Email Routing 是用 API 配的。这个域名早先就启用过 Email Routing，所以当时是先设 catch-all，再生成 DNS 记录。设 catch-all 的接口是 `PUT /zones/{zone_id}/email/routing/rules/catch_all`，请求体是 `{"name":"MoeMail catch-all","enabled":true,"matchers":[{"type":"all"}],"actions":[{"type":"worker","value":["email-receiver-worker"]}]}`。生成 DNS 记录的接口是 `POST /zones/{zone_id}/email/routing/dns`，请求体用空对象 `{}`；带上根域名的 `name` 会报 2007，那个字段是给子域名用的。
- `mail` 的 CNAME 原来指向别处，是用 API 改的，改完又用 API 触发过重新校验。
- 邮箱域名和注册开关没有走界面，是直接写进 KV 的（`EMAIL_DOMAINS` 和 `ALLOW_REGISTRATION`）。注册开关是首次部署之后才加的功能。
- 域名上原有的 5 条转发规则，是站长账号和第一个邮箱建好、确认能收信之后才删的。

## 相对上游的改动

本地改动都在 `d172b27`（原样导入上游）之后的提交里，在本仓库的根目录执行 `git log d172b27..HEAD -- moemail` 可以看到全部。数据库结构改过五次：`message` 表加了 `attachments` 列（迁移 `drizzle/0019_steady_ultimatum.sql`）；又加了 `read_at` 列和索引 `message_email_id_read_at_idx`（迁移 `drizzle/0020_clear_secret_warriors.sql`，中间那句把现有邮件标成已读的 `UPDATE` 是手写的，drizzle-kit 只生成表结构的改动）；再加了索引 `message_email_id_type_sent_at_idx`（迁移 `drizzle/0021_jittery_oracle.sql`，只建索引）；再给 `email` 表加了 `note` 列（迁移 `drizzle/0022_eager_mandroid.sql`，只加可空列）；再加了每日用量计数表 `daily_usage` 和部分索引 `message_with_attachments_idx`（迁移 `drizzle/0023_nosy_gertrude_yorkes.sql`）。合并上游时下面这些要保留：

| 改动 | 作用 | 主要位置 |
| --- | --- | --- |
| 身份只认 API Key 或登录会话 | 接口不接受请求里自报的用户身份 | `moemail/app/lib/apiKey.ts` |
| 接口各自检查身份和权限 | 每个需要登录的处理函数开头调用 `requireUser()`，不依赖中间件 | `moemail/app/lib/guard.ts` 和 `moemail/app/api/` 下的各个 `route.ts` |
| 中间件 | matcher 覆盖除 `/_next/static/` 以外的全部路径；`/api` 前缀的权限表，没登记的一律拒绝；路径统一转小写再判断；靠 Cookie 的写请求必须来自本站页面；`/_next/data/` 和 `//` 开头的路径返回 404；页面路径只接受 GET 和 HEAD | `moemail/middleware.ts` |
| 禁止被 iframe 嵌入 | 页面和接口的响应都带防点击劫持的响应头，由中间件加；`next.config.ts` 的 `headers()` 也配了同样的头，两处都要保留。`/_next/static/` 下的构建文件和 `/_next/image` 不经过 Worker，不带这两个头，它们不是页面，不影响 | `moemail/middleware.ts`、`moemail/next.config.ts` |
| API Key 的范围 | 只能用于 `/api/emails` 下的接口和 `GET /api/config`。中间件和处理函数各查一遍 | `moemail/middleware.ts`、`moemail/app/lib/guard.ts` |
| 关闭图片代理接口 | `/_next/image` 的请求不进 Worker，页面也不生成这类地址。两处设置要一起保留 | `moemail/_routes.json`、`moemail/next.config.ts` |
| 注册开关 | KV 里的 `ALLOW_REGISTRATION`；没配置的第三方登录不显示；注册接口只返回 id 和用户名 | `moemail/app/lib/auth.ts`、`moemail/app/api/auth/register/route.ts` |
| 收信日志 | 只记发件人、收件地址和附件个数，不记邮件内容和文件名 | `moemail/workers/email-receiver.ts` |
| 未注册地址转发 | 收信 Worker 找不到邮箱（包括过期还没清理的）时，把整封信原样转发到 `FORWARD_TO`，不解析；信存不进数据库时也转发；转发失败时报错，不吞掉 | `moemail/workers/email-receiver.ts` |
| 邮件正文的显示方式 | 正文 HTML 放进 `blob:` 地址的独立页面里，再装进 iframe（`sandbox="allow-same-origin allow-popups"`，脚本不运行）。不能改回用 `document.write` 写进空白 iframe：那样 iframe 的地址就是外层页面的地址，在邮箱分享页上是 `/shared/<token>`，邮件里的外链图片或链接加上 `referrerpolicy="unsafe-url"`，就能通过 Referer 头拿到分享 token。深浅色切换直接改已经显示的页面，不重新加载 | `moemail/app/components/emails/email-html-frame.tsx` |
| 附件 | 存进 KV（`ATTACHMENTS`），临时邮箱的附件带到期时间。下载接口三个：本人、邮箱分享链接、单封邮件分享链接，各自按读邮件的规则检查权限（含所属邮箱是否已过期）；非位图一律按二进制下载，防止 HTML、SVG 附件在本站域名下执行脚本。每天和总量各有上限，给 KV 的其它用途留出免费额度；每日 KV 写入次数与各账号每日发件数单独记在 D1 的 `daily_usage` 表里，不随删信、清空或临时邮箱到期而回退，其中发信在本地校验通过后先用单条条件写语句原子预占 1 封额度再调 Resend（HTTP 4xx 明确拒收时退回预占，超时/网络异常/5xx 结果未知时保留预占）；带附件邮件的扫描靠部分索引 `message_with_attachments_idx` 避免全表扫。正文里的内嵌图片由页面取回后换成 `blob:` 地址显示，只有真正能经 `<img src="cid:…">` 显示且已保存的位图才从附件栏隐藏；删除邮件、邮箱、账号时一起删，清理 Worker 每小时扫一部分漏删的并顺带清理过期的 `daily_usage` | `moemail/app/lib/attachments.ts`、`moemail/app/lib/send-permissions.ts`、`moemail/app/api/emails/[id]/send/route.ts`、`moemail/workers/` |
| 轮询和列表接口 | 浏览器标签页在后台时暂停轮询，切回前台马上刷新；邮件列表接口只从 D1 取列表要显示的列，不再返回正文（README 里的接口说明本来就不含正文，命令行工具和 MCP 读正文走单封邮件接口） | `moemail/app/hooks/use-polling.ts`、`moemail/app/api/emails/[id]/route.ts` |
| 验证码一键复制 | 阅读页头部识别验证码，点一下复制。只认关键词附近的，跳过年份、日期、金额；只有 HTML 正文时用 DOMParser 取文字，不用正则剥标签（邮件 HTML 由发件人决定，正则遇到特制的内容会很慢） | `moemail/app/lib/verification-code.ts` |
| 修改密码 | 个人中心改密码，要输当前密码，API Key 不能调。会话在登录时记下密码哈希的前 8 个字符，之后每次和数据库比对，对不上（改过密码，或账号被删）就让会话失效；没记过的会话也算对不上，所以这个改动上线后，所有设备都要重新登录一次。接口前缀 `/api/account` 登记在中间件的权限表里 | `moemail/app/api/account/password/route.ts`、`moemail/app/lib/auth.ts`、`moemail/middleware.ts` |
| 清空邮件 | 邮件列表头部的“清空邮件”，附件一起删 | `moemail/app/api/emails/[id]/messages/route.ts` |
| 允许双指缩放 | viewport 不再禁止缩放；输入框在手机上用 16px 字号，iOS 聚焦时不会自动放大页面 | `moemail/app/[locale]/layout.tsx`、`moemail/app/components/ui/input.tsx` |
| 未读状态 | `message` 表加 `read_at` 列（迁移 0020），空值是未读。读取单封邮件的接口记下已读时间；`GET /api/emails/unread` 返回各邮箱的未读数，网页端每 30 秒问一次。每个邮箱最多数到 10 封（`UNREAD_COUNT_CAP`，角标显示成“9+”），一次查询读的行数因此不超过“邮箱数 × 12”，和邮件总数、未读总数都无关（靠索引 `message_email_id_read_at_idx`）；不设上限的话，永久邮箱里攒下的未读邮件会让这个查询越来越贵。`PATCH /api/emails/{id}/messages` 把一个邮箱的邮件标成已读，带 `before` 时只标到那个时间为止，网页端用它避开还没显示出来的新邮件。分享链接的接口不写也不返回已读状态 | `moemail/app/api/emails/unread/route.ts`、`moemail/app/hooks/use-unread-counts.ts`、`moemail/app/components/emails/message-list.tsx` |
| 只挂载一套布局 | 邮箱页原来同时挂载桌面和手机两套布局，用 CSS 藏起一套：藏起来的那套也在轮询邮件列表，打开邮件时也会再请求一遍正文。现在按屏幕宽度只挂载用得上的那一套。窗口宽度跨过 1024px 这个断点以后两套都挂着（另一套里开着的对话框、填了一半的内容不能丢），刷新页面恢复成一套 | `moemail/app/components/emails/three-column-layout.tsx`、`moemail/app/hooks/use-media-query.ts` |
| 接口报错不带内部信息 | 注册和发信接口原来把异常的 message 原样返回：校验失败时是 zod 的整段 JSON，数据库出错时是驱动的报错。现在只有写给用户看的提示原样返回（`PublicError`，包括 Resend 给的失败原因），其它一律回一句固定的文字，原文记日志。用户名已存在改回 409 | `moemail/app/lib/errors.ts`、`moemail/app/api/auth/register/route.ts`、`moemail/app/api/emails/[id]/send/route.ts` |
| Webhook 限制 | 保存、测试和收信 Worker 发送前都只允许 `https://` 地址，防止邮件正文和验证码经明文 HTTP 发出；收信 Worker 发出 Webhook 请求时加 10 秒超时（`AbortSignal.timeout`） | `moemail/app/config/webhook.ts`、`moemail/app/api/webhook/`、`moemail/workers/email-receiver.ts` |
| 创建邮箱默认“永久” | 创建对话框默认选中“永久”，原来是 1 天。接口不变，`expiryTime` 仍然必填 | `moemail/app/components/emails/create-dialog.tsx` |
| 邮件列表轮询不数总数 | 邮件列表接口原来每次都 `count(*)` 一遍整个邮箱，网页端每 10 秒轮询一次，读的行数跟着邮件数涨：2000 封邮件的邮箱，收件列表每次约 2000 行，发件列表还要把邮箱全读一遍来排序，每次约 4100 行。现在 `GET /api/emails/{id}` 和分享链接的列表接口接受 `total=false`，不数总数，响应里也就没有 `total`。网页端轮询和往下翻页时都这样传，总数在本地加减；换邮箱、手动刷新、发信后的刷新才让接口数，和第一页放在同一个 batch 里。翻页条件多写一个 `time <= T`，索引能直接从游标的位置往下读（第 51 页从约 1100 行降到约 45 行）。发件列表靠新索引 `message_email_id_type_sent_at_idx`（迁移 0021）按 `sent_at` 排序，一页从约 2100 行降到约 45 行。在别的设备上删掉的邮件，开着的列表要换个邮箱或手动刷新后才从列表和总数里去掉 | `moemail/app/api/emails/[id]/route.ts`、`moemail/app/api/shared/[token]/messages/route.ts`、`moemail/app/components/emails/message-list.tsx`、`moemail/app/[locale]/shared/[token]/page-client.tsx` |
| 邮箱备注与搜索 | `email` 表加 `note` 列（迁移 0022），创建邮箱接口可选传 `note`，新增 `PATCH /api/emails/{id}` 修改或清空备注。`GET /api/emails?q=` 按地址与备注搜索，`GET /api/emails/{id}?q=` 在当前邮箱内按主题、发件人/收件人和正文搜索（收件箱只搜纯文本 `content`，不搜 HTML；发件箱正文存在 `html` 列，搜 `html`；`LIKE` 转义 `%`/`_`/`\` 并显式带 `ESCAPE '\'`）。网页端左栏 300ms 防抖搜邮箱并在切回标签页时静默刷新、中栏按回车/按钮触发箱内搜；箱内搜索态固定传 `total=false`、暂停 10 秒轮询并隐藏“全部已读”和“清空邮件”；手机端隐藏而非卸载上一层以保留搜索状态 | `moemail/app/lib/search.ts`、`moemail/app/api/emails/`、`moemail/app/components/emails/` |
| 单请求鉴权缓存与查询合并 | 生产构建下每次 HTTP 请求内把中间件与处理函数的会话/API Key 鉴权及角色查询收拢到请求级上下文（`AsyncLocalStorage`；开发模式 `next dev` 因 `setupDevPlatform` 复用上下文对象直接跳过该缓存），单次请求的鉴权 D1 往返从最多 11 次降到 1 次，且不跨请求缓存（改密码、删号、降权下一请求立即生效，跳过中间件时处理函数仍独立查库）；读单封邮件、删单封邮件、邮件列表与邮箱列表接口把归属校验与业务读写合并进单次 `db.batch`（点开邮件、切换邮箱均只需 2 次 D1 往返，且单封邮件标记已读写入失败时自动回退到带归属校验的只读查询、不影响看信）；Turnstile 与发信服务未启用时均先读开关即返回，不再多读配置项；根布局向 `SessionProvider` 注入服务端 `session`（省掉首屏客户端 `/api/auth/session` 往返，保留窗口聚焦时刷新会话角色），点开未读信本地即时递减角标，主要跳转按钮改用 `<Link>` 预取并即时显示加载态 | `moemail/app/lib/auth.ts`、`moemail/app/lib/guard.ts`、`moemail/middleware.ts`、`moemail/app/lib/turnstile.ts`、`moemail/app/lib/send-permissions.ts`、`moemail/app/api/emails/`、`moemail/app/[locale]/layout.tsx`、`moemail/app/providers.tsx` |
| 不让搜索引擎收录 | 页面元数据里是 noindex；`.env` 里设了 `NEXT_PUBLIC_BASE_URL`，页面里的站点地址在构建时取它 | `moemail/app/[locale]/layout.tsx`、`moemail/.env` |
| 登录失败的提示和 404 页面 | 密码错误时显示“用户名或密码错误”；不存在的页面有正常的 404 页 | `moemail/app/lib/auth.ts`、`moemail/app/not-found.tsx` |
| 依赖版本 | 见[依赖版本](#依赖版本) | `moemail/package.json` |
| 同步脚本和测试脚本 | 上游没有 | `moemail/scripts/sync-to-vpsinit.sh`、`moemail/scripts/test/` |

改代码时要守的几条规矩：

- 新增 `/api` 接口要做两件事：在 `middleware.ts` 的 `API_PERMISSIONS` 里登记前缀（不需要登录的登记到 `PUBLIC_API_ROUTES`），否则一律被拒绝；处理函数开头调用 `requireUser(权限, { apiKey })`，之后只用它返回的 `userId`。
- `API_PERMISSIONS` 取第一条匹配的前缀，更具体的前缀要排在更宽的前面。
- 要让一个接口支持 API Key，中间件的 `isApiKeyAllowed` 和处理函数的 `{ apiKey: true }` 两处要一起改。
- `PUBLIC_API_ROUTES` 下的接口中间件不做任何检查，要自己保护自己。
- 要用 Server Action，得先放开中间件里“页面只接受 GET 和 HEAD”的限制。
- 中间件里凡是按路径做的判断，都要对照构建产物 `.vercel/output/config.json` 里的路由表。next-on-pages 交给中间件的是请求的原始地址，选处理函数时用的却是改写后的路径，而且不区分大小写。比如 `/_next/data/<buildId>/api/x.json` 这样的地址，进的是 `/api/x` 的处理函数。
- 改完跑 `scripts/test/run-local.sh`。

## 上游文档里不适用的地方

`moemail/README.zh-CN.md` 是上游的说明，下面几处和这套部署不一样：

- 它把 GitHub 登录写成必需的。实际上用户名密码登录一直可用，GitHub 和 Google 登录要配置了才出现。
- 它讲的 GitHub Actions 部署在本仓库不起作用：工作流文件在 `moemail/.github/` 里，不在仓库根目录。
- “Deploy to Cloudflare Workers” 按钮部署的是上游代码，不含本地改动。
- 邮箱有效期只接受 1 小时、1 天、3 天和永久，没有它写的 7 天。
- 默认角色的取值是小写的 `civilian`、`knight`、`duke`。

## 依赖版本

| 依赖 | 版本 | 为什么是这个版本 |
| --- | --- | --- |
| pnpm | 9.15.9 | 用 pnpm 10 时 next-on-pages 1.13.6 认不出本地装的 vercel，改去下载最新版的 Vercel CLI，构建失败 |
| next | 15.1.12 | 15.1.x 的最后一个补丁版本，修了上游 15.1.1 里包括远程代码执行在内的多个已公开漏洞，不能退回去。往上升也不行：按提交 `5c32548` 的记录，15.5.29 配 next-on-pages 1.13.6 能构建，但页面全部报 500，要先迁移到 OpenNext |
| next-auth、@auth/drizzle-adapter | 5.0.0-beta.32、1.11.3 | 修了上游 beta.25 里已公开的漏洞，见提交 `1e40f3c` 的说明，不能退回去。两个包要一起升，保证锁文件里只有一份 `@auth/core` |
| vercel | 39.1.1 | 上游固定的版本，next-on-pages 构建时用它 |
| drizzle-orm | `^0.36.4`，锁文件里是 0.36.4 | 上游原有的范围，目前没有需要修复的公告，保持不动。0.44 起数据库报错里带 SQL 和参数；注册与发信接口已在 `4d7c1ae` 收口为固定错误文案，不再向客户端返回内部异常，以后需要升级时不再受此限制 |

`moemail/package-lock.json` 是上游留下的，没有随本地的升级更新，以 `moemail/pnpm-lock.yaml` 为准。

## 密钥

- `AUTH_SECRET` 既是登录会话的密钥，又掺在密码哈希里。改了它，所有账号的密码都会失效。Cloudflare 上的密钥读不回来，真实值只在工作目录的 `.env` 里，一定要另外存一份，比如放进密码管理器。
- `AUTH_SECRET` 真的丢了，只能换一个新的：用 `openssl rand -hex 32` 生成，写进工作目录 `.env` 的 `AUTH_SECRET` 并另存一份；导出部署凭据后执行 `pnpm exec wrangler pages secret put AUTH_SECRET --project-name moemail`，按提示粘贴新值；再照[更新和部署](#更新和部署)重新部署网页端，新值要等新部署上线才生效；最后按[忘了密码](#忘了密码)的办法给每个账号重设密码。那里的命令从 `.env` 读 `AUTH_SECRET`，`.env` 里不是新值的话，重设后的密码登不上。这条路没有走过。
- `CLOUDFLARE_API_TOKEN` 只在部署时用，只放在工作目录的 `.env` 里。
- 入库的 `moemail/.env` 是脱敏副本：名字以 `TOKEN`、`SECRET`、`PASSWORD`、`API_KEY`、`ACCOUNT_ID` 结尾的项，值被换成了 `xxxxxx`。以后新加密钥或账号标识类的配置项要按这个规则起名，否则同步脚本认不出来。
- 同步脚本写完以后会在目标目录里搜一遍真实密钥，搜到就报错。它只同步，不提交。
- Resend 的 API Key 在“Resend 发件服务配置”里填，Turnstile 的 Secret Key 在“网站配置”里填。它们存在 KV 里，不在 `.env` 里。
- 转发目标 `FORWARD_TO` 是私人邮箱地址，不是密钥，但也不进仓库：它只写在工作目录的 `wrangler.email.json` 里。这个文件在两边都被 `.gitignore` 忽略；不要把这个地址挪进 `.env`，同步脚本只给 `TOKEN`、`SECRET` 这类名字脱敏，它会原样进入公开仓库。

## 部署记录

每次部署后在这里加一行。“部署”一栏填 `wrangler pages deploy` 输出的地址里那 8 位短 ID；只部署了 Worker 或者做了回滚也记一行，在“内容”里写明。日期按 UTC。

文档其余部分讲的是仓库里最新的代码，线上跑的是表里最后一行对应的提交。两者不一致时，在本仓库的根目录执行 `git log <那个提交>..HEAD -- moemail` 看差了什么。

| 日期 | 部署 | 本仓库提交 | 内容 |
| --- | --- | --- | --- |
| 2026-11-26 | `820d3862`（已删除） | `cb944ae` | 首次部署：上游代码，只固定了 pnpm 的版本 |
| 2026-11-26 | `40cda5aa`（已删除） | `8ceded5` | 修复接口鉴权，加注册开关，收信日志不再带邮件内容，不让搜索引擎收录。收信 Worker 也在这一次重新部署，到 `036a9746` 才再次部署 |
| 2026-11-26 | `341c13ab`（已删除） | `6248fd7` | 接口各自检查身份和权限，禁止被 iframe 嵌入，页面只接受 GET 和 HEAD，升级 Next.js 和 next-auth，拒绝两类路径写法，关闭图片代理接口 |
| 2026-11-27 | `9cd60a46`（已删除） | `2f69b92` | 收紧 API Key 的范围，修正登录失败的提示，加 404 页面，测试脚本收进仓库 |
| 2026-11-27 | `80ac9754`（已删除） | `af31280` | 替换像素字体为现代极简界面，并完成第二轮全站 UI 打磨（深色白纸阅读与自动缩放、对比度与多语言字体、基础组件与弹层、个人中心与分享页） |
| 2026-11-27 | `a1a400b0`（已删除） | `603ae0c` | 修复手机端分享弹窗溢出遮住按钮，分享页时间改按访客时区显示 |
| 2026-11-27 | `036a9746`（已删除） | `8416c18` | 未注册地址的来信转发到私人邮箱；保留附件（存 KV，删除邮件、邮箱、账号时一起删）。D1 加了 `attachments` 列（迁移 0019），收信和清理两个 Worker 同时重新部署 |
| 2026-11-27 | `d0c131ab`（已删除） | `dc4f187` | 邮件正文改在 `blob:` 页面里显示，堵住邮箱分享 token 经 Referer 泄露的问题；只部署了网页端 |
| 2026-11-27 | `33d69e4e`（已删除） | `1ece640` | 正文组件按内容比较附件列表，调用方传新数组时不再重新加载正文；只部署了网页端 |
| 2026-11-27 | `67db7c6e`（已删除） | `fe93699` | Gemini 建议第一批：后台标签页暂停轮询，邮件列表接口不带正文，验证码一键复制，清空邮件，站内修改密码（会话里记密码指纹，上线后所有设备都要重新登录一次），主题按钮和有效期文案修正，允许双指缩放；只部署了网页端 |
| 2026-11-28 | `d6fb8c85`（已删除） | `4d7c1ae` | 未读状态（D1 迁移 0020 加 `read_at` 列和索引，邮箱角标/未读圆点/全部已读），邮箱页单布局挂载，创建邮箱默认永久，注册与发信接口报错脱敏；只部署了网页端 |
| 2026-11-28 | `beb7958f`（已删除） | `41cb399` | 邮件列表轮询与翻页带 `total=false` 不再全量数总数、总数改为本地加减，翻页条件改走索引，D1 迁移 0021 新增发件索引 `message_email_id_type_sent_at_idx`；只部署了网页端 |
| 2026-11-28 | `e47c5abb`（已删除） | `48f2cc4` | Webhook 保存、测试与收信 Worker 发送前仅允许 `https://`，收信 Worker 发 Webhook 加 10 秒超时，更新 `drizzle-orm` 说明；同时重新部署了网页端和收信 Worker |
| 2026-11-28 | `e4fefecc`（已删除） | `3c2f65e` | 邮箱备注与箱内搜索（D1 迁移 0022 给 `email` 表加 `note` 列，创建与修改备注、左栏防抖搜邮箱、中栏回车/按钮触发箱内搜纯文本并暂停轮询及隐藏全部已读/清空邮件，修复永久邮箱跨时区显示）；只部署了网页端 |
| 2026-11-28 | `cefb75a0`（已删除） | `b5fbe72` | 修复备注与搜索审查发现的 7 个问题（发件箱搜 `html`、切回标签页左栏自动刷新、手机端返回保留搜索状态、删除并发搜索不卡加载态、纯空格筛选建箱刷新、备注接口非对象 400 与错误文案区分、补强回归测试）；只部署了网页端 |
| 2026-11-28 | `4c1c7f4c`（已删除） | `81b0278` | 修复全仓审查发现的 18 项问题：D1 迁移 0023 新增 `daily_usage` 独立计数表与 `message_with_attachments_idx` 部分索引（修复删信重置附件/发件每日额度与附件全表扫描），修复纯 HTML 邮件切换空白、Webhook 无法关闭保存、`useConfig` 失败死循环重试与请求去重、客户端跳转双发请求、Turnstile 开启时注册后自动登录失败、非位图/非 `img[src]` 内嵌附件被隐藏、过期邮箱单封分享与发信拦截、API Key 重名 409 及各项竞态与参数校验；同时重新部署了网页端、收信 Worker 和清理 Worker |
| 2026-11-28 | `952835d7`（已删除） | `edcc0a6` | 发信每日额度改为调 Resend 前由 D1 原子预占，HTTP 4xx 明确拒收时退回额度，超时、网络异常和 5xx 结果未知时保留预占；本地并发回归验证限额竞争、退回与保留，重新部署网页端；收信 Worker 和清理 Worker 未改动 |
| 2026-11-28 | `72b8e4e1`（已删除） | `5a7eddd` | 单请求鉴权与角色缓存、高频邮箱与邮件接口 `db.batch` 合并查询（点开邮件与切邮箱均降至 2 次 D1 往返）、Turnstile 关闭短路读取、根布局直注服务端 `session` 省去客户端会话往返、未读角标乐观递减与导航即时反馈；只部署了网页端 |
| 2026-11-28 | `8e0a7057` | `fe1d0e7` | 开发模式跳过请求级鉴权缓存、单封邮件标记已读写入失败自动回退带归属守卫的只读查询（含触发器故障注入测试）、恢复窗口聚焦刷新会话角色、发信关闭或固定限额角色跳过 `EMAIL_ROLE_LIMITS` 读取；只部署了网页端 |
