#!/usr/bin/env bash
# 在本机回环地址起一个独立的 wrangler pages dev 实例（本地模拟 D1/KV，不连 Cloudflare），
# 运行安全/功能回归套件（sec-suite.sh）、匿名部署前检查（live-verify.sh）和附件与转发测试（attachments-suite.sh），
# 跑完自动停止并清理临时状态。
#
# 用法：
#   scripts/test/run-local.sh                        # 默认端口 8792；缺少或过期时自动执行 pnpm run build:pages
#   PORT=8795 scripts/test/run-local.sh              # 指定端口
#   SUITES=attachments scripts/test/run-local.sh     # 只跑其中几套（sec live attachments）
#   FORCE_BUILD=1 scripts/test/run-local.sh          # 无条件重新构建 .vercel/output
#   BUILD_MODE=check scripts/test/run-local.sh       # 仅校验构建产物是否最新，过期直接报错退出（不自动构建）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STATIC="$ROOT/.vercel/output/static"
WORKER_JS="$STATIC/_worker.js/index.js"
CONFIG_JSON="$ROOT/.vercel/output/config.json"
STAMP_FILE="$ROOT/.vercel/output/.build-stamp.json"
WRANGLER="$ROOT/node_modules/.bin/wrangler"
PORT="${PORT:-8792}"
SUITES=" ${SUITES:-sec live attachments} "
BUILD_MODE="${BUILD_MODE:-auto}"
FORCE_BUILD="${FORCE_BUILD:-}"
BASE="http://localhost:$PORT"

[ -x "$WRANGLER" ] || { echo "找不到 $WRANGLER，请先运行 pnpm install" >&2; exit 2; }

if ! command -v pnpm >/dev/null 2>&1 && [ -d "$HOME/.local/share/pnpm" ]; then
  export PATH="$HOME/.local/share/pnpm:$PATH"
fi

run_pnpm() {
  if command -v pnpm >/dev/null 2>&1; then
    pnpm "$@"
  elif command -v corepack >/dev/null 2>&1; then
    corepack pnpm "$@"
  else
    echo "找不到 pnpm，请先启用 corepack (corepack enable) 或安装 pnpm" >&2
    exit 2
  fi
}

# 校验 .vercel/output 是否与当前影响 Pages 构建的全部输入一致：
# - 同时计算源码与配置的内容 SHA-256 指纹（捕获改内容、删文件、rsync/git 保留旧 mtime 回退等）
#   以及输入文件/目录的 max(mtimeMs, ctimeMs)（在首次尚未生成指纹文件时识别构建后的任何改动）；
# - 指纹文件写在 .vercel/output/.build-stamp.json（不在 static/ 内，不会被 wrangler pages deploy 上传）。
build_stamp_tool() {
  node - "$ROOT" "$1" <<'EOF'
const fs = require("node:fs")
const path = require("node:path")
const crypto = require("node:crypto")

const [root, action] = process.argv.slice(2)
const workerPath = path.join(root, ".vercel/output/static/_worker.js/index.js")
const configPath = path.join(root, ".vercel/output/config.json")
const stampPath = path.join(root, ".vercel/output/.build-stamp.json")

const ROOT_FILES = [
  "middleware.ts",
  "next.config.ts",
  "next-intl.config.ts",
  "_routes.json",
  "package.json",
  "pnpm-lock.yaml",
  "tsconfig.json",
  "tailwind.config.ts",
  "postcss.config.mjs",
  ".eslintrc.json",
  "types.d.ts",
]

function sha256File(p) {
  return crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex")
}

function collectInputs() {
  const entries = []
  let newestTimeMs = 0
  let newestPath = ""

  const recordStat = (rel, st) => {
    const t = Math.max(st.mtimeMs, st.ctimeMs)
    if (t > newestTimeMs) {
      newestTimeMs = t
      newestPath = rel
    }
  }

  const walk = (relDir, skipFile) => {
    const absDir = path.join(root, relDir)
    if (!fs.existsSync(absDir)) return
    recordStat(relDir, fs.statSync(absDir))
    const names = fs.readdirSync(absDir).sort()
    for (const name of names) {
      const rel = path.posix.join(relDir, name)
      if (skipFile && skipFile(rel, name)) continue
      const abs = path.join(root, rel)
      const st = fs.lstatSync(abs)
      if (st.isDirectory()) {
        walk(rel, skipFile)
      } else if (st.isFile()) {
        recordStat(rel, st)
        entries.push(`${rel}:${sha256File(abs)}`)
      }
    }
  }

  walk("app", null)
  // next-pwa 在构建期会重写 public/sw.js 和 public/workbox-*.js，排除它们以免干扰源码指纹
  walk("public", (_rel, name) => name === "sw.js" || /^workbox-.*\.js$/.test(name))

  for (const rel of ROOT_FILES) {
    const abs = path.join(root, rel)
    if (!fs.existsSync(abs)) continue
    const st = fs.statSync(abs)
    recordStat(rel, st)
    entries.push(`${rel}:${sha256File(abs)}`)
  }

  // Next.js 在构建期会把 NEXT_PUBLIC_* 内联进产物；只取键名以 NEXT_PUBLIC_ 开头的行做摘要，不接触任何密钥
  const envPath = path.join(root, ".env")
  if (fs.existsSync(envPath)) {
    const publicLines = fs
      .readFileSync(envPath, "utf8")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => /^NEXT_PUBLIC_[A-Za-z0-9_]*\s*=/.test(l))
      .sort()
    const pubHash = crypto.createHash("sha256").update(publicLines.join("\n")).digest("hex")
    entries.push(`.env#NEXT_PUBLIC:${pubHash}`)
  }

  const sourceFp = crypto.createHash("sha256").update(entries.join("\n")).digest("hex")
  return { sourceFp, newestTimeMs, newestPath }
}

