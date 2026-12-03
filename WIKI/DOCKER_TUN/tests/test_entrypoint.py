"""Run the real entrypoint with stand-in programs. No root, network or Docker."""

import hashlib
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import tempfile
import time
import unittest


ENTRY = Path(__file__).resolve().parents[1] / 'entrypoint.sh'
PLAN = '''
import os, signal, sys, time
root = os.environ['ROOT']

def log(text):
    with open(os.environ['LOG'], 'a') as file:
        file.write(text + '\\n')

def told(name):
    """One planned event per line of the file: take the first."""
    path = os.path.join(root, name)
    if not os.path.exists(path):
        return False
    lines = open(path).read().splitlines()
    open(path, 'w').write('\\n'.join(lines[1:]))
    return bool(lines) and lines[0] == '1'
'''
CONFIG = PLAN + '''
log('config')
if told('fail-config'):
    sys.exit('docker-tun: planned config failure')
print('fake0 172.31.255.1/30 192.0.2.1 1080')
'''
POLICY = PLAN + '''
action = sys.argv[1]
base = action == 'prepare' and len(sys.argv) == 2
log('prepare base' if base else action)
if told('fail-' + action):
    sys.exit('docker-tun: planned ' + action + ' failure')
if action == 'prepare' and told('unusable'):
    sys.exit(3)
if action == 'prepare' and not base:
    print('eth-fake')
elif action == 'wait':
    os.kill(int(sys.argv[4]), 0)
elif action == 'attach' and told('kill-in-attach'):
    os.kill(int(open(os.path.join(root, 'core.pid')).read()), signal.SIGKILL)
    time.sleep(0.2)
'''
CORE = '''#!/bin/bash
echo "core $1" >> "$LOG"
if [[ $1 == check ]]; then [[ ! -e $ROOT/check-fails ]]; exit; fi
[[ ! -e $ROOT/core-fails ]] || exit 7
echo $$ > "$ROOT/core.pid.new" && mv "$ROOT/core.pid.new" "$ROOT/core.pid"
exec /bin/sleep 90
'''
SSHD = '''#!/bin/bash
echo "sshd $1" >> "$LOG"
if [[ $1 == -t ]]; then
    [[ ! -e $ROOT/sshd-bad ]] || { echo "line 1: Bad configuration option: $(<"$ROOT/sshd-bad")" >&2; exit 255; }
    exit 0
fi
[[ $1 == -D ]] || exit 0
[[ ! -e $ROOT/sshd-nobind ]] || { /bin/sleep 0.3; echo 'Cannot bind any address.' >&2; exit 255; }
trap 'exit 3' USR1
trap 'exit 0' TERM
echo $$ > "$ROOT/sshd.pid.new" && mv "$ROOT/sshd.pid.new" "$ROOT/sshd.pid"
exec {idle}<> <(:)
read -rt 90 -u "$idle" || true
'''
SLEEP = '''#!/bin/bash
echo "sleep $1" >> "$LOG"
[[ -n ${SLEEP_STATUS:-} ]] || exec /bin/sleep "${SLEEP_SECONDS:-0.02}"
/bin/sleep "${SLEEP_SECONDS:-0.02}"
exit "$SLEEP_STATUS"
'''
SETPRIV = '''#!/bin/bash
options=
while [[ $1 != -- ]]; do options+=" $1"; shift; done
shift
echo "setpriv$options" >> "$ROOT/confined"
exec "$@"
'''


