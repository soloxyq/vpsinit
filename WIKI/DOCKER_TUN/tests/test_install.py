"""Exercise the interactive installer without a Docker daemon or network."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]
CID = 'a' * 64
IMAGE_ID = 'sha256:' + 'b' * 64
FAKE_TOOL = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ['FAKE_STATE'])
with (root / 'calls').open('a') as log:
    print(json.dumps([tool, *args]), file=log)
if tool == 'curl':
    sys.exit(int(os.environ.get('FAIL_PROXY', '0')))
if args[:2] == ['container', 'ls']:
    print(os.environ.get('EXISTING', ''))
elif args[0] == 'build' and '--iidfile' in args:
    Path(args[args.index('--iidfile') + 1]).write_text('sha256:' + 'b' * 64)
    (root / 'built.json').write_bytes((Path(args[-1]) / 'sing-box.json').read_bytes())
elif args[0] == 'create':
    if os.environ.get('LOSE_RACE'):
        sys.exit(1)
    print('a' * 64)
elif args[0] == 'inspect':
    print('true')
elif args[0] == 'exec' and 'docker-tun-status' in args:
    sys.exit(int(os.environ.get('FAIL_STATUS', '0')))
elif args[0] == 'exec' and '-i' in args:
    (root / 'key.stdin').write_bytes(sys.stdin.buffer.read())
elif args[0] not in ('info', 'build', 'start', 'exec', 'image', 'update', 'logs', 'rm'):
    sys.exit('unexpected docker command: ' + repr(args))
"""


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
        # Only the privileges and architecture preconditions are stubbed.
        bash_env = self.root / 'bash-env'
        bash_env.write_text(
            'test() { if [[ $# == 2 && $1 == -c && $2 == /dev/net/tun ]]; then '
            'return 0; fi; builtin test "$@"; }\n'
            'uname() { if [[ $* == -sm ]]; then echo "Linux x86_64"; else command uname "$@"; fi; }\n'
        )
        (self.source / 'prepare-core.sh').write_text(
            '#!/bin/bash\nprintf "%s" "${1:-download}" > "$FAKE_STATE/core-input"\n'
        )
        self.env = dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.defpath}',
                        FAKE_STATE=str(self.root), BASH_ENV=str(bash_env))

    def run_install(self, *args, answers='10.42.3.4\n9999\n', **env):
        result = subprocess.run(['bash', str(self.source / 'install.sh'), *args], cwd=self.root,
                                input=answers, text=True, capture_output=True, timeout=10,
                                env={**self.env, **env})
        self.assertEqual(self.template, (self.source / 'sing-box.json').read_bytes())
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
        self.assertIn(['exec', CID, 'docker-tun-status'], docker)
        self.assertIn(['update', '--restart=always', CID], docker)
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

    def test_status_failure_removes_only_created_container(self):
        self.assertNotEqual(self.run_install(FAIL_STATUS='1').returncode, 0)
        docker = self.calls('docker')
        self.assertEqual([cmd for cmd in docker if cmd[0] == 'rm'], [['rm', '-f', CID]])
        self.assertNotIn('update', [cmd[0] for cmd in docker])

    def test_concurrent_name_conflict_never_removes_winner(self):
        self.assertNotEqual(self.run_install(LOSE_RACE='1').returncode, 0)
        self.assertNotIn('rm', [cmd[0] for cmd in self.calls('docker')])


if __name__ == '__main__':
    unittest.main()