if (action === "write") {
  if (!fs.existsSync(workerPath) || !fs.existsSync(configPath)) {
    console.error("构建完成后仍缺少 .vercel/output 产物")
    process.exit(2)
  }
  const { sourceFp } = collectInputs()
  const stamp = {
    sourceFp,
    workerSha: sha256File(workerPath),
    configSha: sha256File(configPath),
    createdAt: new Date().toISOString(),
  }
  fs.writeFileSync(stampPath, JSON.stringify(stamp, null, 2) + "\n")
  process.exit(0)
}

if (!fs.existsSync(workerPath) || !fs.existsSync(configPath)) {
  console.log("缺少 .vercel/output 构建产物")
  process.exit(1)
}

const { sourceFp, newestTimeMs, newestPath } = collectInputs()
const workerSha = sha256File(workerPath)
const configSha = sha256File(configPath)

if (fs.existsSync(stampPath)) {
  try {
    const stamp = JSON.parse(fs.readFileSync(stampPath, "utf8"))
    if (
      stamp.sourceFp === sourceFp &&
      stamp.workerSha === workerSha &&
      stamp.configSha === configSha
    ) {
      process.exit(0)
    }
    console.log("源码或构建产物与上次构建指纹不一致")
    process.exit(1)
  } catch {
    console.log("构建指纹文件损坏")
    process.exit(1)
  }
}

// 首次运行（例如刚手动执行过 pnpm run build:pages，尚无指纹文件）：
// 比较所有构建输入的最新 mtime/ctime 与 _worker.js/index.js 的生成时间
const workerMtimeMs = fs.statSync(workerPath).mtimeMs
if (newestTimeMs > workerMtimeMs) {
  console.log(`源码变动晚于当前构建产物 (${newestPath})`)
  process.exit(1)
}

fs.writeFileSync(
  stampPath,
  JSON.stringify({ sourceFp, workerSha, configSha, createdAt: new Date().toISOString() }, null, 2) + "\n"
)
process.exit(0)
EOF
}

REBUILD_REASON=""
if [ -n "$FORCE_BUILD" ]; then
  REBUILD_REASON="已指定 FORCE_BUILD=1"
else
  if ! REASON_OUT="$(build_stamp_tool check)"; then
    REBUILD_REASON="${REASON_OUT:-构建产物已过期}"
  fi
fi

if [ -n "$REBUILD_REASON" ]; then
  if [ "$BUILD_MODE" = "check" ]; then
    echo "构建产物校验未通过（$REBUILD_REASON），请先运行 pnpm run build:pages" >&2
    exit 2
  fi
  echo "== 构建产物需更新（$REBUILD_REASON），自动执行 pnpm run build:pages =="
  rm -f "$STAMP_FILE"
  (cd "$ROOT" && run_pnpm run build:pages)
  build_stamp_tool write
else
  echo "== 构建产物校验通过（与当前源码一致） =="
fi

# 优先读取 wrangler.json 里的绑定 ID（让本地 D1 迁移与 pages dev 指向同一个库），没有则用占位 ID
D1_NAME="moemail-db"
D1_ID="00000000-0000-4000-8000-000000000001"
KV_ID="00000000000000000000000000000001"
ATT_ID="00000000000000000000000000000002"
if [ -f "$ROOT/wrangler.json" ] && command -v jq >/dev/null 2>&1; then
  D1_NAME="$(jq -r '.d1_databases[0].database_name // "moemail-db"' "$ROOT/wrangler.json")"
  D1_ID="$(jq -r '.d1_databases[0].database_id // "00000000-0000-4000-8000-000000000001"' "$ROOT/wrangler.json")"
  KV_ID="$(jq -r '.kv_namespaces[0].id // "00000000000000000000000000000001"' "$ROOT/wrangler.json")"
  ATT_ID="$(jq -r '(.kv_namespaces[] | select(.binding == "ATTACHMENTS") | .id) // "00000000000000000000000000000002"' "$ROOT/wrangler.json")"
fi

