"""Rehearse upgrade.sh without a Docker daemon. The container is a directory."""

import ast
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import os
from pathlib import Path
import pty
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import status


SOURCE = Path(__file__).resolve().parents[1]
TARGETS = {
    'entrypoint.sh': 'usr/local/sbin/docker-tun-entrypoint',
    'status.py': 'usr/local/bin/docker-tun-status',
    'config.py': 'usr/local/lib/docker-tun/config.py',
    'policy.py': 'usr/local/lib/docker-tun/policy.py',
}
OLD = {name: 'old ' + name + '\n' for name in TARGETS}
# Where the revision of 2026-11-29 had its direct ranges.
OLD['entrypoint.sh'] += '''direct_cidrs=(
    10.0.0.0/8
    172.16.0.0/12
    192.168.0.0/16  # LAN
    169.254.0.0/16
    224.0.0.0/24
)
'''
FAKE_DOCKER = r'''#!INTERPRETER
import atexit, io, json, os, shutil, signal, sys, tarfile, time
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ['FAKE_STATE'])
box = root / 'container'
with (root / 'calls').open('a') as log:
    print(json.dumps(args), file=log)

def interrupt():
    deadline = time.monotonic() + 90
    while box.exists() and not (root / 'pid').exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if (root / 'pid').exists():
        os.kill(int((root / 'pid').read_text()), signal.SIGTERM)

# One call, counted from 0, that fails (a copy half-way), or whose end is also the end of the script's patience.
fault = os.environ.get('FAULT', ' ').split(' ')
hit = fault[1] if fault[0] == str(len((root / 'calls').read_text().splitlines()) - 1) else None
if hit == 'signal':
    atexit.register(interrupt)
elif hit == 'fail' and args[:2] != ['cp', '-']:
    sys.exit('planned failure of ' + args[0])

def inside(path):
    return box / path.split(':', 1)[1].lstrip('/')

def planned(kind):
    # Whether this call, counted from 0 among those of its kind, is one that the test has fail.
    count = root / (kind + '-count')
    number = int(count.read_text()) if count.exists() else 0
    count.write_text(str(number + 1))
    plan = root / (kind + '-fail')
    return plan.exists() and str(number) in plan.read_text().split()

def running():
    state = root / 'running'
    return not state.exists() or state.read_text() == 'true'

if 'HANDLES_SIGNALS' in os.environ:             # as a client does that cancels what it is doing
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: sys.exit('interrupted'))
verb, _, number = os.environ.get('PAUSE_AT', '').partition(' ')
calls = [json.loads(line)[0] for line in (root / 'calls').read_text().splitlines()]
if args[0] == verb and calls.count(verb) == int(number or 1):
    (root / 'paused').touch()
    deadline = time.monotonic() + 90
    while box.exists() and not (root / 'go-on').exists() and time.monotonic() < deadline:       # not beyond the end of a failed test
        time.sleep(0.01)
if args[0] == 'inspect':
    if args[-1] != 'dev':
        sys.exit('No such object')
    restart = (root / 'restart').read_text() if (root / 'restart').exists() else 'always'
    if 'Running' in args[2]:
        print(str(running()).lower() + (' ' + restart if 'RestartPolicy' in args[2] else ''))
    else:
        print('sha256:image')
elif args[0] == 'cp' and args[1] == '-':
    assert args[2] == 'dev:/', args
    archive = tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()))
    stop_at = int((root / 'cp-fail-at').read_text()) if planned('cp') else 2 if hit == 'fail' else None
    for done, member in enumerate(archive):
        if done == stop_at:
            sys.exit('planned copy failure')
        with (root / 'owners').open('a') as log:
            print(member.uid, member.gid, member.isreg(), file=log)
        (box / member.name).write_bytes(archive.extractfile(member).read())
        (box / member.name).chmod(member.mode)
elif args[0] == 'cp':
    source, dest = args[1:]
    assert source.startswith('dev:'), args
    shutil.copy2(inside(source), dest)
elif args[0] == 'exec':
    entry = box / 'usr/local/sbin/docker-tun-entrypoint'
    if not running() or not entry.exists() or planned('exec'):
        sys.exit(1)
    sys.exit(int(os.environ.get('OLD_STATUS' if entry.read_text().startswith('old ') else 'NEW_STATUS', '0')))
elif args[0] == 'stop':
    if planned('stop'):
        sys.exit('planned stop failure')
    (root / 'running').write_text('false')
elif args[0] in ('start', 'restart'):
    if planned('start'):
        sys.exit('planned start failure')
    if args[0] == 'restart' or not running():           # starting one that runs does nothing
        shutil.copyfile(box / 'usr/local/sbin/docker-tun-entrypoint', root / 'program')
    (root / 'running').write_text('true')
    if os.environ.get('SIGNAL_ON_START') and not (root / 'signalled').exists():
        (root / 'signalled').touch()
        os.kill(os.getppid(), getattr(signal, 'SIG' + os.environ['SIGNAL_ON_START']))
elif args[0] not in ('info', 'logs'):
    sys.exit('unexpected docker command: ' + repr(args))
'''
CYCLE = '''#!/bin/bash
[[ ! -e /dev/fd/9 ]] || exit 1          # the lock would last as long as what this leaves running
printf '%s\\n' "$1" "$(ls "$2" | tr '\\n' ' ')" > "$FAKE_STATE/cycle"
exit "${CYCLE_STATUS:-0}"
'''


