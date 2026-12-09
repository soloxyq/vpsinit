"""Exercise the interactive installer without a Docker daemon or network."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1]
CID = 'a' * 64
IMAGE_ID = 'sha256:' + 'b' * 64
FAKE_TOOL = """#!/usr/bin/env python3
import json
import os
import signal
import sys
import time
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ['FAKE_STATE'])
with (root / 'calls').open('a') as log:
    print(json.dumps([tool, *args]), file=log)
if tool == 'curl':
    sys.exit(int(os.environ.get('FAIL_PROXY', '0')))
verb, _, name = os.environ.get('SIGNAL_AT', '').partition(' ')
if args[0] == verb:
    os.kill(os.getppid(), getattr(signal, 'SIG' + name))
if args[0] == 'info':
    print(os.environ.get('FAKE_SECURITY_OPTIONS', 'name=seccomp,profile=builtin'))
elif args[:2] == ['container', 'ls']:
    print(os.environ.get('EXISTING', ''))
elif args[0] == 'build' and '--iidfile' in args:
    Path(args[args.index('--iidfile') + 1]).write_text('sha256:' + 'b' * 64)
    (root / 'built.json').write_bytes((Path(args[-1]) / 'sing-box.json').read_bytes())
elif args[0] == 'create':
    if os.environ.get('LOSE_RACE'):
        sys.exit(1)
    print('a' * 64)
elif args[0] == 'rm' and 'PAUSE_RM' in os.environ:
    signal.signal(signal.SIGINT, lambda *_: sys.exit('interrupted'))      # as a client that cancels what it does
    (root / 'paused').touch()
    deadline = time.monotonic() + 90
    while root.exists() and not (root / 'go-on').exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    (root / 'removed').touch()
elif args[0] == 'logs' and 'FAIL_LOGS' in os.environ or args[0] == 'rm' and 'FAIL_RM' in os.environ:
    sys.exit(1)
elif args[0] == 'inspect':
    print('true')
elif args[0] == 'exec' and 'docker-tun-status' in args:
    sys.exit(int(os.environ.get('FAIL_LOCAL' if '--local' in args else 'FAIL_STATUS', '0')))
elif args[0] == 'exec' and '-i' in args:
    (root / 'key.stdin').write_bytes(sys.stdin.buffer.read())
elif args[0] not in ('info', 'build', 'start', 'exec', 'image', 'update', 'logs', 'rm'):
    sys.exit('unexpected docker command: ' + repr(args))
