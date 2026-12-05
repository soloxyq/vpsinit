#!/usr/bin/python3 -I
"""proxy.bash's functions in a bash of their own, with sudo and curl replaced.

    python3 -B tests/test_proxy_bash.py

Each test starts bash with an empty environment, sources proxy.bash and calls one of its
functions. PATH names only a directory of stand-ins written here: `sudo` records what it was
asked and exits as the test says, `curl` answers each query site as the test says (proxy.bash
runs `command curl`, which skips shell functions, so the stand-in has to be found through
PATH). Neither the controller nor the network is reached.
"""
import sys
sys.dont_write_bytecode = True

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
PROXY_BASH = HERE.parent / 'proxy.bash'
BASH = '/bin/bash'
CONTROLLER = '/usr/local/sbin/xq-proxyctl'
# In the order proxy.bash asks them: icanhazip.com first since 2026-12 (a direct route on a WSL host reset
# api.ipify.org, 2026-12-04).
SITES = ('icanhazip.com', 'api.ipify.org')
# Documentation addresses (RFC 5737) for what the query sites answer.
EXIT = '192.0.2.10'
DIRECT = '198.51.100.20'
PROXY_ENV = ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY', 'no_proxy', 'NO_PROXY',
             'ftp_proxy', 'FTP_PROXY')
ON_FAILED = '公网出口 IP：获取失败，代理已开启且自检正常；这两个查询站点暂时没有应答，可稍后用 xq_proxystatus 复查。\n'
OFF_FAILED = '直连出口 IP：获取失败，代理已关闭；原网络可能不通，或这两个查询站点直连不可达。\n'
# Only shell builtins: PATH has nothing else.
SUDO = '''#!/bin/sh
printf 'sudo %s\\n' "$*" >> "$XQ_TEST_DIR/calls"
read -r code < "$XQ_TEST_DIR/sudo"
exit "$code"
'''
CURL = '''#!/bin/sh
printf 'curl %s\\n' "$*" >> "$XQ_TEST_DIR/calls"
for site; do :; done
{ read -r code; read -r body; } < "$XQ_TEST_DIR/site-${site#https://}" || exit 6
printf '%s' "$body"
exit "$code"
'''