def setUpModule():
    """A shell cannot trap what it was started with ignored, as under nohup or in the background of a script."""
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        if signal.getsignal(number) == signal.SIG_IGN:
            signal.signal(number, signal.SIG_DFL)


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'source with spaces'
        (self.source / 'tests').mkdir(parents=True)
        for name in (*TARGETS, 'upgrade.sh'):
            shutil.copy2(SOURCE / name, self.source)
        (self.source / 'tests/docker-cycle.sh').write_text(CYCLE)
        self.box = self.root / 'container'
        for name, target in TARGETS.items():
            (self.box / target).parent.mkdir(parents=True, exist_ok=True)
            (self.box / target).write_text(OLD[name])
            (self.box / target).chmod(0o600)
        (self.box / 'etc/sing-box').mkdir(parents=True)
        shutil.copy2(SOURCE / 'sing-box.json', self.box / 'etc/sing-box/docker-tun.json')
        tools = self.root / 'tools'
        tools.mkdir()
        (tools / 'docker').write_text(FAKE_DOCKER.replace('INTERPRETER', sys.executable, 1))
        (tools / 'docker').chmod(0o755)
        (tools / 'sleep').symlink_to('/bin/true')
        self.temp = self.root / 'temp'
        self.temp.mkdir()
        self.env = dict(os.environ, PATH=f'{tools}{os.pathsep}{os.defpath}', HOME=str(self.root / 'home'),
                        TMPDIR=str(self.temp), FAKE_STATE=str(self.root))

    def command(self, *args):
        return ['bash', str(self.source / 'upgrade.sh'), '--name', 'dev', *args]

    def run_upgrade(self, *args, **env):
        before = set(self.temp.iterdir())
        result = subprocess.run(self.command(*args), text=True, capture_output=True, timeout=30,
                                env={**self.env, **env})
        self.assertEqual(set(self.temp.iterdir()) - before, set(), 'left behind')
        return result

    def again(self):
        """Start from scratch, for another case in the same test."""
        self.doCleanups()
        self.setUp()

    def until(self, condition, what):
        deadline = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), deadline, f'timed out waiting for {what}: {self.verbs()}')
            time.sleep(0.02)

    def verbs(self):
        path = self.root / 'calls'
        return [json.loads(line)[0] for line in path.read_text().splitlines()] if path.exists() else []

    def installed(self):
        return {name: (self.box / target).read_text() for name, target in TARGETS.items()}

    def new(self):
        return {name: (SOURCE / name).read_text() for name in TARGETS}

    def backups(self):
        return sorted((self.root / 'home/docker-tun-backup').glob('dev-*'))

    def files(self, directory):
        return {path.name: path.read_text() for path in directory.iterdir()}

    def install(self, files):
        """Put these into the container; None takes a file away."""
        for name, text in files.items():
            (self.box / TARGETS[name]).write_text(text) if text is not None else (self.box / TARGETS[name]).unlink()

    def plan(self, **failures):
        for kind, numbers in failures.items():
            (self.root / kind.replace('_', '-')).write_text(numbers)

    def stopped(self):
        (self.root / 'running').write_text('false')

    def is_running(self):
        return (self.root / 'running').read_text() == 'true'

    def program(self):
        """The entrypoint that the container was last started with."""
        return (self.root / 'program').read_text()

    def upgraded(self):
        """A container after an upgrade, and the directory with the files from before it."""
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        first, = self.backups()
        kept = first.with_name('kept')
        first.rename(kept)
        (self.root / 'cycle').unlink()
        (self.root / 'calls').unlink()
        return kept

    def assert_rollback_command(self, text, directory):
        """The last thing said is a command for a shell that puts the files of this directory back."""
        command = re.split('[：:]', text.strip())[-1]
        self.assertEqual(shlex.split(command), ['bash', str(self.source / 'upgrade.sh'), '--name', 'dev',
                                                '--rollback', str(directory)], text)
        return command

    def assert_start_command(self, text):
        command = re.split('[：:]', text.strip())[-1]
        self.assertEqual(command, 'docker restart dev')
        return command

    def assert_untouched(self):
        self.assertEqual(self.installed(), OLD)
        self.assertFalse({'stop', 'start'} & set(self.verbs()))
        self.assertEqual(self.backups(), [])

    def test_replaces_after_the_isolated_test_and_keeps_a_backup(self):
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), self.new())
        for name, target in TARGETS.items():
            self.assertEqual((self.box / target).stat().st_mode & 0o777,
                             0o755 if name in ('entrypoint.sh', 'status.py') else 0o644)
        backup, = self.backups()
        self.assertRegex(backup.name, r'^dev-\d{8}T\d{6}Z$')
        self.assertEqual(self.files(backup), OLD)
        self.assertIn('放回命令', result.stdout)
        self.assert_rollback_command(result.stdout, backup)
        self.assertEqual((self.root / 'cycle').read_text().splitlines(),
                         ['sha256:image', 'config.py docker-tun.json entrypoint.sh policy.py status.py '])
        verbs = self.verbs()
        self.assertLess(verbs.index('exec'), verbs.index('stop'))
        self.assertEqual(verbs[verbs.index('stop'):], ['stop', 'cp', 'start', 'exec'])
        self.assertEqual((self.root / 'owners').read_text().splitlines(), ['0 0 True'] * len(TARGETS))

    def test_restart_policy_that_is_not_always_is_named_and_does_not_stop_the_upgrade(self):
        for policy in ('no', 'unless-stopped', 'on-failure'):
            with self.subTest(policy=policy):
                self.again()
                (self.root / 'restart').write_text(policy)
                result = self.run_upgrade()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'重启策略是 {policy}', result.stderr)
                self.assertIn('docker update --restart=always dev', result.stderr)
                # Only "no" is sure to stay down; unless-stopped comes back unless stopped by hand before.
                self.assertEqual('不一定会自己启动' in result.stderr, policy != 'no', result.stderr)
                self.assertEqual(self.installed(), self.new())
        self.again()
        self.assertNotIn('重启策略', self.run_upgrade('--check').stderr)

    def test_nothing_to_do(self):
        for name, target in TARGETS.items():
            shutil.copy(SOURCE / name, self.box / target)
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('stop', self.verbs())
        self.assertFalse((self.root / 'cycle').exists())

    def test_the_same_files_that_do_not_pass_are_not_a_success(self):
        self.install(self.new())
        for arguments in ((), ('--check',)):
            with self.subTest(arguments=arguments):
                result = self.run_upgrade(*arguments, NEW_STATUS='1')
                self.assertEqual(result.returncode, 1)
                self.assertIn('docker-tun-status 没有通过', result.stderr)
                self.assertFalse({'stop', 'start'} & set(self.verbs()))

    def test_check_tests_and_changes_nothing(self):
        result = self.run_upgrade('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'cycle').exists())
        self.assert_untouched()

    def test_check_runs_isolated_test_even_when_files_already_match(self):
        self.install(self.new())
        result = self.run_upgrade('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'cycle').exists())
        self.assertFalse({'stop', 'start'} & set(self.verbs()))
        (self.root / 'cycle').unlink()
        self.assertEqual(self.run_upgrade('--check', CYCLE_STATUS='1').returncode, 1)
        self.assertTrue((self.root / 'cycle').exists())

    def test_refusals_leave_the_container_alone(self):
        for name, change in {
                'unhealthy now': lambda: self.run_upgrade(OLD_STATUS='1'),
                'isolated test': lambda: self.run_upgrade(CYCLE_STATUS='1'),
                'no such container': lambda: self.run_upgrade('--name', 'other'),
                'conflicting options': lambda: self.run_upgrade('--check', '--rollback', 'x'),
                'missing backup': lambda: self.run_upgrade('--rollback', str(self.root / 'none')),
        }.items():
            with self.subTest(case=name):
                self.assertNotEqual(change().returncode, 0)
                self.assert_untouched()

    def test_configuration_the_new_version_rejects(self):
        config = self.box / 'etc/sing-box/docker-tun.json'
        settings = json.loads(config.read_text())
        settings['inbounds'][0]['auto_route'] = True
        config.write_text(json.dumps(settings))
        self.assertNotEqual(self.run_upgrade().returncode, 0)
        self.assert_untouched()

    def test_unknown_layout(self):
        for name in TARGETS:
            with self.subTest(missing=name):
                self.again()
                self.install({name: None})
                result = self.run_upgrade()
                self.assertEqual(result.returncode, 1)
                self.assertIn('不能原地升级', result.stderr)
                self.assertFalse({'stop', 'start'} & set(self.verbs()))
                self.assertEqual(self.backups(), [])

    def test_what_the_host_lacks_is_found_before_the_container_is_stopped(self):
        # Of both sets of files: the one to install, and the one to go back to.
        real = shutil.which('tar')
        for name, program, text in (
                ('no setsid', 'setsid', 'exit 127'), ('no tar', 'tar', 'exit 127'),
                ('a new file that cannot be packed', 'tar', f'[[ $* == */old* ]] || exit 2; exec {real} "$@"'),
                ('an old file that cannot be packed', 'tar', f'[[ $* == */new* ]] || exit 2; exec {real} "$@"')):
            with self.subTest(case=name):
                self.again()
                tool = self.root / 'tools' / program
                tool.write_text(f'#!/bin/bash\n{text}\n')
                tool.chmod(0o755)
                self.assertNotEqual(self.run_upgrade().returncode, 0)
                self.assert_untouched()

    def test_failed_acceptance_puts_the_old_files_back(self):
        result = self.run_upgrade(NEW_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('容器里现在是替换之前的文件，docker-tun-status 通过', result.stderr)
        self.assertNotIn('再试一次', result.stderr)
        self.assertEqual(self.installed(), OLD)
        self.assertTrue(self.is_running())
        # What the new revision has to say is asked for while it is still there.
        verbs = self.verbs()
        self.assertEqual(verbs[verbs.index('logs') - 1:], ['exec', 'logs', 'stop', 'cp', 'start', 'exec'])

    def test_failed_copy_puts_the_old_files_back(self):
        for done in range(4):
            with self.subTest(done=done):
                self.again()
                self.plan(cp_fail='0', cp_fail_at=str(done))
                result = self.run_upgrade()
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.installed(), OLD)
                self.assertTrue(self.is_running())
                self.assertEqual(self.verbs()[-7:], ['stop', 'cp', 'exec', 'logs', 'stop', 'cp', 'start', 'exec'][-7:])

    SIGNALS = {'HUP': 129, 'INT': 130, 'QUIT': 131, 'PIPE': 141, 'TERM': 143}

    def test_signal_puts_the_old_files_back(self):
        for name, code in self.SIGNALS.items():
            with self.subTest(signal=name):
                self.again()
                result = self.run_upgrade(SIGNAL_ON_START=name)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(self.installed(), OLD)
                self.assertIn('容器里现在是替换之前的文件，docker-tun-status 通过', result.stderr)
                self.assertNotIn('诊断', result.stderr)

    def test_signal_that_comes_when_the_script_is_already_ending(self):
        # Before it has come to ignoring them. A terminal that goes away sends more than one.
        start = 'finish() {\n'
        for name, code in self.SIGNALS.items():
            for ending in ({'SIGNAL_ON_START': 'TERM'}, {'NEW_STATUS': '1'}):
                with self.subTest(signal=name, ending=ending):
                    self.again()
                    script = self.source / 'upgrade.sh'
                    self.assertEqual(script.read_text().count(start), 1)
                    script.write_text(script.read_text().replace(start, start + (
                        f'    [[ -e $FAKE_STATE/sent ]] || {{ : > "$FAKE_STATE/sent"; kill -{name} $$; }}\n')))
                    result = self.run_upgrade(**ending)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertEqual(self.installed(), OLD)
                    self.assertTrue(self.is_running())
                    self.assertIn('容器里现在是替换之前的文件，docker-tun-status 通过', result.stderr)
                    self.assertEqual(result.stderr.count('正在装回'), 1)

    def assert_put_back_after(self, verb):
        self.until(lambda: self.verbs()[-1] == 'exec', 'the old files to be accepted')
        verbs = self.verbs()
        start = verbs.index('stop')
        self.assertEqual(verbs[start:], ['stop', *(['cp', 'start'] if verb == 'start' else []),
                                         'stop', 'cp', 'start', 'exec'])
        self.assertEqual(self.installed(), OLD)

    def test_terminal_that_goes_away(self):
        for verb, shell in itertools.product(('stop', 'start'), (True, False)):
            with self.subTest(during=verb, shell=shell):
                self.again()
                pid, terminal = pty.fork()
                if pid == 0:
                    command = ['bash', '--norc', '--noprofile', '-i'] if shell else self.command()
                    os.execvpe('bash', command, {**self.env, 'PAUSE_AT': verb})
                if shell:
                    os.write(terminal, (shlex.join(self.command()) + '\n').encode())
                self.until((self.root / 'paused').exists, verb)
                os.close(terminal)
                if not shell:
                    os.killpg(pid, signal.SIGHUP)       # as a login shell does with its jobs
                self.assert_put_back_after(verb)
                code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
                if not shell:
                    self.assertEqual(code, 129)

    def test_interrupt_that_takes_the_reader_of_the_output_as_well(self):
        for verb in ('stop', 'start'):
            with self.subTest(during=verb):
                self.again()
                pipeline = subprocess.Popen(f'{shlex.join(self.command())} 2>&1 | tee', shell=True,
                                            executable='/bin/bash', start_new_session=True,
                                            stdout=subprocess.DEVNULL, env={**self.env, 'PAUSE_AT': verb})
                self.until((self.root / 'paused').exists, verb)
                os.killpg(pipeline.pid, signal.SIGINT)
                self.assert_put_back_after(verb)
                pipeline.wait(20)

    def test_interrupt_reaches_a_client_that_hangs_before_anything_was_changed(self):
        for call in ('info', 'inspect', 'cp', 'exec'):
            with self.subTest(during=call):
                self.again()
                process = subprocess.Popen(self.command(), start_new_session=True, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, env={**self.env, 'PAUSE_AT': call})
                self.until((self.root / 'paused').exists, call)
                os.killpg(process.pid, signal.SIGINT)
                try:
                    self.assertEqual(process.wait(10), 130)
                finally:
                    (self.root / 'go-on').touch()
                self.assert_untouched()
                self.assertEqual(list(self.temp.iterdir()), [], 'left behind')

    def test_interrupt_does_not_reach_the_clients_that_put_the_files_back(self):
        for call in ('stop 2', 'cp 7', 'start 2', 'exec 18'):     # the last: 1 before, 15 and the diagnosis after
            with self.subTest(during=call):
                self.again()
                process = subprocess.Popen(self.command(), start_new_session=True, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL,
                                           env={**self.env, 'NEW_STATUS': '1', 'PAUSE_AT': call,
                                                'HANDLES_SIGNALS': '1'})
                self.until((self.root / 'paused').exists, call)
                for name in self.SIGNALS:
                    os.killpg(process.pid, getattr(signal, 'SIG' + name))
                time.sleep(0.2)
                (self.root / 'go-on').touch()
                self.assertEqual(process.wait(20), 1)
                self.assertEqual(self.installed(), OLD)
                self.assertTrue(self.is_running())
                verbs = self.verbs()
                self.assertEqual(verbs[verbs.index('logs'):], ['logs', 'stop', 'cp', 'start', 'exec'])

    def test_put_back_does_not_need_the_output(self):
        for errors in ('2>&-', '2>/dev/full'):
            with self.subTest(errors=errors):
                self.again()
                result = subprocess.run(f'exec {shlex.join(self.command())} {errors}', shell=True, timeout=30,
                                        executable='/bin/bash', stdout=subprocess.DEVNULL,
                                        env={**self.env, 'SIGNAL_ON_START': 'TERM'})
                self.assertEqual(result.returncode, 143)
                verbs = self.verbs()
                self.assertEqual(verbs[verbs.index('stop'):], ['stop', 'cp', 'start', 'stop', 'cp', 'start', 'exec'])
                self.assertEqual(self.installed(), OLD)

    def test_reader_of_the_output_that_goes_away(self):
        # What is said before the swap ends the run; nothing has been changed by then.
        pipeline = subprocess.Popen(f'{shlex.join(self.command())} 2>&1 | true', shell=True,
                                    executable='/bin/bash', env={**self.env, 'PAUSE_AT': 'info'})
        self.until((self.root / 'paused').exists, 'info')
        time.sleep(0.2)
        (self.root / 'go-on').touch()
        pipeline.wait(20)
        self.assert_untouched()

    def test_direct_ranges_of_the_container_must_be_those_of_the_new_files(self):
        shell, python = OLD['entrypoint.sh'], (SOURCE / 'policy.py').read_text()
        for name, file, text, accepted in (
                ('other order', 'entrypoint.sh', shell.replace('    10.0.0.0/8\n', '').replace(
                    '224.0.0.0/24', '224.0.0.0/24 10.0.0.0/8'), True),
                ('added', 'entrypoint.sh', shell.replace('    10.0.0.0/8', '    10.0.0.0/8 100.64.0.0/10'), False),
                ('removed', 'entrypoint.sh', shell.replace('    10.0.0.0/8\n', ''), False),
                ('commented out', 'entrypoint.sh', shell.replace('    10.0.0.0/8', '    # 10.0.0.0/8'), False),
                ('nowhere', 'entrypoint.sh', 'old entrypoint.sh\n', False),
                ('same in the policy', 'policy.py', python + '# changed\n', True),
                ('added in the policy', 'policy.py', python.replace('"10.0.0.0/8"', '"10.0.0.0/8", "100.64.0.0/10"'),
                 False)):
            with self.subTest(case=name):
                self.again()
                (self.box / TARGETS[file]).write_text(text)
                result = self.run_upgrade()
                self.assertEqual(result.returncode == 0, accepted, result.stderr)
                self.assertEqual((self.box / TARGETS[file]).read_text() == text, not accepted)
                if not accepted:
                    self.assertIn('直连段', result.stderr)
                    self.assertFalse({'stop', 'start'} & set(self.verbs()) or (self.root / 'cycle').exists())

    # Putting back what passed before. Each outcome is told apart, and a command is only named where it does something.

    def test_restore_that_does_not_pass_says_so(self):
        # As when the upstream goes away meanwhile: neither revision passes any more.
        self.plan(exec_fail=' '.join(map(str, range(1, 99))))
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.installed(), OLD)
        self.assertTrue(self.is_running())
        self.assertIn('容器里现在是替换之前的文件，已经启动，但 docker-tun-status 没有通过', result.stderr)
        self.assertNotIn('再试一次', result.stderr)
        backup, = self.backups()
        self.assertEqual(self.files(backup), OLD)

    def test_restore_that_cannot_be_completed_names_a_command_that_completes_it(self):
        for name, failures in (('copy', dict(cp_fail='1', cp_fail_at='2')), ('start', dict(start_fail='1')),
                               ('stop and restart', dict(stop_fail='1', start_fail='1'))):
            with self.subTest(failing=name):
                self.again()
                self.plan(**failures)
                result = self.run_upgrade(NEW_STATUS='1')
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.is_running(), name == 'stop and restart')
                self.assertEqual(self.program(), self.new()['entrypoint.sh'])
                backup, = self.backups()
                if name == 'copy':
                    self.assertNotEqual(self.installed(), OLD)
                    self.assertIn('替换之前的文件没有装回去', result.stderr)
                    command = self.assert_rollback_command(result.stderr, backup)
                else:
                    self.assertEqual(self.installed(), OLD)
                    self.assertIn('替换之前的文件已经装回去，但容器没有重新启动', result.stderr)
                    command = self.assert_start_command(result.stderr)
                time.sleep(1.1)         # a backup is named after the second it was made in
                result = subprocess.run(command, shell=True, cwd='/', text=True, capture_output=True, timeout=30,
                                        env=self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.installed(), OLD)
                self.assertEqual(self.program(), OLD['entrypoint.sh'])
                self.assertTrue(self.is_running())

    # Rollback. It ends with the files that were asked for, unless those that it replaced had passed.

    def test_rollback(self):
        kept = self.upgraded()
        result = self.run_upgrade('--rollback', str(kept))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), OLD)
        self.assertFalse((self.root / 'cycle').exists())
        second, = self.backups()
        self.assertRegex(second.name, r'Z$')
        self.assertEqual(self.files(second), self.new())
        self.assert_rollback_command(result.stdout, second)

    def test_printed_rollback_works_from_anywhere(self):
        result = subprocess.run(['bash', 'upgrade.sh', '--name', 'dev'], cwd=self.source, text=True,
                                capture_output=True, timeout=30, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        command = result.stdout.rpartition('放回命令：')[2]
        time.sleep(1.1)
        result = subprocess.run(command, shell=True, cwd='/', text=True, capture_output=True, timeout=30, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), OLD)

    def test_rollback_that_does_not_pass_goes_back_to_files_that_did(self):
        kept = self.upgraded()
        result = self.run_upgrade('--rollback', str(kept), OLD_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.installed(), self.new())
        self.assertTrue(self.is_running())
        self.assertIn('容器里现在是替换之前的文件，docker-tun-status 通过', result.stderr)
        self.assertNotIn('再试一次', result.stderr)

    def test_rollback_from_files_that_do_not_pass_keeps_what_was_asked_for(self):
        # Nothing passes, as when the upstream is away: there is no state to go back to.
        kept = self.upgraded()
        result = self.run_upgrade('--rollback', str(kept), OLD_STATUS='1', NEW_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.installed(), OLD)
        self.assertTrue(self.is_running())
        self.assertIn(f'容器里现在是{kept} 里的文件，已经启动，但 docker-tun-status 没有通过', result.stderr)
        self.assertNotIn('再试一次', result.stderr)
        self.assertNotIn('放回命令', result.stdout)
        verbs = self.verbs()
        self.assertEqual((verbs.count('stop'), verbs.count('start'), verbs[-1]), (1, 1, 'logs'))
        # What it replaced is kept, but under a name that nothing offers as a way back.
        replaced, = self.backups()
        self.assertRegex(replaced.name, r'^dev-\d{8}T\d{6}Z-unverified$')
        self.assertEqual(self.files(replaced), self.new())
        # The same command again is no success either while the check fails, and one once it passes.
        (self.root / 'calls').unlink()
        result = self.run_upgrade('--rollback', str(kept), OLD_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('stop', self.verbs())
        result = self.run_upgrade('--rollback', str(kept))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), OLD)

    def backup_of_the_old_files(self):
        backup = self.root / 'backup'
        backup.mkdir()
        for name, text in OLD.items():
            (backup / name).write_text(text)
        return backup

    # What an upgrade leaves that was cut off where it could not clean up (SIGKILL, power): a stopped container.
    LEFT = {'not begun': OLD, 'half done': {**OLD, 'entrypoint.sh': 'new', 'status.py': 'new'},
            'a file is missing': {**OLD, 'config.py': None}, 'a file is empty': {**OLD, 'entrypoint.sh': ''},
            'everything is missing': dict.fromkeys(OLD)}

    def test_stopped_container_is_not_upgraded(self):
        self.stopped()
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 1)
        self.assertIn('docker start dev', result.stderr)
        self.assertNotIn('--rollback', result.stderr)
        self.assert_untouched()
        self.assertFalse(self.is_running())

    def test_container_that_an_upgrade_may_have_been_cut_off_in_is_told_which_backup_to_put_back(self):
        # It is stopped, or a daemon that came back has started it with what there is (--restart always).
        new = {name: (SOURCE / name).read_text() for name in TARGETS}
        for name, files, state in (('stopped', OLD, 'false'), ('half done and running', self.LEFT['half done'], 'true'),
                                   ('all new and running', new, 'true')):
            with self.subTest(case=name):
                self.again()
                self.install(files)
                (self.root / 'running').write_text(state)
                backups = self.root / 'home/docker-tun-backup'
                result = self.run_upgrade(OLD_STATUS='1', NEW_STATUS='1')
                self.assertEqual(result.returncode, 1)
                self.assertNotIn('--rollback', result.stderr)           # there is none
                for directory in ('dev-20260101T000000Z', 'dev-20260102T000000Z', 'dev-20260103T000000Z-unverified',
                                  'dev-20260103T000000Z.partial', 'dev-old-20260104T000000Z', 'devel-20260105T000000Z',
                                  'dev-20260106'):
                    (backups / directory).mkdir(parents=True)
                (backups / 'dev-20260107T000000Z').touch()
                result = self.run_upgrade(OLD_STATUS='1', NEW_STATUS='1')
                self.assertEqual(result.returncode, 1)
                self.assert_rollback_command(result.stderr, backups / 'dev-20260102T000000Z')
                self.assertEqual(self.installed(), files)
                self.assertFalse({'stop', 'start'} & set(self.verbs()))

    def test_backup_that_cannot_be_completed_is_not_one(self):
        """A full disk. Nothing has been replaced by then, and the unfinished copy is not offered later."""
        real = shutil.which('cp')
        for program, text in (('cp', f'#!/bin/bash\n{real} "$@"\n: > "${{@: -1}}/config.py"\nexit 1\n'),
                              ('sync', '#!/bin/bash\nexit 1\n'), ('mv', '#!/bin/bash\nexit 1\n')):
            with self.subTest(failing=program):
                self.again()
                tool = self.root / 'tools' / program
                tool.write_text(text)
                tool.chmod(0o755)
                self.assertNotEqual(self.run_upgrade().returncode, 0)
                self.assertEqual(self.installed(), OLD)
                self.assertFalse({'stop', 'start'} & set(self.verbs()))
                self.assertRegex(self.backups()[0].name, r'\.partial$')
                self.stopped()
                self.assertNotIn('--rollback', self.run_upgrade().stderr)

    def test_unfinished_backup_is_never_put_back(self):
        partial = self.root / 'home/docker-tun-backup/dev-20260103T000000Z.partial'
        partial.mkdir(parents=True)
        for name in TARGETS:
            (partial / name).write_text('cut off\n')
        (self.root / 'link').symlink_to(partial)
        for path in (partial, self.root / 'link'):
            with self.subTest(path=path):
                result = self.run_upgrade('--rollback', str(path))
                self.assertEqual(result.returncode, 1)
                self.assertIn('没有复制完的备份', result.stderr)
                self.assertEqual(self.installed(), OLD)
                self.assertEqual(self.verbs(), [])

    def test_two_at_once(self):
        first = subprocess.Popen(self.command(), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env={**self.env, 'PAUSE_AT': 'stop'})
        self.until((self.root / 'paused').exists, 'the first to have got so far')
        calls = len(self.verbs())
        for arguments in ((), ('--check',), ('--rollback', str(self.source))):
            with self.subTest(arguments=arguments):
                result = self.run_upgrade(*arguments)
                self.assertEqual(result.returncode, 1)
                self.assertIn('还在进行', result.stderr)
        self.assertEqual(len(self.verbs()), calls)
        (self.root / 'go-on').touch()
        _, errors = first.communicate(timeout=30)
        self.assertEqual(first.returncode, 0, errors)
        self.assertEqual(self.installed(), self.new())

    def test_rollback_into_a_stopped_container(self):
        backup = self.backup_of_the_old_files()
        for name, left in self.LEFT.items():
            for status in ('0', '1'):
                with self.subTest(left=name, status=status):
                    self.again()
                    backup = self.backup_of_the_old_files()
                    self.install(left)
                    self.stopped()
                    result = self.run_upgrade('--rollback', str(backup), OLD_STATUS=status)
                    self.assertEqual(result.returncode, int(status), result.stderr)
                    self.assertEqual(self.installed(), OLD)
                    self.assertTrue(self.is_running())
                    self.assertEqual(self.verbs().count('start'), 1)
                    self.assertNotIn('放回命令', result.stdout)
                    self.assertNotIn('再试一次', result.stderr)
                    replaced, = self.backups()
                    self.assertRegex(replaced.name, r'Z-unverified$')
                    self.assertEqual(self.files(replaced), {name: text for name, text in left.items() if text is not None})

    def test_interrupted_rollback_into_a_stopped_container_is_completed(self):
        backup = self.backup_of_the_old_files()
        self.install(self.LEFT['half done'])
        self.stopped()
        result = self.run_upgrade('--rollback', str(backup), SIGNAL_ON_START='TERM')
        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertEqual(self.installed(), OLD)
        self.assertTrue(self.is_running())
        self.assertIn(f'容器里现在是{backup} 里的文件，docker-tun-status 通过', result.stderr)
        verbs = self.verbs()
        self.assertEqual(verbs[verbs.index('stop'):], ['stop', 'cp', 'start', 'stop', 'cp', 'start', 'exec'])

    def test_rollback_cut_off_in_its_acceptance_is_told_how_it_stands(self):
        backup = self.backup_of_the_old_files()
        self.install(self.LEFT['half done'])
        self.stopped()
        for status, said in (('0', 'docker-tun-status 通过'), ('1', '已经启动，但 docker-tun-status 没有通过')):
            with self.subTest(status=status):
                for name in ('paused', 'go-on', 'calls'):
                    (self.root / name).unlink(missing_ok=True)
                self.install(self.LEFT['half done'])
                self.stopped()
                shutil.rmtree(self.root / 'home', ignore_errors=True)
                process = subprocess.Popen(self.command('--rollback', str(backup)), text=True, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, env={**self.env, 'PAUSE_AT': 'exec',
                                                                        'OLD_STATUS': status})
                self.until((self.root / 'paused').exists, 'the acceptance')
                process.send_signal(signal.SIGTERM)
                time.sleep(0.2)
                (self.root / 'go-on').touch()
                _, errors = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 143, errors)
                self.assertIn(f'容器里现在是{backup} 里的文件，{said}', errors)
                self.assertEqual(self.installed(), OLD)
                self.assertEqual((self.verbs().count('stop'), self.verbs().count('start')), (1, 1))

    def test_rollback_that_cannot_be_completed_names_itself_as_the_command_to_repeat(self):
        for name, failures in (('copy', dict(cp_fail='0 1', cp_fail_at='1')), ('start', dict(start_fail='0 1'))):
            with self.subTest(failing=name):
                self.again()
                self.backup_of_the_old_files()
                self.install(self.LEFT['half done'])
                self.stopped()
                self.plan(**failures)
                result = subprocess.run(self.command('--rollback', 'backup'), cwd=self.root, text=True,
                                        capture_output=True, timeout=30, env=self.env)
                self.assertEqual(result.returncode, 1)
                self.assertFalse(self.is_running())
                if name == 'copy':
                    self.assertNotEqual(self.installed(), OLD)
                    self.assertIn('backup 里的文件没有装回去', result.stderr)
                    command = self.assert_rollback_command(result.stderr, self.root / 'backup')
                else:
                    self.assertEqual(self.installed(), OLD)
                    self.assertIn('backup 里的文件已经装回去，但容器没有重新启动', result.stderr)
                    command = self.assert_start_command(result.stderr)
                time.sleep(1.1)
                result = subprocess.run(command, shell=True, cwd='/', text=True, capture_output=True, timeout=30,
                                        env=self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.installed(), OLD)
                self.assertTrue(self.is_running())

    def test_rollback_of_a_running_container_that_lacks_a_file(self):
        # One that passes may only have been read badly: there is a state to go back to, and it is not given up.
        for status in ('0', '1'):
            with self.subTest(status=status):
                self.again()
                backup = self.backup_of_the_old_files()
                self.install({**self.new(), 'policy.py': None})
                (self.root / 'running').write_text('true')
                result = self.run_upgrade('--rollback', str(backup), NEW_STATUS=status)
                if status == '0':
                    self.assertEqual(result.returncode, 1)
                    self.assertIn('docker stop dev', result.stderr)
                    self.assertFalse({'stop', 'start'} & set(self.verbs()) or self.backups())
                    self.stopped()
                    result = self.run_upgrade('--rollback', str(backup), NEW_STATUS=status)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.installed(), OLD)
                replaced, = self.backups()
                self.assertRegex(replaced.name, r'-unverified$')

    def test_check_that_fails_once_does_not_give_up_what_passes(self):
        kept = self.upgraded()
        self.plan(exec_count='0', exec_fail='0')
        result = self.run_upgrade('--rollback', str(kept), OLD_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.installed(), self.new())
        self.assertIn('容器里现在是替换之前的文件，docker-tun-status 通过', result.stderr)

    def test_container_that_does_not_stop_does_not_keep_the_program_that_failed(self):
        self.plan(stop_fail='1')
        result = self.run_upgrade(NEW_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.installed(), OLD)
        self.assertEqual(self.program(), OLD['entrypoint.sh'])
        self.assertEqual(self.verbs()[-4:], ['stop', 'cp', 'restart', 'exec'])