"""


def setUpModule():
    """A shell cannot trap what it was started with ignored, as under nohup or in the background of a script."""
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        if signal.getsignal(number) == signal.SIG_IGN:
            signal.signal(number, signal.SIG_DFL)


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'source with spaces'
        self.bin = self.root / 'tools'
        self.bin.mkdir()
        self.source.mkdir()
        for file in SOURCE.iterdir():
            if file.is_file():
                shutil.copy2(file, self.source)
        self.template = (self.source / 'sing-box.json').read_bytes()
        for tool in ('docker', 'curl'):
            file = self.bin / tool
            file.write_text(FAKE_TOOL)
            file.chmod(0o755)
        (self.bin / 'sleep').symlink_to('/bin/true')
        # Only the privileges and architecture preconditions are stubbed.
        bash_env = self.root / 'bash-env'
        bash_env.write_text(
            'test() { if [[ $# == 2 && $1 == -c && $2 == /dev/net/tun ]]; then '
            'return 0; fi; if [[ $* == "-e /proc/net/ip_tables_names" ]]; then '
            '[[ -z ${FAKE_NO_IP_TABLES-} ]]; return; fi; builtin test "$@"; }\n'
            'stat() { if [[ $* == "-Lc %u %g %a /dev/net/tun" ]]; then '
            'echo "${FAKE_TUN_UID:-0} ${FAKE_TUN_GID:-0} ${FAKE_TUN_MODE:-666}"; '
            'else command stat "$@"; fi; }\n'
            'uname() { if [[ $* == -sm ]]; then echo "Linux x86_64"; else command uname "$@"; fi; }\n'
        )
        (self.source / 'prepare-core.sh').write_text(
            '#!/bin/bash\nprintf "%s" "${1:-download}" > "$FAKE_STATE/core-input"\n'
        )
        self.temp = self.root / 'temp'
        self.temp.mkdir()
        self.env = dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.defpath}', TMPDIR=str(self.temp),
                        FAKE_STATE=str(self.root), BASH_ENV=str(bash_env))

    def run_install(self, *args, answers='10.42.3.4\n9999\n', **env):
        result = subprocess.run(['bash', str(self.source / 'install.sh'), *args], cwd=self.root,
                                input=answers, text=True, capture_output=True, timeout=10,
                                env={**self.env, **env})
        self.assertEqual(self.template, (self.source / 'sing-box.json').read_bytes())
        self.assertEqual(list(self.temp.iterdir()), [], 'left behind')
        return result

    def calls(self, tool):
        path = self.root / 'calls'
        records = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [args for name, *args in records if name == tool]

    def test_requires_explicit_valid_endpoint_before_network_or_build(self):
        for answers in ('', '\n\n', '192.0.2.3\n\n', 'example.com\n1080\n', '10.0.0.2\n0\n',
                        '10.0.0.2\n65536\n', '10.0.0.2\nfoo\n', '172.31.255.2\n1080\n'):
            with self.subTest(answers=answers):
                self.assertNotEqual(self.run_install(answers=answers).returncode, 0)
                self.assertEqual(self.calls('docker'), [])
                self.assertEqual(self.calls('curl'), [])
                self.assertFalse((self.root / 'core-input').exists())

    def test_help(self):
        result = self.run_install('--help', answers='')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--pubkey', result.stdout)
        self.assertEqual(self.calls('docker'), [])

    def test_check_changes_nothing(self):
        result = self.run_install('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('没有改动', result.stdout)
        self.assertEqual([cmd[0] for cmd in self.calls('docker')], ['info', 'container'])
        self.assertEqual(len(self.calls('curl')), 1)
        self.assertFalse((self.root / 'core-input').exists())
        self.assertNotEqual(self.run_install('--check', EXISTING='old-id').returncode, 0)
        self.assertNotEqual(self.run_install('--check', FAIL_PROXY='1').returncode, 0)

    def test_host_that_the_scheme_cannot_run_on_is_refused_before_anything(self):
        for env, said in (({'FAKE_NO_IP_TABLES': '1'}, 'sudo modprobe ip_tables'),
                          ({'FAKE_TUN_MODE': '600'}, 'UID 990'),
                          ({'FAKE_TUN_MODE': '660'}, 'UID 990'),
                          ({'FAKE_TUN_MODE': '664'}, 'UID 990'), ({'FAKE_TUN_MODE': '662'}, 'UID 990')):
            for args in ((), ('--check',)):
                with self.subTest(env=env, args=args):
                    (self.root / 'calls').unlink(missing_ok=True)
                    result = self.run_install(*args, **env)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(said, result.stderr)
                    verbs = [cmd[0] for cmd in self.calls('docker')]
                    self.assertEqual(verbs, [] if 'FAKE_NO_IP_TABLES' in env else ['info'])
                    self.assertEqual(self.calls('curl'), [])
        self.assertEqual(self.run_install('--check', FAKE_TUN_MODE='667').returncode, 0)

    def test_device_permissions_use_the_cores_owner_or_group_before_other(self):
        for owner, group, mode, expected in (
                ('990', '0',   '600', 0),
                ('0',   '990', '660', 0),
                ('990', '990', '466', 1),
                ('0',   '990', '606', 1)):
            with self.subTest(owner=owner, group=group, mode=mode):
                result = self.run_install('--check', FAKE_TUN_UID=owner, FAKE_TUN_GID=group,
                                          FAKE_TUN_MODE=mode)
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_remapped_device_requires_an_in_container_check(self):
        for option in ('name=rootless', 'name=userns'):
            with self.subTest(option=option):
                result = self.run_install('--check', FAKE_SECURITY_OPTIONS=option, FAKE_TUN_MODE='600')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('设备权限需在容器启动后验证', result.stderr)

    def test_core_that_never_becomes_ready_removes_the_container(self):
        result = self.run_install(FAIL_LOCAL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('上面是容器里的诊断', result.stderr)
        docker = self.calls('docker')
        self.assertEqual([cmd for cmd in docker if cmd[0] == 'rm'], [['rm', '-f', CID]])
        # The local status, 30 times and once more to show what it says.
        self.assertEqual(docker.count(['exec', CID, 'docker-tun-status', '--local']), 31)
        self.assertNotIn(['exec', CID, 'docker-tun-status'], docker)
        self.assertNotIn('update', [cmd[0] for cmd in docker])

    def test_existing_container_is_untouched(self):
        self.assertNotEqual(self.run_install(EXISTING='old-id').returncode, 0)
        self.assertEqual([cmd[0] for cmd in self.calls('docker')], ['info', 'container'])
        self.assertEqual(self.calls('curl'), [])

    def test_failed_upstream_stops_before_build(self):
        self.assertNotEqual(self.run_install(FAIL_PROXY='1').returncode, 0)
        self.assertNotIn('build', [cmd[0] for cmd in self.calls('docker')])
        self.assertFalse((self.root / 'core-input').exists())

    def test_success_uses_prompted_settings_and_verifies_container(self):
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        curl, = self.calls('curl')
        self.assertEqual(curl[curl.index('--proxy') + 1], 'socks5h://10.42.3.4:9999')
        settings = json.loads((self.root / 'built.json').read_bytes())
        upstream, = (out for out in settings['outbounds'] if out['tag'] == settings['route']['final'])
        self.assertEqual((upstream['server'], upstream['server_port']), ('10.42.3.4', 9999))
        docker = self.calls('docker')
        create, = (args for args in docker if args[0] == 'create')
        for arg in ('--device=/dev/net/tun', '--cap-add=NET_ADMIN', '16798:22',
                    'docker-tun-home:/home/dev', IMAGE_ID):
            self.assertIn(arg, create)
        # Only what passed may come back by itself.
        self.assertFalse([arg for arg in create if arg.startswith('--restart')])
        self.assertLess(docker.index(['exec', CID, 'docker-tun-status']),
                        docker.index(['update', '--restart=always', CID]))
        self.assertEqual((self.root / 'core-input').read_text(), 'download')
        self.assertNotIn('rm', [cmd[0] for cmd in docker])

    def test_optional_key_port_and_local_archive(self):
        key = self.root / 'client key.pub'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key.with_suffix(''))],
                       check=True)
        archive = self.root / 'offline core.tar.gz'
        archive.touch()
        result = self.run_install('--pubkey', str(key), '--ssh-port', '2208', '--archive', str(archive))
        self.assertEqual(result.returncode, 0, result.stderr)
        create, = (args for args in self.calls('docker') if args[0] == 'create')
        self.assertIn('2208:22', create)
        self.assertEqual((self.root / 'core-input').read_text(), str(archive))
        self.assertEqual((self.root / 'key.stdin').read_bytes(), key.read_bytes())

    def test_interrupt_does_not_reach_the_client_that_removes_the_container(self):
        process = subprocess.Popen(['bash', str(self.source / 'install.sh')], cwd=self.root, text=True,
                                   start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env={**self.env, 'FAIL_STATUS': '1', 'PAUSE_RM': '1'})
        self.addCleanup(process.kill)
        with process.stdin as answers:
            answers.write('10.42.3.4\n9999\n')
        deadline = time.monotonic() + 20
        while not (self.root / 'paused').exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        os.killpg(process.pid, signal.SIGINT)
        time.sleep(0.2)
        (self.root / 'go-on').touch()
        self.assertEqual(process.wait(20), 1)
        self.assertTrue((self.root / 'removed').exists())

    def test_container_that_cannot_be_removed_is_named(self):
        result = self.run_install(FAIL_STATUS='1', FAIL_RM='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'请执行：docker rm -f {CID}', result.stderr)
        self.assertNotIn('docker rm', self.run_install(FAIL_STATUS='1').stderr)

    def test_status_failure_removes_only_created_container(self):
        self.assertNotEqual(self.run_install(FAIL_STATUS='1', FAIL_LOGS='1').returncode, 0)
        docker = self.calls('docker')
        self.assertEqual([cmd for cmd in docker if cmd[0] == 'rm'], [['rm', '-f', CID]])
        self.assertNotIn('update', [cmd[0] for cmd in docker])

    def test_signal_removes_the_created_container(self):
        # And so does one that comes when the script is already ending, before it has come to ignoring them or after.
        script = self.source / 'install.sh'
        start = 'cleanup() {\n'
        text = script.read_text()
        self.assertEqual(text.count(start), 1)
        for name, code in {'HUP': 129, 'INT': 130, 'QUIT': 131, 'PIPE': 141, 'TERM': 143}.items():
            late = f'    [[ -e $FAKE_STATE/{name} ]] || {{ : > "$FAKE_STATE/{name}"; kill -{name} $$; }}\n'
            for when, injected, ending, expected in (
                    ('before', '', {'SIGNAL_AT': f'start {name}'}, code),
                    ('at its beginning', late, {'FAIL_STATUS': '1'}, code),
                    ('during', '', {'FAIL_STATUS': '3', 'SIGNAL_AT': f'logs {name}'}, 3)):
                with self.subTest(signal=name, when=when):
                    (self.root / 'calls').unlink(missing_ok=True)
                    script.write_text(text.replace(start, start + injected))
                    result = self.run_install(**ending)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    docker = self.calls('docker')
                    self.assertEqual([cmd for cmd in docker if cmd[0] == 'rm'], [['rm', '-f', CID]])
                    self.assertNotIn('update', [cmd[0] for cmd in docker])

    def test_concurrent_name_conflict_never_removes_winner(self):
        self.assertNotEqual(self.run_install(LOSE_RACE='1').returncode, 0)
        self.assertNotIn('rm', [cmd[0] for cmd in self.calls('docker')])


if __name__ == '__main__':
    unittest.main()