def setUpModule():
    """A shell cannot trap what it was started with ignored, as under nohup or in the background of a script."""
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        if signal.getsignal(number) == signal.SIG_IGN:
            signal.signal(number, signal.SIG_DFL)


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / 'log'
        self.log.touch()
        (self.root / 'ipv6').write_text('1\n')
        (self.root / 'sing-box.json').write_text('{"a configuration": 1}\n')
        (self.root / 'config.py').write_text(CONFIG)
        (self.root / 'policy.py').write_text(POLICY)
        for name, text in (('sing-box', CORE), ('sshd', SSHD), ('sleep', SLEEP), ('setpriv', SETPRIV),
                           ('ssh-keygen', '#!/bin/bash\n')):
            (self.root / name).write_text(text)
            (self.root / name).chmod(0o755)
        self.process = None
        self.addCleanup(self.stop)

    def again(self):
        """Start from scratch, for another case in the same test."""
        self.doCleanups()
        self.setUp()

    def start(self, stable_after=60, also=(), **env):
        text = ENTRY.read_text()
        # Every real path and privilege of the script, each as often as it occurs.
        for pattern, value, count in (*also,
                (r'(?m)^export PATH=.*$', f'export PATH={self.root}:/usr/bin:/bin', 1),
                (r'(?m)^config=\S+', f'config={self.root}/sing-box.json', 1),
                (r'(?m)^loaded=\S+', f'loaded={self.root}/loaded', 1),
                (r'(?m)^libdir=\S+', f'libdir={self.root}', 1),
                (r'(?m)^core=\S+', f'core={self.root}/sing-box', 1),
                (r'(?m)^sshd=\S+', f'sshd={self.root}/sshd', 1),
                (r'(?m)^poll=1\b', 'poll=0.05', 1),
                (r'(?m)^stable_after=60\b', f'stable_after={stable_after}', 1),
                (r'(?m)^sshd_retry=10\b', 'sshd_retry=1', 1),
                (r'\$EUID == 0', '0 == 0', 1),
                (r'/dev/net/tun \]\]', '/dev/null ]]', 1),
                (r'/proc/sys/net/ipv6/conf/\$scope/disable_ipv6', f'{self.root}/ipv6', 1),
                (r'/run/sshd', f'{self.root}/run-sshd', 1)):
            text, found = re.subn(pattern, lambda _: value, text)
            self.assertEqual(found, count, pattern)
        self.assertNotRegex(text, r'/usr/(local|sbin)|/run/|/proc/|/etc/')
        script = self.root / 'entrypoint'
        script.write_text(text)
        self.process = subprocess.Popen(
            ['/bin/bash', str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
            env={'LOG': str(self.log), 'ROOT': str(self.root), **env})

    def stop(self):
        if self.process:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait()
            self.process.stderr.close()

    def until(self, condition, what):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, f'timed out waiting for {what}: {self.steps()[-20:]}')
            time.sleep(0.02)

    def steps(self):
        return self.log.read_text().splitlines()

    def pid(self, name):
        return int((self.root / f'{name}.pid').read_text())

    def ssh(self):
        pid = self.root / 'sshd.pid'
        self.until(lambda: pid.exists() and pid.read_text(), 'sshd')

    def ready(self, times=1):
        self.until(lambda: self.steps().count('attach') >= times, f'attach {times}')
        self.ssh()

    def finish(self):
        _, errors = self.process.communicate(timeout=10)
        return self.process.returncode, errors

    def assert_gone(self, *pids):
        for pid in pids:
            def gone():
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return True
                return False
            self.until(gone, f'process {pid} to exit')

    def test_guard_precedes_everything_and_sshd_comes_last(self):
        self.start()
        self.ready()
        self.until(lambda: 'sshd -D' in self.steps(), 'sshd')
        self.assertEqual(self.steps(), ['config', 'prepare', 'config', 'prepare', 'core check',
                                        'core run', 'wait', 'attach', 'sshd -t', 'sshd -D'])

    def cpu(self):
        fields = Path(f'/proc/{self.process.pid}/stat').read_text().rpartition(')')[2].split()
        return sum(map(int, fields[11:15])) / os.sysconf('SC_CLK_TCK')      # its own and its children's

    def test_polling_starts_no_process_and_waits(self):
        # A script that cannot fork ends, and with it the container. Root has no such limit.
        self.start()
        self.ready()
        self.until(lambda: 'sshd -D' in self.steps(), 'sshd')
        time.sleep(0.3)
        _, most = resource.prlimit(self.process.pid, resource.RLIMIT_NPROC)
        resource.prlimit(self.process.pid, resource.RLIMIT_NPROC, (1, most))
        before = self.cpu()
        time.sleep(1)
        self.assertIsNone(self.process.poll())
        self.assertLess(self.cpu() - before, 0.3)
        resource.prlimit(self.process.pid, resource.RLIMIT_NPROC, (most, most))
        os.kill(self.pid('core'), signal.SIGKILL)
        self.ready(times=2)

    def test_core_is_confined_and_its_configuration_recorded(self):
        self.start()
        self.ready()
        self.assertEqual((self.root / "confined").read_text().splitlines(), [
            'setpriv --inh-caps=-all --ambient-caps=-all --bounding-set=-all,+net_admin,+net_raw --no-new-privs'])
        self.assertEqual((self.root / 'loaded').read_text().split(),
                         [hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                          for name in ('sing-box.json', 'sing-box')])

    def test_killed_core_restarts_in_place_and_sessions_stay(self):
        self.start()
        self.ready()
        core, sshd = self.pid('core'), self.pid('sshd')
        before = len(self.steps())
        os.kill(core, signal.SIGKILL)
        self.ready(times=2)
        self.assertEqual(self.steps()[before:], ['sleep 2', 'config', 'prepare', 'core check',
                                                 'core run', 'wait', 'attach'])
        self.assertNotEqual(self.pid('core'), core)
        self.assertEqual(self.pid('sshd'), sshd)
        os.kill(sshd, 0)
        self.assertIsNone(self.process.poll())

    def test_core_killed_right_after_attach_is_noticed(self):
        # bash 5.1 loses this exit with "wait -n": the job is gone before the call.
        (self.root / 'kill-in-attach').write_text('1\n')
        self.start()
        self.ready(times=2)
        os.kill(self.pid('core'), 0)
        self.assertIsNone(self.process.poll())

    def test_core_that_exits_by_itself_restarts(self):
        self.start()
        self.ready()
        os.kill(self.pid('core'), signal.SIGTERM)
        self.ready(times=2)
        self.assertIsNone(self.process.poll())

    def test_core_that_cannot_start_leaves_ssh_for_repair(self):
        (self.root / 'core-fails').touch()
        (self.root / 'fail-wait').write_text('1\n' * 3)
        self.start()
        self.ssh()
        self.until(lambda: self.steps().count('core run') >= 3, 'retries')
        self.assertNotIn('attach', self.steps())
        self.assertLess(self.steps().index('prepare'), self.steps().index('sshd -D'))
        sshd = self.pid('sshd')
        (self.root / 'core-fails').unlink()
        self.ready()
        self.assertEqual(self.pid('sshd'), sshd)
        self.assertEqual(self.steps().count('sshd -D'), 1)

    def test_rejected_configuration_leaves_ssh_and_never_runs(self):
        (self.root / 'check-fails').touch()
        self.start()
        self.ssh()
        self.until(lambda: self.steps().count('core check') >= 2, 'retries')
        self.assertNotIn('core run', self.steps())
        (self.root / 'check-fails').unlink()
        self.ready()

    def test_delay_doubles_to_its_limit_and_starts_over(self):
        (self.root / 'core-fails').touch()
        (self.root / 'fail-wait').write_text('1\n' * 100)
        self.start()
        self.until(lambda: len([s for s in self.steps() if s.startswith('sleep')]) >= 7, 'delays')
        delays = [step for step in self.steps() if step.startswith('sleep')][:7]
        self.assertEqual(delays, [f'sleep {n}' for n in (2, 4, 8, 16, 30, 30, 30)])

    def test_uptime_resets_the_delay(self):
        self.start(stable_after=0)
        self.ready()
        for times in range(2, 6):
            os.kill(self.pid('core'), signal.SIGKILL)
            self.ready(times=times)
        self.assertEqual([step for step in self.steps() if step.startswith('sleep')], ['sleep 2'] * 4)

    def test_killed_sleep_does_not_end_the_container(self):
        self.start(SLEEP_STATUS='143')
        self.ready()
        os.kill(self.pid('core'), signal.SIGKILL)
        self.ready(times=2)
        time.sleep(0.3)
        self.assertIsNone(self.process.poll())

    def test_failed_attach_kills_that_core_and_retries(self):
        (self.root / 'fail-attach').write_text('0\n1\n0\n')
        self.start()
        self.ready()
        os.kill(self.pid('core'), signal.SIGKILL)
        self.until(lambda: self.steps().count('attach') >= 2, 'the failing attach')
        self.ready(times=3)
        self.until(lambda: self.steps().count('core run') == 3, 'third core')
        os.kill(self.pid('core'), 0)
        cores = subprocess.run(['pgrep', '-g', str(self.process.pid), '-fx', '/bin/sleep 90'],
                               capture_output=True, text=True).stdout.split()
        self.assertEqual(cores, [str(self.pid('core'))])

    # Reading the configuration or using it may fail at boot (first two runs) or before a restart.
    # What holds without a configuration is ensured either way, SSH is there, and repair is enough.

    def test_bad_configuration_at_boot_leaves_ssh_for_repair(self):
        for plan, attempt in (('fail-config', ['config', 'prepare base']), ('unusable', ['config', 'prepare'])):
            with self.subTest(plan=plan):
                self.again()
                (self.root / plan).write_text('1\n' * 1000)            # never repaired
                self.start()
                self.ssh()
                self.assertNotIn('core check', self.steps())
                self.again()
                (self.root / plan).write_text('1\n' * 4)
                self.start()
                self.ready()
                steps = self.steps()
                before = [*attempt, *attempt, 'sshd -t']
                self.assertEqual(steps[:len(before)], before)
                steps.remove('sshd -D')         # started next, and beside what follows
                self.assertEqual(steps[len(before):], [
                    'sleep 2', *attempt, 'sleep 4', *attempt, 'sleep 8',
                    'config', 'prepare', 'core check', 'core run', 'wait', 'attach'])
                self.assertIsNone(self.process.poll())

    def test_bad_configuration_on_restart_is_retried(self):
        for plan, attempt in (('fail-config', ['config', 'prepare base']), ('unusable', ['config', 'prepare'])):
            with self.subTest(plan=plan):
                self.again()
                (self.root / plan).write_text('0\n0\n1\n1\n0\n')
                self.start()
                self.ready()
                sshd, before = self.pid('sshd'), len(self.steps())
                os.kill(self.pid('core'), signal.SIGKILL)
                self.ready(times=2)
                self.assertEqual(self.steps()[before:], [
                    'sleep 2', *attempt, 'sleep 4', *attempt, 'sleep 8',
                    'config', 'prepare', 'core check', 'core run', 'wait', 'attach'])
                self.assertEqual(self.pid('sshd'), sshd)
                self.assertIsNone(self.process.poll())

    def test_policy_that_cannot_be_put_back_ends_the_container(self):
        for config in ('0\n0\n0\n', '0\n0\n1\n'):          # whether or not it can be read by then
            with self.subTest(config=config):
                self.again()
                (self.root / 'fail-config').write_text(config)
                (self.root / 'fail-prepare').write_text('0\n0\n1\n')
                self.start()
                self.ready()
                sshd = self.pid('sshd')
                os.kill(self.pid('core'), signal.SIGKILL)
                code, errors = self.finish()
                self.assertEqual(code, 1, errors)
                self.assertIn('could not be ensured', errors)
                self.assertEqual(self.steps().count('core run'), 1)
                self.assert_gone(sshd)

    def test_nothing_is_exposed_without_the_policy(self):
        for config, steps in (('0\n', ['config', 'prepare']), ('1\n', ['config', 'prepare base'])):
            with self.subTest(config=config):
                self.again()
                (self.root / 'fail-config').write_text(config)
                (self.root / 'fail-prepare').write_text('1\n')
                self.start()
                code, errors = self.finish()
                self.assertEqual(code, 1, errors)
                self.assertEqual(self.steps(), steps)

    def test_sshd_that_exits_starts_again_in_place(self):
        self.start()
        self.ready()
        core, sshd = self.pid('core'), self.pid('sshd')
        time.sleep(1.5)                                 # longer than sshd_retry: not "right after it started"
        os.kill(sshd, signal.SIGUSR1)
        self.until(lambda: self.pid('sshd') != sshd, 'a new sshd')
        self.assertEqual(self.steps().count('sshd -D'), 2)
        self.assertEqual(self.pid('core'), core)
        os.kill(core, 0)
        os.kill(self.process.pid, signal.SIGTERM)
        code, errors = self.finish()
        self.assertEqual(code, 143, errors)
        self.assertIn('sshd exited (status 3)', errors)

    def test_rejected_sshd_configuration_takes_nothing_else_down(self):
        # As after an edit with a typo, at boot or followed by a reload that sshd does not survive.
        for when in ('boot', 'reload'):
            with self.subTest(when=when):
                self.again()
                if when == 'boot':
                    (self.root / 'sshd-bad').write_text('PasswordAuthentification')
                self.start()
                self.until(lambda: 'attach' in self.steps(), 'the core')
                if when == 'reload':
                    self.ssh()
                    (self.root / 'sshd-bad').write_text('PasswordAuthentification')
                    os.kill(self.pid('sshd'), signal.SIGUSR1)
                    (self.root / 'sshd.pid').unlink()
                self.until(lambda: self.steps().count('sshd -t') >= 3, 'retries')
                tries = self.steps().count('sshd -t')
                time.sleep(2.5)                         # 50 polls, and 2 or 3 tries at sshd_retry=1
                self.assertLessEqual(self.steps().count('sshd -t') - tries, 3)
                core = self.pid('core')
                self.assertFalse((self.root / 'sshd.pid').exists())
                self.assertIsNone(self.process.poll())
                (self.root / 'sshd-bad').unlink()
                self.ssh()
                self.assertEqual(self.pid('core'), core)
                self.assertEqual(self.steps().count('attach'), 1)
                time.sleep(2.5)                         # sshd stays up for sshd_retry: then it is said to be open
                os.kill(self.process.pid, signal.SIGTERM)
                _, errors = self.finish()
                # Logged once, however often it is tried, and once when it is over.
                self.assertEqual(errors.count('Bad configuration option: PasswordAuthentification'), 1, errors)
                self.assertEqual(errors.count('SSH is open again'), 1, errors)

    def test_sshd_that_cannot_bind_is_tried_again_quietly(self):
        # sshd -t passes, but port 22 is taken or an address is missing: sshd exits as soon as it starts.
        (self.root / 'sshd-nobind').touch()
        self.start()
        self.until(lambda: self.steps().count('sshd -D') >= 4, 'retries')
        self.assertFalse((self.root / 'sshd.pid').exists())
        self.assertEqual(self.steps().count('attach'), 1)
        tries = self.steps().count('sshd -D')
        time.sleep(2.5)
        self.assertLessEqual(self.steps().count('sshd -D') - tries, 3)
        (self.root / 'sshd-nobind').unlink()
        self.ssh()
        time.sleep(2.5)
        os.kill(self.process.pid, signal.SIGTERM)
        _, errors = self.finish()
        self.assertEqual(errors.count('sshd exited right after it started (status 255)'), 1, errors)
        self.assertEqual(errors.count('SSH is open again'), 1, errors)

    def test_sshd_is_looked_after_while_the_core_waits(self):
        (self.root / 'core-fails').touch()
        self.start(SLEEP_SECONDS='3')
        self.ssh()
        def pauses():
            return sum(step.startswith('sleep ') for step in self.steps())
        time.sleep(1.5)
        before = pauses()
        self.until(lambda: pauses() > before, 'a new pause')
        before, sshd = pauses(), self.pid('sshd')
        os.kill(sshd, signal.SIGUSR1)
        self.until(lambda: self.pid('sshd') != sshd, 'a new sshd')
        self.assertEqual(pauses(), before, 'still the same pause')

    def test_terminate_during_a_pause_leaves_nothing_behind(self):
        (self.root / 'core-fails').touch()
        self.start(SLEEP_SECONDS='30')
        self.until(lambda: any(step.startswith('sleep ') for step in self.steps()), 'a pause')
        time.sleep(0.3)
        os.kill(self.process.pid, signal.SIGTERM)
        started = time.monotonic()
        code, _ = self.finish()                         # waits for the end of everything that holds stderr
        self.assertEqual(code, 143)
        self.assertLess(time.monotonic() - started, 5)

    def test_clock_that_went_back_does_not_hold_sshd_back(self):
        # As if the wall clock had been set back 1000 s after the last start: SECONDS lags behind.
        self.start(also=((r'sshd_next=\$\(\(SECONDS \+ sshd_retry\)\)', 'sshd_next=$((SECONDS + sshd_retry + 1000))', 1),))
        self.ready()
        sshd = self.pid('sshd')
        os.kill(sshd, signal.SIGUSR1)
        self.until(lambda: self.pid('sshd') != sshd, 'a new sshd')

    def test_what_the_log_says_of_the_core(self):
        (self.root / 'check-fails').touch()
        self.start()
        self.until(lambda: self.steps().count('core check') >= 2, 'a retry')
        (self.root / 'check-fails').unlink()
        self.ready()
        os.kill(self.pid('core'), signal.SIGKILL)
        self.ready(times=2)
        os.kill(self.process.pid, signal.SIGTERM)
        _, errors = self.finish()
        self.assertIn('sing-box did not start, public traffic is refused', errors)
        self.assertIn('sing-box exited (status 137), public traffic is refused', errors)
        self.assertNotIn('status 0', errors)

    def test_terminate_stops_both(self):
        self.start()
        self.ready()
        core, sshd = self.pid('core'), self.pid('sshd')
        os.kill(self.process.pid, signal.SIGTERM)
        code, errors = self.finish()
        self.assertEqual(code, 143, errors)
        self.assert_gone(core, sshd)


if __name__ == '__main__':
    unittest.main()