class FaultTests(unittest.TestCase):
    """Every call of docker in turn fails, or ends with the script being told to end."""

    NEW = {name: (SOURCE / name).read_text() for name in TARGETS}
    MIXED = {**OLD, 'entrypoint.sh': NEW['entrypoint.sh'], 'status.py': ''}
    # What the container holds, whether it runs, what is asked for, and which set does not pass.
    SCENARIOS = {
        'upgrade': (OLD, 'true', NEW, {}),
        'upgrade that does not pass': (OLD, 'true', NEW, {'NEW_STATUS': '1'}),
        'rollback': (NEW, 'true', OLD, {}),
        'rollback that does not pass': (NEW, 'true', OLD, {'OLD_STATUS': '1'}),
        'rollback from files that do not pass': (NEW, 'true', OLD, {'NEW_STATUS': '1'}),
        'rollback of a cut-off upgrade': (MIXED, 'false', OLD, {}),
        'rollback of a cut-off upgrade that does not pass': (MIXED, 'false', OLD, {'OLD_STATUS': '1'}),
        'rollback of a stopped container': (OLD, 'false', OLD, {}),
    }

    def run_one(self, scenario, step, kind):
        before, running, asked, status = self.SCENARIOS[scenario]
        sandbox = UpgradeTests('run_upgrade')
        sandbox.setUp()
        try:
            script = sandbox.source / 'upgrade.sh'
            text = script.read_text()
            self.assertEqual(text.count('${1:-15}'), 1)
            script.write_text(text.replace('${1:-15}', '${1:-2}'))      # fewer attempts
            sandbox.install(before)
            (sandbox.root / 'running').write_text(running)
            backup = sandbox.backup_of_the_old_files()
            command = sandbox.command(*(['--rollback', str(backup)] if asked is OLD else []))
            process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       env={**sandbox.env, **status, 'FAULT': f'{step} {kind}'})
            (sandbox.root / 'pid').write_text(str(process.pid))
            _, errors = process.communicate(timeout=60)
            calls = sandbox.verbs()
            return len(calls), self.faults_of(sandbox, process.returncode, errors, calls, backup, scenario)
        finally:
            sandbox.doCleanups()

    def faults_of(self, sandbox, code, errors, calls, backup, scenario):
        before, running, asked, status = self.SCENARIOS[scenario]
        installed, runs = sandbox.installed(), sandbox.is_running()

        def passes(files):
            return (files == self.NEW and not status.get('NEW_STATUS')) or (files == OLD and not status.get('OLD_STATUS'))
        found = []
        for directory in sandbox.backups():
            kept = sandbox.files(directory)
            if directory.name.endswith('Z'):
                wrong = kept != before or not passes(kept) or running != 'true'
            else:
                wrong = not kept.items() <= before.items()      # what could be read of it
            if wrong:
                found.append(f'{directory.name} is not what its name says')
        if code == 0 and not (installed == asked and runs and passes(installed)):
            found.append('success without the files, the running container or the acceptance')
        if 'stop' in calls and '再试一次' not in errors and sandbox.program() != installed['entrypoint.sh']:
            found.append('the program that runs is not the one that is installed')
        if 'stop' not in calls:
            if (installed, str(runs).lower()) != (before, running) or sandbox.backups():
                found.append('changed although it did not begin')
        elif code:
            if '再试一次' in errors:
                command = re.split('[：:]', errors.strip())[-1]
                wanted = installed if '已经装回去' in errors else sandbox.files(Path(shlex.split(command)[-1]))
                time.sleep(1.1)
                again = subprocess.run(command, shell=True, cwd='/', text=True, capture_output=True, timeout=60,
                                       env=sandbox.env)
                if again.returncode or sandbox.installed() != wanted or not sandbox.is_running():
                    found.append(f'the command to repeat does not help: {again.stderr}')
                elif sandbox.program() != wanted['entrypoint.sh'] or wanted not in (OLD, self.NEW):
                    found.append('the command to repeat leaves something else')
            else:
                said = re.search('容器里现在是(.*?)，', errors)
                if not said or {'替换之前的文件': before, f'{backup} 里的文件': asked}.get(said[1]) != installed:
                    found.append('what it says is not what is installed')
                if installed not in (OLD, self.NEW) or not runs:
                    found.append('neither set is installed and running')
                if running == 'true' and passes(before) and installed != before:
                    found.append('what passed before was given up')
                if said and ('docker-tun-status 通过' in errors) != passes(installed) and 'exec' in calls[-2:]:
                    found.append('what it says of the acceptance is not so')
        return [f'{fault} (status {code}, calls {calls}): {errors}' for fault in found]

    def test_every_step(self):
        with ThreadPoolExecutor(os.cpu_count()) as pool:
            for scenario, kind in itertools.product(self.SCENARIOS, ('fail', 'signal')):
                with self.subTest(scenario=scenario, kind=kind):
                    steps, faults = self.run_one(scenario, None, kind)      # without any fault
                    self.assertEqual(faults, [])
                    for step, (_, faults) in enumerate(pool.map(lambda step: self.run_one(scenario, step, kind),
                                                                range(steps))):
                        self.assertEqual(faults, [], f'step {step}')