TMP="$(mktemp -d)"
STATE="$TMP/state"
LOG="$TMP/pages-dev.log"
RESEND_PORT=$((PORT + 100))
PID=""
MOCK_PID=""

cleanup() {
  if [ -n "$PID" ]; then
    kill "$PID" 2>/dev/null || true
    # wrangler 会拉起 workerd 子进程，一起结束
    pkill -P "$PID" 2>/dev/null || true
    wait "$PID" 2>/dev/null || true
  fi
  if [ -n "$MOCK_PID" ]; then
    kill "$MOCK_PID" 2>/dev/null || true
    wait "$MOCK_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

export WRANGLER_SEND_METRICS=false
unset CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID || true

# 本机模拟 Resend 发信服务：测发信并发额度预占、4xx 明确拒收退回、5xx/连接中断保留预占
node -e '
  const http = require("node:http")
  let calls = 0
  const srv = http.createServer((req, res) => {
    if (req.method === "GET" && req.url === "/stats") {
      res.writeHead(200, { "Content-Type": "application/json" })
      res.end(JSON.stringify({ calls }))
      return
    }
    if (req.method === "POST" && req.url === "/reset") {
      calls = 0
      res.writeHead(200, { "Content-Type": "application/json" })
      res.end(JSON.stringify({ ok: true }))
      return
    }
    let body = ""
    req.on("data", (c) => (body += c))
    req.on("end", () => {
      calls++
      let to = ""
      try { to = (JSON.parse(body).to || [])[0] || "" } catch {}
      if (to === "reject422@example.com") {
        res.writeHead(422, { "Content-Type": "application/json" })
        res.end(JSON.stringify({ message: "Domain not verified" }))
        return
      }
      if (to === "error504@example.com") {
        res.writeHead(504, { "Content-Type": "application/json" })
        res.end(JSON.stringify({ message: "Upstream gateway timeout" }))
        return
      }
      if (to === "reset@example.com") {
        req.socket.destroy()
        return
      }
      setTimeout(() => {
        res.writeHead(200, { "Content-Type": "application/json" })
        res.end(JSON.stringify({ id: "re_mock_" + calls }))
      }, 250)
    })
  })
  srv.listen(Number(process.argv[1]), "127.0.0.1")
' "$RESEND_PORT" &
MOCK_PID=$!

mkdir -p "$STATE"
echo "== 应用本地 D1 迁移 =="
(cd "$ROOT" && CI=1 "$WRANGLER" d1 migrations apply "$D1_NAME" --local --persist-to "$STATE" 2>&1 \
  | grep -c "✅" | sed 's/^/已应用迁移数: /')

echo "== 启动本地测试实例 ($BASE) =="
# 在临时目录起 pages dev，避免被根目录 wrangler.json 干扰绑定参数
(cd "$TMP" && exec "$WRANGLER" pages dev "$STATIC" \
  --ip 127.0.0.1 --port "$PORT" \
  --compatibility-date 2024-03-20 --compatibility-flags nodejs_compat \
  --d1 "DB=$D1_ID" \
  --kv "SITE_CONFIG=$KV_ID" \
  --kv "ATTACHMENTS=$ATT_ID" \
  --binding AUTH_SECRET=local-test-secret-not-the-real-one-0123456789abcdef \
  --binding AUTH_TRUST_HOST=true \
  --binding "RESEND_API_URL=http://127.0.0.1:$RESEND_PORT/emails" \
  --persist-to "$STATE" \
  --show-interactive-dev-session=false) >"$LOG" 2>&1 &
PID=$!

READY=""
for _ in $(seq 1 90); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -m 20 -H 'X-Forwarded-Proto: http' "$BASE/zh-CN/login" 2>/dev/null || echo 000)
  if [ "$code" = "200" ]; then READY=1; break; fi
  kill -0 "$PID" 2>/dev/null || { echo "本地实例提前退出，日志如下：" >&2; tail -40 "$LOG" >&2; exit 1; }
  sleep 2
done
[ -n "$READY" ] || { echo "等待本地实例就绪超时，日志如下：" >&2; tail -40 "$LOG" >&2; exit 1; }

if [[ "$SUITES" == *" sec "* ]]; then
  echo "== 运行安全与功能回归套件 =="
  CONFIG_JSON="$CONFIG_JSON" "$ROOT/scripts/test/sec-suite.sh" "$BASE" local
fi

if [[ "$SUITES" == *" live "* ]]; then
  echo
  echo "== 运行部署前匿名验证（本机注册默认开启，REGISTER_EXPECT=400） =="
  REGISTER_EXPECT=400 "$ROOT/scripts/test/live-verify.sh" "$BASE"
fi

if [[ "$SUITES" == *" attachments "* ]]; then
  echo
  echo "== 运行附件与转发测试 =="
  STATE="$STATE" RESEND_MOCK="http://127.0.0.1:$RESEND_PORT" "$ROOT/scripts/test/attachments-suite.sh" "$BASE"
fi
