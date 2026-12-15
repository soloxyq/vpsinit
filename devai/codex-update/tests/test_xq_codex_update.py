#!/usr/bin/env python3
"""Offline regression tests for Linux xq_codex_update. No network or real ~/.codex touched."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "xq_codex_update"

FAKE_NPM = r'''#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path

state = json.loads(Path(os.environ["FIXTURE_JSON"]).read_text())
log = Path(os.environ["EVENTS_LOG"])
args = sys.argv[1:]

if args == ["prefix", "-g"]:
    print(os.environ["FAKE_PREFIX"])
    sys.exit(0)
if args == ["root", "-g"]:
    print(str(Path(os.environ["FAKE_PREFIX"]) / "lib/node_modules"))
    sys.exit(0)
if args[:3] == ["view", "-g", "@openai/codex@latest"] and args[3] == "version":
    with log.open("a") as fh:
        fh.write("npm_view\n")
    if state.get("expect_proxy"):
        expected = [f"--proxy={state['expect_proxy']}", f"--https-proxy={state['expect_proxy']}"]
        if args[4:] != expected:
            print(f"wrong proxy args: {args}", file=sys.stderr)
            sys.exit(2)
    if state.get("npm_view_fails"):
        print(state.get("npm_view_err", "npm ERR! network error"), file=sys.stderr)
        sys.exit(1)
    print(state["npm_version"])
    sys.exit(0)
if args[:2] == ["install", "-g"]:
    with log.open("a") as fh:
        fh.write("cli_install\n")
    if args[2] != f"@openai/codex@{state['npm_version']}":
        print(f"wrong target: {args}", file=sys.stderr)
        sys.exit(2)
    if state.get("npm_fails"):
        sys.exit(1)
    bin_dir = Path(os.environ["FAKE_PREFIX"]) / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "codex.ver").write_text(f"codex-cli {state.get('cli_after', state['npm_version'])}\n")
    shutil.copyfile(os.environ["CODEX_SHIM"], bin_dir / "codex")
    (bin_dir / "codex").chmod(0o755)
    sys.exit(0)
print(f"unexpected npm args: {args}", file=sys.stderr)
sys.exit(99)
'''

FAKE_CURL = r'''#!/usr/bin/env python3
import hashlib, json, os, sys
from pathlib import Path

state = json.loads(Path(os.environ["FIXTURE_JSON"]).read_text())
log = Path(os.environ["EVENTS_LOG"])
args = sys.argv[1:]

out_path = None
url = None
i = 0
while i < len(args):
    if args[i] == "-o":
        out_path = args[i + 1]
        i += 2
    elif args[i] in ("--proto", "--proto-redir", "--connect-timeout", "--max-time", "--proxy"):
        if args[i] == "--proxy" and state.get("expect_proxy") and args[i + 1] != state["expect_proxy"]:
            print(f"wrong curl proxy: {args[i+1]}", file=sys.stderr)
            sys.exit(2)
        i += 2
    elif args[i].startswith("-"):
        i += 1
    else:
        url = args[i]
        i += 1

def installer_body(source):
    return (
        f"#!/bin/sh\n"
        f"echo 'install_{source}' >> \"$EVENTS_LOG\"\n"
        f"env | grep -E '^(CODEX_|HTTP_PROXY=|HTTPS_PROXY=)' | sort > \"$ENV_CAPTURE\"\n"
        f"if [ \"$CODEX_INSTALL_DAEMON_ONLY\" != '1' ] || [ \"$CODEX_RELEASE\" != 'latest' ]; then exit 42; fi\n"
        f"mkdir -p \"$CODEX_HOME/packages/app-server-daemon/releases/0.177.4-x86_64-unknown-linux-musl/bin\"\n"
        f"printf 'codex-cli %s\\n' \"{state.get('daemon_after', '0.177.4')}\" > \"$CODEX_HOME/packages/app-server-daemon/releases/0.177.4-x86_64-unknown-linux-musl/bin/codex.ver\"\n"
        f"cp \"$CODEX_SHIM\" \"$CODEX_HOME/packages/app-server-daemon/releases/0.177.4-x86_64-unknown-linux-musl/bin/codex\"\n"
        f"chmod +x \"$CODEX_HOME/packages/app-server-daemon/releases/0.177.4-x86_64-unknown-linux-musl/bin/codex\"\n"
        f"ln -sfn \"$CODEX_HOME/packages/app-server-daemon/releases/0.177.4-x86_64-unknown-linux-musl\" \"$CODEX_HOME/packages/app-server-daemon/current\"\n"
    ).encode()

def emit(data: bytes):
    if out_path:
        Path(out_path).write_bytes(data)
    else:
        sys.stdout.buffer.write(data)

if url == "https://releases.openai.com/codex/channels/latest":
    with log.open("a") as fh:
        fh.write("meta_OpenAI\n")
    mode = state.get("primary", "ok")
    if mode == "error":
        print("curl: (28) timeout https://user:PRIVATE_VALUE@proxy.local/path?token=PRIVATE_VALUE", file=sys.stderr)
        sys.exit(28)
    if mode == "missing":
        emit(json.dumps({"name": "release"}).encode())
        sys.exit(0)
    if mode == "invalid":
        emit(json.dumps({"tag_name": "rust-v0.179.0-beta.1"}).encode())
        sys.exit(0)
    if mode == "leading_zero":
        emit(json.dumps({"tag_name": "rust-v0.177.04"}).encode())
        sys.exit(0)
    body = installer_body("OpenAI")
    sha = hashlib.sha256(body).hexdigest()
    if state.get("primary_bad_digest"):
        sha = "0" * 64
    meta = {
        "tag_name": f"rust-v{state.get('daemon_latest', '0.177.4')}",
        "assets": [
            {
                "name": "install.sh",
                "digest": "" if state.get("primary_no_digest") else f"sha256:{sha}",
                "browser_download_url": "https://releases.openai.com/codex/releases/0.177.4/install.sh",
            }
        ],
    }
    emit(json.dumps(meta).encode())
    sys.exit(0)

if url == "https://api.github.com/repos/openai/codex/releases/latest":
    with log.open("a") as fh:
        fh.write("meta_GitHub\n")
    if state.get("backup_fails"):
        print("curl: (22) 502 Bad Gateway", file=sys.stderr)
        sys.exit(22)
    body = installer_body("GitHub")
    sha = hashlib.sha256(body).hexdigest()
    if state.get("backup_bad_digest"):
        sha = "f" * 64
    meta = {
        "tag_name": f"rust-v{state.get('backup_version', state.get('daemon_latest', '0.177.4'))}",
        "assets": [
            {
                "name": "install.sh",
                "digest": f"sha256:{sha}",
                "browser_download_url": "https://github.com/openai/codex/releases/download/rust-v0.177.4/install.sh",
            }
        ],
    }
    emit(json.dumps(meta).encode())
    sys.exit(0)

if url == "https://releases.openai.com/codex/releases/0.177.4/install.sh":
    with log.open("a") as fh:
        fh.write("dl_OpenAI\n")
    if state.get("installer_primary_err"):
        print("502 Bad Gateway", file=sys.stderr)
        sys.exit(22)
    emit(installer_body("OpenAI"))
    sys.exit(0)

if url == "https://github.com/openai/codex/releases/download/rust-v0.177.4/install.sh":
    with log.open("a") as fh:
        fh.write("dl_GitHub\n")
    if state.get("installer_backup_err"):
        print("503 Service Unavailable", file=sys.stderr)
        sys.exit(22)
    emit(installer_body("GitHub"))
    sys.exit(0)

print(f"unexpected url: {url}", file=sys.stderr)
sys.exit(99)
'''

CODEX_SHIM = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

here = Path(__file__).resolve().parent
state_path = Path(os.environ["DAEMON_STATE_JSON"])
log = Path(os.environ["EVENTS_LOG"])
args = sys.argv[1:]

if args == ["--version"]:
    print((here / "codex.ver").read_text().strip())
    sys.exit(0)

if args == ["app-server", "daemon", "version"]:
    with log.open("a") as fh:
        fh.write("daemon_version\n")
    st = json.loads(state_path.read_text())
    if st.get("stderr"):
        print(st["stderr"], file=sys.stderr)
    if st.get("stdout") is not None:
        print(st["stdout"])
    else:
        print(json.dumps({"status": st.get("status", "running"), "appServerVersion": st.get("running", "0.177.4")}))
    sys.exit(int(st.get("exit_code", 0)))

if args == ["app-server", "daemon", "restart"]:
    with log.open("a") as fh:
        fh.write("daemon_restart\n")
    st = json.loads(state_path.read_text())
    if st.get("restart_fail"):
        print(st.get("restart_err", "restart error Authorization: Bearer PRIVATE_VALUE"), file=sys.stderr)
        sys.exit(5)
    st["status"] = st.get("after_status", "running")
    st["running"] = st.get("after_version", "0.177.4")
    st["exit_code"] = st.get("after_exit", 0)
    st["stderr"] = st.get("after_stderr", "")
    st["stdout"] = None
    state_path.write_text(json.dumps(st))
    sys.exit(0)

print(f"unexpected codex args: {args}", file=sys.stderr)
sys.exit(99)
'''


class XqCodexUpdateTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="test-xq-codex-")
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.fake_bin = self.root / "fakebin"
        self.fake_bin.mkdir()
        self.prefix = self.root / "npm-prefix"
        (self.prefix / "bin").mkdir(parents=True)
        (self.prefix / "lib/node_modules/@openai/codex").mkdir(parents=True)
        self.codex_home = self.root / "codex-home"
        self.codex_home.mkdir()
        self.events = self.root / "events.log"
        self.env_capture = self.root / "installer.env"
        self.fixture_json = self.root / "fixture.json"
        self.daemon_state_json = self.root / "daemon_state.json"
        self.shim_path = self.root / "codex_shim.py"

        for name, content in (("npm", FAKE_NPM), ("curl", FAKE_CURL)):
            p = self.fake_bin / name
            p.write_text(content)
            p.chmod(0o755)
        self.shim_path.write_text(CODEX_SHIM)
        self.shim_path.chmod(0o755)

    def install_fake_cli(self, ver):
        bin_dir = self.prefix / "bin"
        (bin_dir / "codex.ver").write_text(f"codex-cli {ver}\n")
        shutil.copyfile(self.shim_path, bin_dir / "codex")
        (bin_dir / "codex").chmod(0o755)

    def install_fake_daemon(self, ver):
        rel = self.codex_home / f"packages/app-server-daemon/releases/{ver}-x86_64-unknown-linux-musl"
        (rel / "bin").mkdir(parents=True, exist_ok=True)
        (rel / "bin/codex.ver").write_text(f"codex-cli {ver}\n")
        shutil.copyfile(self.shim_path, rel / "bin/codex")
        (rel / "bin/codex").chmod(0o755)
        cur = self.codex_home / "packages/app-server-daemon/current"
        if cur.is_symlink() or cur.exists():
            cur.unlink()
        cur.symlink_to(rel)

    def run_cmd(self, cli="0.178.0", daemon="0.177.4", fixture=None, daemon_state=None, args=("--check",), stdin_text=""):
        if cli is not None:
            self.install_fake_cli(cli)
        if daemon is not None:
            self.install_fake_daemon(daemon)
        f = {"npm_version": "0.178.0", "daemon_latest": "0.177.4"}
        if fixture:
            f.update(fixture)
        self.fixture_json.write_text(json.dumps(f))
        ds = {"status": "running", "running": "0.177.4", "exit_code": 0, "stderr": ""}
        if daemon_state:
            ds.update(daemon_state)
        self.daemon_state_json.write_text(json.dumps(ds))
        self.events.write_text("")
        if self.env_capture.exists():
            self.env_capture.unlink()

        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.root),
            "CODEX_HOME": str(self.codex_home),
            "FAKE_PREFIX": str(self.prefix),
            "FIXTURE_JSON": str(self.fixture_json),
            "DAEMON_STATE_JSON": str(self.daemon_state_json),
            "EVENTS_LOG": str(self.events),
            "ENV_CAPTURE": str(self.env_capture),
            "CODEX_SHIM": str(self.shim_path),
            "NO_COLOR": "1",
        }
        proc = subprocess.run(
            ["/usr/bin/bash", str(SCRIPT), *args],
            env=env,
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=15,
        )
        events = [line for line in self.events.read_text().splitlines() if line]
        combined = proc.stdout + "\n" + proc.stderr
        self.assertNotIn("PRIVATE_VALUE", combined, f"Credential leaked:\n{combined}")
        return proc, events

    def test_bash_syntax(self):
        proc = subprocess.run(["/usr/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_fallback_metadata_modes(self):
        for mode in ("error", "missing", "invalid", "leading_zero"):
            with self.subTest(mode=mode):
                self.setUp()
                proc, events = self.run_cmd(fixture={"primary": mode})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(events, ["npm_view", "meta_OpenAI", "meta_GitHub", "daemon_version"])
                self.assertIn("正常运行", proc.stdout)

    def test_both_metadata_sources_fail_and_redact(self):
        proc, events = self.run_cmd(fixture={"primary": "error", "backup_fails": True}, args=())
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("OpenAI", proc.stderr)
        self.assertIn("GitHub", proc.stderr)
        self.assertIn("已脱敏", proc.stderr)
        self.assertEqual(events, ["npm_view", "meta_OpenAI", "meta_GitHub"])

    def test_check_only_reports_updates_and_pending_restart(self):
        proc, events = self.run_cmd(
            cli="0.175.0",
            daemon="0.177.3",
            daemon_state={"running": "0.177.2"},
            args=("--check",),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertRegex(proc.stdout, r"CLI\s+0\.175\.0 → 0\.178\.0\s+\[可更新\]")
        self.assertRegex(proc.stdout, r"daemon\s+0\.177\.3 → 0\.177\.4\s+\[可更新\]")
        self.assertRegex(proc.stdout, r"运行中\s+0\.177\.2 → 0\.177\.3\s+\[待重启\]")
        self.assertEqual(events, ["npm_view", "meta_OpenAI", "daemon_version"])

    def test_uninstalled_check(self):
        proc, events = self.run_cmd(cli=None, daemon=None, args=("-Check",))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("未安装 → 0.178.0  [可安装]", proc.stdout)
        self.assertIn("未安装 → 0.177.4  [可安装]", proc.stdout)
        self.assertEqual(events, ["npm_view", "meta_OpenAI"])

    def test_fresh_install_both_and_stopped_daemon(self):
        proc, events = self.run_cmd(
            cli=None,
            daemon=None,
            daemon_state={"status": "notRunning"},
            args=(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            events,
            ["npm_view", "meta_OpenAI", "cli_install", "dl_OpenAI", "install_OpenAI", "daemon_version"],
        )
        self.assertIn("CLI     0.178.0  [已是最新]", proc.stdout)
        self.assertIn("daemon  0.177.4  [已是最新]", proc.stdout)
        self.assertIn("[未运行]", proc.stdout)
        captured = self.env_capture.read_text()
        self.assertIn("CODEX_INSTALL_IF_CURRENT=0", captured)
        self.assertIn("CODEX_MANAGED_BY_NPM=1", captured)
        self.assertIn("CODEX_RELEASE=latest", captured)

    def test_installer_bad_sha_falls_back_to_github(self):
        proc, events = self.run_cmd(
            daemon="0.177.3",
            fixture={"primary_bad_digest": True},
            daemon_state={"running": "0.177.4"},
            args=(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            events,
            ["npm_view", "meta_OpenAI", "dl_OpenAI", "meta_GitHub", "dl_GitHub", "install_GitHub", "daemon_version"],
        )
        captured = self.env_capture.read_text()
        self.assertIn("CODEX_INSTALL_IF_CURRENT=1", captured)
        self.assertIn("CODEX_UPDATE_FROM_RELEASE=0.177.3-x86_64-unknown-linux-musl", captured)

    def test_installer_both_bad_sha_refused(self):
        proc, events = self.run_cmd(
            daemon="0.177.3",
            fixture={"primary_bad_digest": True, "backup_bad_digest": True},
            args=(),
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("SHA-256", proc.stderr)
        self.assertNotIn("install_OpenAI", events)
        self.assertNotIn("install_GitHub", events)

    def test_install_lock_held_refuses_without_touching_updater(self):
        lock_file = self.codex_home / "packages/app-server-daemon/install.lock"
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock_file.touch()
        with lock_file.open("r+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                proc, events = self.run_cmd(daemon="0.177.3", args=())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("安装锁", proc.stderr)
        self.assertNotIn("dl_OpenAI", events)

    def test_no_downgrade_with_prerelease_and_build(self):
        proc, events = self.run_cmd(
            cli="0.179.0-alpha.1+build.9",
            daemon="0.178.0",
            daemon_state={"running": "0.178.0"},
            args=(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[本地较新，发布版 0.178.0]", proc.stdout)
        self.assertIn("[本地较新，发布版 0.177.4]", proc.stdout)
        self.assertIn("正常运行", proc.stdout)
        self.assertEqual(events, ["npm_view", "meta_OpenAI", "daemon_version"])

    def test_npm_failure_stops_daemon_install(self):
        proc, events = self.run_cmd(
            cli="0.175.0",
            daemon="0.177.3",
            fixture={"npm_fails": True},
            args=(),
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("npm 更新失败", proc.stderr)
        self.assertEqual(events, ["npm_view", "meta_OpenAI", "cli_install"])

    def test_restart_defer_and_confirm_and_mismatch(self):
        # Defer on 'n'
        proc, events = self.run_cmd(daemon_state={"running": "0.177.3"}, args=(), stdin_text="n\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("待重启", proc.stdout)
        self.assertIn("暂未重启", proc.stderr)
        self.assertEqual(events, ["npm_view", "meta_OpenAI", "daemon_version"])

        # Confirm with 'yes'
        self.setUp()
        proc, events = self.run_cmd(
            daemon_state={"running": "0.177.3", "after_version": "0.177.4"},
            args=(),
            stdin_text="yes\n",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(events, ["npm_view", "meta_OpenAI", "daemon_version", "daemon_restart", "daemon_version"])
        self.assertIn("运行中  0.177.4  [正常运行]", proc.stdout)

        # Auto-yes (-y) with version mismatch after restart
        self.setUp()
        proc, events = self.run_cmd(
            daemon_state={"running": "0.177.3", "after_version": "0.177.3"},
            args=("-y",),
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("重启后版本不符", proc.stderr)

    def test_linux_control_socket_refused_respects_daemon_lock(self):
        dlock = self.codex_home / "app-server-daemon/daemon.lock"
        dlock.parent.mkdir(parents=True, exist_ok=True)
        dlock.touch()
        err = (
            f"Error: failed to connect to {self.codex_home}/app-server-control/app-server-control.sock\n\n"
            "Caused by:\n    Connection refused (os error 111)"
        )
        # Unlocked daemon.lock -> conclusively stopped
        proc, _ = self.run_cmd(daemon_state={"exit_code": 1, "stdout": "", "stderr": err})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[未运行]", proc.stdout)

        # Locked daemon.lock -> must NOT misreport as stopped!
        with dlock.open("r+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                proc, _ = self.run_cmd(daemon_state={"exit_code": 1, "stdout": "", "stderr": err})
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("[未运行]", proc.stdout)
        self.assertIn("运行状态未知", proc.stderr)

    def test_unknown_state_redacts_stderr_and_never_echoes_stdout(self):
        for err in (
            "socket error: Bearer\r\nPRIVATE_VALUE",
            "proxy https:\r\n//user:\r\n  PRIVATE_VALUE@example.invalid/ failed: 407",
            "proxy 502https:\r\n//user:PRIVATE_VALUE@example.invalid/ failed",
            "GET https://releases.example.invalid/very/long/download/\r\n  subpath/file?\r\n  sig=PRIVATE_VALUE",
            "GET https://releases.example.invalid/dl/manifest.json?\r\n  PRIVATE_VALUE",
            "GET latest.json?\r\nsig=PRIVATE_VALUE",
        ):
            with self.subTest(err=err):
                self.setUp()
                proc, _ = self.run_cmd(
                    daemon_state={
                        "exit_code": 7,
                        "stdout": '{"secret":"PRIVATE_VALUE"}',
                        "stderr": err,
                    }
                )
                self.assertEqual(proc.returncode, 0)
                self.assertIn("运行状态未知", proc.stderr)
                self.assertIn("退出码 7", proc.stderr)
                self.assertIn("已脱敏", proc.stderr)
                self.assertNotIn("正常运行", proc.stdout)
                self.assertNotIn("未运行", proc.stdout)

    def test_redaction_stays_linear_on_long_tokens(self):
        # Old nested quantifiers needed seconds to days for these inputs.
        for err in ("connect https://" + "a" * 40 + " failed", "x" * 100000):
            with self.subTest(size=len(err)):
                self.setUp()
                start = time.monotonic()
                proc, _ = self.run_cmd(daemon_state={"exit_code": 7, "stdout": "", "stderr": err})
                self.assertLess(time.monotonic() - start, 10)
                self.assertIn("运行状态未知", proc.stderr)

    def test_invalid_versions_rejected(self):
        proc, _ = self.run_cmd(cli="0.177")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("无法读取版本", proc.stderr)

        self.setUp()
        proc, _ = self.run_cmd(fixture={"npm_version": "0.0178.0"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("查询 npm 最新版本失败", proc.stderr)

        self.setUp()
        proc, _ = self.run_cmd(daemon_state={"running": "0.177"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("运行中的 daemon 版本格式无效", proc.stderr)

    def test_invalid_daemon_json(self):
        proc, _ = self.run_cmd(daemon_state={"stdout": "{broken"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("无法解析", proc.stderr)

    def test_proxy_forwarding_and_unreachable_proxy_rejection(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            port = srv.getsockname()[1]
            proxy_url = f"http://127.0.0.1:{port}"
            proc, events = self.run_cmd(
                daemon="0.177.3",
                fixture={"expect_proxy": proxy_url},
                args=("--proxy", proxy_url),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("install_OpenAI", events)
            captured = self.env_capture.read_text()
            self.assertIn(f"HTTP_PROXY={proxy_url}", captured)
            self.assertIn(f"HTTPS_PROXY={proxy_url}", captured)

        # Invalid scheme rejected
        self.setUp()
        proc, _ = self.run_cmd(args=("--proxy", "ftp://127.0.0.1:3066", "--check"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("代理 URL", proc.stderr)


if __name__ == "__main__":
    unittest.main()