class FileListTests(unittest.TestCase):
    def test_every_list_of_the_deployed_files_says_the_same(self):
        upgrade = (SOURCE / 'upgrade.sh').read_text()
        installed = {name: '/' + target for name, target in TARGETS.items()}
        self.assertEqual(dict(re.findall(r'^    \[(\S+)\]=(/\S+)$', upgrade, re.M)), installed)
        modes = dict(re.findall(r'\[(\S+?)\]=(0[0-7]+)', upgrade))
        cycle = (SOURCE / 'tests/docker-cycle.sh').read_text()
        installed['docker-tun.json'] = '/etc/sing-box/docker-tun.json'
        listed = re.findall(r"\('(\S+)', (?:'(\S+)'|CONFIG), 0o([0-7]+)\)", cycle)
        self.assertEqual({name: target or installed['docker-tun.json'] for name, target, _ in listed}, installed)
        self.assertEqual({name: '0' + mode for name, _, mode in listed}, {**modes, 'docker-tun.json': '0644'})
        self.assertIn(f"CONFIG = Path('{installed['docker-tun.json']}')", cycle)
        self.assertEqual(re.search(r'for name in (.*); do', cycle)[1].split(), list(installed))
        copied = {}
        for *names, target in map(str.split, re.findall(r'^COPY (.*)$', (SOURCE / 'Dockerfile').read_text(), re.M)):
            copied.update((name, target + name if target.endswith('/') else target) for name in names)
        self.assertEqual(copied.pop('bin/sing-box'), '/usr/local/bin/sing-box')
        installed['sing-box.json'] = installed.pop('docker-tun.json')
        self.assertEqual(copied, installed)
        self.assertEqual({name: str(path) for name, path in status.INSTALLED.items()}, installed)

    def test_what_the_host_runs_keeps_to_the_syntax_of_python_3_6(self):
        # Ubuntu 18.04 is such a host. policy.py and the cycle test's program only run in the container.
        inline = re.search(r"<<'PY'\n(.*?)\nPY\n", (SOURCE / 'upgrade.sh').read_text(), re.S)[1]
        for name, text in (('upgrade.sh', inline), *((name, (SOURCE / name).read_text())
                                                     for name in ('config.py', 'status.py'))):
            with self.subTest(file=name):
                ast.parse(text, feature_version=(3, 6))

    def test_the_program_in_the_cycle_test_compiles(self):
        program = re.search(r"<<'PY'\n(.*)\nPY$", (SOURCE / 'tests/docker-cycle.sh').read_text().rstrip(), re.S)[1]
        compile(program, 'docker-cycle.sh', 'exec')


if __name__ == '__main__':
    unittest.main()