@unittest.skipUnless(os.access(BASH, os.X_OK), f'no {BASH}')
class ProxyBashTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='xq-proxy-bash-test-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.bin = self.dir / 'bin'
        self.bin.mkdir()
        for name, text in (('sudo', SUDO), ('curl', CURL)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.sudo(0)
        self.ctl(0)
        for site in SITES:
            self.site(site, 0, EXIT)

    def sudo(self, code):
        (self.dir / 'sudo').write_text(f'{code}\n')

    def ctl(self, code, out=''):
        (self.dir / 'ctl').write_text(f'{code}\n{out}')

    def site(self, site, code, body=''):
        """What `curl` prints for this query site, and its exit status (22: --fail on an HTTP error)."""
        (self.dir / f'site-{site}').write_text(f'{code}\n{body}\n')

    def call(self, *words):
        """(status, stdout, stderr, the commands run, the proxy variables left) of one call in a new bash."""
        script = (f'{CONTROLLER}() {{\n'
                  '  printf "ctl %s\\n" "$*" >> "$XQ_TEST_DIR/calls"\n'
                  '  local c line\n'
                  '  { read -r c; while IFS= read -r line; do printf "%s\\n" "$line"; done; return "$c"; } < "$XQ_TEST_DIR/ctl"\n'
                  '}\n'
                  '. "$XQ_PROXY_BASH"\n'
                  + ''.join(f'export {name}=http://127.0.0.1:3128\n' for name in PROXY_ENV)
                  + '"$@"\nstatus=$?\n'
                  'for name in ' + ' '.join(PROXY_ENV) + '; do\n'
                  '  if [[ -v $name ]]; then printf "%s\\n" "$name" >> "$XQ_TEST_DIR/left"; fi\n'
                  'done\nexit "$status"\n')
        env = {'PATH': str(self.bin), 'HOME': str(self.dir), 'LANG': 'C.UTF-8', 'XQ_TEST_DIR': str(self.dir),
               'XQ_PROXY_BASH': str(PROXY_BASH)}
        done = subprocess.run([BASH, '--noprofile', '--norc', '-c', script, 'test', *words], env=env, cwd=self.dir,
                              capture_output=True, text=True, timeout=30)
        calls = self.dir / 'calls'
        left = self.dir / 'left'
        found = (done.returncode, done.stdout, done.stderr, calls.read_text().splitlines() if calls.exists() else [],
                 left.read_text().split() if left.exists() else [])
        calls.unlink(missing_ok=True)
        left.unlink(missing_ok=True)
        return found

    def queries(self, *sites):
        return [f'curl --disable -4 --silent --fail --connect-timeout 3 --max-time 8 https://{site}' for site in sites]

    def test_the_stand_ins_are_the_only_commands_found(self):
        code, out, err, calls, _ = self.call('type', '-P', 'sudo', 'curl', 'python3')
        self.assertEqual((code, out.split()), (1, [str(self.bin / 'sudo'), str(self.bin / 'curl')]), err)
        self.assertEqual(calls, [])

    def test_off_reports_the_direct_exit_ip(self):
        self.site(SITES[0], 0, DIRECT)
        self.assertEqual(self.call('xq_proxyoff'),
                         (0, f'直连出口 IP：{DIRECT}\n', '', [f'sudo {CONTROLLER} off', *self.queries(SITES[0])], []))

    def test_off_that_completed_returns_0_when_no_site_answers(self):
        """C8: OFF has completed; a lookup that fails is said, with why it may fail now, and changes nothing."""
        for site in SITES:
            self.site(site, 28)                                         # --max-time ran out
        self.assertEqual(self.call('xq_proxyoff'),
                         (0, '', OFF_FAILED, [f'sudo {CONTROLLER} off', *self.queries(*SITES)], []))
        self.site(SITES[0], 0, '<html>blocked</html>')                  # an answer that is no IPv4 address
        self.site(SITES[1], 0, DIRECT)
        self.assertEqual(self.call('xq_proxyoff'),
                         (0, f'直连出口 IP：{DIRECT}\n', '', [f'sudo {CONTROLLER} off', *self.queries(*SITES)], []))

    def test_off_that_failed_returns_1_and_looks_nothing_up(self):
        self.sudo(1)
        self.assertEqual(self.call('xq_proxyoff'), (1, '', '', [f'sudo {CONTROLLER} off'], list(PROXY_ENV)))

    def test_off_with_arguments_runs_nothing(self):
        self.assertEqual(self.call('xq_proxyoff', 'now'), (2, '', '', [], list(PROXY_ENV)))

    def test_on_returns_the_controllers_result_and_reports_the_exit_ip(self):
        self.assertEqual(self.call('xq_proxyon'),
                         (0, f'公网出口 IP：{EXIT}\n', '', [f'sudo {CONTROLLER} on', *self.queries(SITES[0])], []))
        # 2026-12: ON has completed (the controller's status, its DNS probe included, returned 0); two
        # third-party sites that do not answer are said on stderr, not a failure of ON (it was 1).
        for site in SITES:
            self.site(site, 22)
        self.assertEqual(self.call('xq_proxyon'),
                         (0, '', ON_FAILED, [f'sudo {CONTROLLER} on', *self.queries(*SITES)], []))
        self.sudo(1)
        self.assertEqual(self.call('xq_proxyon'), (1, '', '', [f'sudo {CONTROLLER} on'], list(PROXY_ENV)))
        self.assertEqual(self.call('xq_proxyon', '16791'),
                         (2, '', '用法：xq_proxyon（使用 Karing 全代理端口 4066）\n', [], list(PROXY_ENV)))

    def test_status_returns_the_controllers_status(self):
        for code in (0, 1):
            with self.subTest(code=code):
                self.sudo(code)
                self.assertEqual(self.call('xq_proxystatus'),
                                 (code, '', '', [f'sudo {CONTROLLER} status'], list(PROXY_ENV)))
                self.assertEqual(self.call('xq_proxystatus', '--local'),
                                 (code, '', '', [f'sudo {CONTROLLER} status --local'], list(PROXY_ENV)))
                self.ctl(code, 'out\n')
                self.assertEqual(self.call('xq_proxystatus', '--quick'),
                                 (code, 'out\n', '', [f'ctl status --quick'], list(PROXY_ENV)))
                self.assertEqual(self.call('xq_proxystatus', '--fingerprint'),
                                 (code, 'out\n', '', [f'ctl fingerprint'], list(PROXY_ENV)))

    def test_status_with_arguments_is_refused_with_its_usage(self):
        """C8: an argument used to be ignored silently."""
        for words in (('-v',), ('on',), ('a', 'b'), ('--local', 'x'), ('--quick', '--local')):
            with self.subTest(words=words):
                self.assertEqual(self.call('xq_proxystatus', *words),
                                 (2, '', '用法：xq_proxystatus [--local|--quick|--fingerprint]\n', [], list(PROXY_ENV)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
