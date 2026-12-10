#!/usr/bin/python3 -I
"""Rehearsal of install.py's writes without root or the host's files.

    python3 -B tests/test_install.py

install.py's ROOT is moved to a temporary tree, owners are kept by path because an
ordinary account cannot chown, and commands are answered from memory. A sudo
installation writes into the target account's home, which every process of that
account may change; the races such a process can run against it are played out at
the moment each would matter: a new file swapped for a symbolic link as soon as it
appears, ~/.config/xq replaced by a link right after root creates it, ~/.bashrc
swapped for a link while it is checked. Each test then shows that nothing outside
the home changed (content, mode, inode, owner) and that no path was chmod-ed or
chown-ed by its name.

The checks before and after the writes are played out the same way: the core unit runs
the controller's prepare and attach as root, in the archived file and as systemd has
loaded it; preflight() runs only in PID 1's network namespace (a /proc of the test's
own); every routing priority the controller reserves, per family, must be free.
install.py's own copies of the controller's hook contract are pinned to the controller's,
and the loaded core unit it accepts is one the controller's ON accepts.
"""
import sys
sys.dont_write_bytecode = True

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
INSTALL = HERE.parent / 'install.py'
CONTROLLER = HERE.parent / 'xq-proxyctl'
SHIPPED_UNIT = (HERE.parent / 'xq-proxy.service').read_text()


def load_installer():
    spec = importlib.util.spec_from_file_location('xq_install_under_test', INSTALL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


I = load_installer()
ACCOUNT = SimpleNamespace(pw_name='chris', pw_uid=1000, pw_gid=1000, pw_dir='/home/chris')
HOME = Path(ACCOUNT.pw_dir)
SOURCES = {'xq-proxyctl': b'#!/usr/bin/python3 -I\n"""Stand-in controller."""\n',
           'xq-proxy.service': b'[Unit]\nDescription=stand-in core\n',
           'xq-proxy-boot.service': b'[Unit]\nDescription=stand-in boot reset\n',
           'proxy.bash': b'# stand-in proxy.bash\nxq_proxystatus() { sudo /usr/local/sbin/xq-proxyctl status; }\n'}
BASHRC = b'# the account\'s own .bashrc\nalias ll="ls -l"\n'
UPDATED = BASHRC + I.SOURCE_BLOCK.encode()
SECRET = b'root:$6$not-for-the-account:19000:0:99999:7:::\n'
CAPABILITIES = 'cap_net_admin cap_net_raw cap_net_bind_service'
# One command of an Exec*Ex property as systemd 255 prints it: its path, argv and flags (+ is privileged).
HOOK = ('{{ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl {} ; flags={} ; '
        'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }}')
HOOKS_SHOW = ('systemctl', 'show', '--property=NeedDaemonReload', '--property=ExecStartPreEx',
              '--property=ExecStartPostEx', 'xq-proxy.service')
# What systemctl show prints of the shipped unit once it is loaded, in systemd's own order.
LOADED_HOOKS = (f'ExecStartPreEx={HOOK.format("prepare", "privileged")}\n'
                f'ExecStartPostEx={HOOK.format("attach", "privileged")}\nNeedDaemonReload=no\n')
# What install() creates outside the home; everything else there must stay as it was.
CREATED = ('/usr/local/sbin/xq-proxyctl', '/etc/systemd/system/xq-proxy.service',
           '/etc/systemd/system/xq-proxy-boot.service', '/etc/xq-proxy', '/var/lib/xq-proxy',
           '/var/backups/xq-proxy-before-install-')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def done(code=0, stdout='', stderr=''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def below(path, top):
    return path == top or path.startswith(top + '/')


class Tree:
    """A fresh machine below a temporary root, as install.py's file layer reaches it."""

    DIRECTORIES = {'/': 0o755, '/usr': 0o755, '/usr/local': 0o755, '/usr/local/sbin': 0o755, '/etc': 0o755,
                   '/etc/systemd': 0o755, '/etc/systemd/system': 0o755, '/var': 0o755, '/var/lib': 0o755,
                   '/var/backups': 0o755, '/home': 0o755, '/home/chris': 0o750}

    def __init__(self, test, bashrc=BASHRC):
        self.tmp = Path(tempfile.mkdtemp(prefix='xq-install-test-'))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / 'root'
        for logical, mode in self.DIRECTORIES.items():
            self.path(logical).mkdir(exist_ok=True)
            self.path(logical).chmod(mode)
        # What a process of the account would point root at: a file and a directory outside its home.
        self.put('/etc/shadow', SECRET, 0o640)
        self.path('/etc/sudoers.d').mkdir()
        self.path('/etc/sudoers.d').chmod(0o750)
        self.put('/etc/sudoers.d/README', b'# root only\n', 0o440)
        if bashrc is not None:
            self.put('/home/chris/.bashrc', bashrc, 0o644)
        self.owners = {}            # logical path -> (uid, gid), as chown() left it
        self.chowns = []            # (logical path, uid, gid, (device, inode)) of each chown()
        self.commands = []
        self.hooks = done(0, LOADED_HOOKS)      # systemctl show of the loaded unit's hooks
        self.by_name = []           # chmod/chown of a path by its name: install.py must make none
        test.enterContext(mock.patch.object(I, 'ROOT', self.root))
        test.enterContext(mock.patch.object(I, 'owner', self.owner))
        test.enterContext(mock.patch.object(I, 'chown', self.chown))
        test.enterContext(mock.patch.object(I, 'command', self.command))
        for name in ('chmod', 'chown', 'lchown'):
            test.enterContext(mock.patch.object(I.os, name, self.named(name)))

    def path(self, logical):
        return self.root.joinpath(*Path(logical).parts[1:])

    def put(self, logical, data, mode):
        path = self.path(logical)
        path.write_bytes(data)
        path.chmod(mode)

    def owner(self, info, where):
        where = str(where)
        if where in self.owners:
            return self.owners[where]
        return (ACCOUNT.pw_uid, ACCOUNT.pw_gid) if below(where, str(HOME)) else (0, 0)

    def chown(self, fd, uid, gid, where):
        info = os.fstat(fd)
        self.owners[str(where)] = (uid, gid)
        self.chowns.append((str(where), uid, gid, (info.st_dev, info.st_ino)))

    def named(self, name):
        real = getattr(os, name)

        def call(path, *args, **options):
            self.by_name.append((name, os.path.realpath(path) if not isinstance(path, int) else path))
            if name == 'chmod':
                return real(path, *args, **options)
        return call

    def command(self, name, *args, check=True, data=None):
        call = (name, *args)
        self.commands.append(call)
        if call == ('systemctl', 'show', '--property=AmbientCapabilities', '--property=CapabilityBoundingSet',
                    I.SERVICE):
            return done(0, f'AmbientCapabilities={CAPABILITIES}\nCapabilityBoundingSet={CAPABILITIES}\n')
        if call == HOOKS_SHOW:
            return self.hooks
        if call == ('systemctl', 'is-enabled', I.SERVICE):
            return done(0, 'disabled\n')
        if call == ('bash', '-n'):
            checked = subprocess.run(['/bin/bash', '-n'], input=data, capture_output=True, text=True, timeout=30)
            if check and checked.returncode:
                raise RuntimeError(f'bash -n failed: {checked.stderr.strip()}')
            return done(checked.returncode, '', checked.stderr)
        if call[:2] in (('useradd', '--system'), ('systemd-analyze', 'verify')) or call in (
                ('systemctl', 'daemon-reload'), ('systemctl', 'enable', 'xq-proxy-boot.service')):
            return done()
        raise AssertionError(f'install.py issued an unexpected command: {call}')

    def snapshot(self):
        """Every path below the root: type, mode, inode, content (or link target), and owner."""
        found = {}
        for directory, names, files in os.walk(self.root):
            for name in names + files:
                path = Path(directory) / name
                info = path.lstat()
                logical = '/' + str(path.relative_to(self.root))
                content = (sha(path.read_bytes()) if stat.S_ISREG(info.st_mode) else
                           os.readlink(path) if stat.S_ISLNK(info.st_mode) else None)
                found[logical] = (stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_ino, content,
                                  self.owner(None, logical) if logical in self.owners else None)
        return found

    def outside(self, snapshot):
        """The part of a snapshot outside the home that install() does not create."""
        return {path: value for path, value in snapshot.items()
                if not below(path, str(HOME)) and not any(below(path, top) or path.startswith(top)
                                                          for top in CREATED)}

    def inodes(self, snapshot):
        return {(self.root.stat().st_dev, value[2]) for value in snapshot.values()}

    def install(self, original=BASHRC):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            I.install(ACCOUNT, HOME, SOURCES, original, original + I.SOURCE_BLOCK.encode())
        return out.getvalue()


class Attack:
    """A process of the target account. It owns the home, so the moment an entry appears
    there (inotify tells it) it can rename it away and put a symbolic link in its place."""

    def __init__(self, tree, test, *, on, prefix, target, exact=False):
        self.tree, self.on, self.prefix, self.target, self.exact = tree, on, prefix, target, exact
        self.done = []
        self.real = getattr(os, on)
        test.enterContext(mock.patch.object(I.os, on, self.call))

    def call(self, path, *args, dir_fd=None, **options):
        result = self.real(path, *args, dir_fd=dir_fd, **options) if dir_fd is not None else self.real(path, *args, **options)
        name = os.path.basename(path)
        if not self.done and (name == self.prefix if self.exact else name.startswith(self.prefix)):
            self.swap(name, dir_fd, path)
        return result

    def swap(self, name, dir_fd, path):
        moved = '.moved-away-by-the-account'
        if dir_fd is not None:
            os.rename(name, moved, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.symlink(self.target, name, dir_fd=dir_fd)
        else:
            os.rename(path, os.path.join(os.path.dirname(path), moved))
            os.symlink(self.target, path)
        self.done.append(name)


class InstallTests(unittest.TestCase):
    def assert_nothing_outside_changed(self, tree, before):
        after = tree.snapshot()
        self.assertEqual(tree.outside(after), tree.outside(before))
        self.assertEqual(tree.by_name, [], 'install.py changed a path by its name')
        touched = {inode for _, _, _, inode in tree.chowns}
        self.assertEqual(touched & tree.inodes(tree.outside(before)), set(), 'chown() reached a file outside the home')
        self.assertEqual(tree.path('/etc/shadow').read_bytes(), SECRET)
        self.assertEqual(stat.S_IMODE(tree.path('/etc/shadow').stat().st_mode), 0o640)
        self.assertEqual(sorted(os.listdir(tree.path('/etc/sudoers.d'))), ['README'])

    def test_installation_writes_every_file_through_its_descriptor(self):
        tree = Tree(self)
        before = tree.snapshot()
        out = tree.install()
        self.assertIn('Installed for chris', out)
        self.assertIn('run xq_proxyon only when ready to enable WSL-wide routing (public destinations through the TUN, '
                      'private ranges direct).', out)
        expected = {'/usr/local/sbin/xq-proxyctl': (SOURCES['xq-proxyctl'], 0o755, (0, 0)),
                    '/etc/systemd/system/xq-proxy.service': (SOURCES['xq-proxy.service'], 0o644, (0, 0)),
                    '/etc/systemd/system/xq-proxy-boot.service': (SOURCES['xq-proxy-boot.service'], 0o644, (0, 0)),
                    '/home/chris/.config/xq/proxy.bash': (SOURCES['proxy.bash'], 0o644, (1000, 1000)),
                    '/home/chris/.bashrc': (UPDATED, 0o644, (1000, 1000))}
        for logical, (data, mode, ids) in expected.items():
            with self.subTest(logical):
                path = tree.path(logical)
                self.assertFalse(path.is_symlink())
                self.assertEqual((path.read_bytes(), stat.S_IMODE(path.stat().st_mode), tree.owners[logical]),
                                 (data, mode, ids))
        for logical, mode, ids in (('/etc/xq-proxy', 0o755, (0, 0)), ('/var/lib/xq-proxy', 0o700, (0, 0)),
                                   ('/home/chris/.config', 0o755, (1000, 1000)),
                                   ('/home/chris/.config/xq', 0o755, (1000, 1000))):
            with self.subTest(logical):
                self.assertTrue(tree.path(logical).is_dir())
                self.assertEqual((stat.S_IMODE(tree.path(logical).stat().st_mode), tree.owners[logical]), (mode, ids))
        (backup,) = tree.path('/var/backups').iterdir()
        self.assertRegex(backup.name, r'^xq-proxy-before-install-[0-9a-f]{8}$')
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o700)
        self.assertEqual(tree.owners[f'/var/backups/{backup.name}'], (0, 0))
        self.assertEqual((backup / 'bashrc').read_bytes(), BASHRC)
        record = json.loads((backup / 'installation.json').read_text())
        self.assertEqual(record['created_files'], ['/usr/local/sbin/xq-proxyctl', '/etc/systemd/system/xq-proxy.service',
                                                   '/etc/systemd/system/xq-proxy-boot.service',
                                                   '/home/chris/.config/xq/proxy.bash'])
        self.assertEqual(record['created_directories'], ['/etc/xq-proxy', '/var/lib/xq-proxy', '/home/chris/.config',
                                                         '/home/chris/.config/xq'])
        self.assertTrue(record['bashrc_existed'] and record['bashrc_updated'] and record['boot_unit_enabled'])
        self.assertIs(record['completed'], True)
        self.assertEqual(record['bashrc_mode'], 0o644)
        leftovers = [path for path in tree.snapshot() if '.install-' in path]
        self.assertEqual(leftovers, [], 'no temporary file is left behind')
        self.assertIn(('bash', '-n'), tree.commands, 'the installed .bashrc is checked from what was read back')
        self.assertNotIn(('bash', '-n', str(HOME / '.bashrc')), tree.commands, 'never by its path as root')
        self.assert_nothing_outside_changed(tree, before)

    def test_an_existing_config_directory_keeps_its_owner_and_mode(self):
        tree = Tree(self)
        tree.path('/home/chris/.config').mkdir()
        tree.path('/home/chris/.config').chmod(0o700)
        tree.install()
        self.assertEqual(stat.S_IMODE(tree.path('/home/chris/.config').stat().st_mode), 0o700)
        self.assertNotIn('/home/chris/.config', [where for where, *_ in tree.chowns])
        self.assertEqual(tree.owners['/home/chris/.config/xq'], (1000, 1000))

    def test_empty_system_directories_found_get_the_modes_of_new_ones(self):
        """Y10: /etc/xq-proxy and /var/lib/xq-proxy that are there already (preflight lets only empty ones
        of root through) keep their owner, are not recorded as created, and get the mode a new one gets."""
        tree = Tree(self)
        for logical, mode in (('/etc/xq-proxy', 0o700), ('/var/lib/xq-proxy', 0o755)):
            tree.path(logical).mkdir()
            tree.path(logical).chmod(mode)
        tree.by_name.clear()                                # the preparation's own chmod
        tree.install()
        self.assertEqual(stat.S_IMODE(tree.path('/etc/xq-proxy').stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(tree.path('/var/lib/xq-proxy').stat().st_mode), 0o700)
        chowned = [where for where, *_ in tree.chowns]
        self.assertNotIn('/etc/xq-proxy', chowned)
        self.assertNotIn('/var/lib/xq-proxy', chowned)
        (backup,) = tree.path('/var/backups').iterdir()
        record = json.loads((backup / 'installation.json').read_text())
        self.assertEqual(record['created_directories'], ['/home/chris/.config', '/home/chris/.config/xq'])
        self.assertEqual(tree.by_name, [], 'through the descriptor, not by the name')

    def test_a_new_file_swapped_for_a_link_changes_nothing_outside_the_home(self):
        for name in ('proxy.bash', '.bashrc'):
            with self.subTest(name):
                tree = Tree(self)
                attack = Attack(tree, self, on='open', prefix=f'.{name}.install-', target=str(tree.path('/etc/shadow')))
                before = tree.snapshot()
                with self.assertRaisesRegex(RuntimeError, 'was replaced by something else while it was written; refused'):
                    tree.install()
                self.assertEqual(len(attack.done), 1, 'the race was run')
                self.assert_nothing_outside_changed(tree, before)
                # The account's own link is all it got: root wrote only the file it had created.
                self.assertTrue(tree.path(f'/home/chris/{".config/xq/" if name == "proxy.bash" else ""}{name}').is_symlink())

    def test_a_link_planted_at_the_temporary_name_is_never_followed(self):
        """The account cannot know the random name, but if it did: the temporary file is created
        exclusively, without following a link, so a link waiting there stops the write."""
        for name, directory in (('proxy.bash', '/home/chris/.config/xq'), ('.bashrc', '/home/chris')):
            with self.subTest(name):
                tree = Tree(self)
                for made in ('/home/chris/.config', '/home/chris/.config/xq'):
                    tree.path(made).mkdir()
                    tree.path(made).chmod(0o755)
                tree.path(f'{directory}/.{name}.install-feedfacecafe').symlink_to(tree.path('/etc/shadow'))
                tree.by_name.clear()                        # the account's own preparation
                before = tree.snapshot()
                real = I.secrets.token_hex
                with mock.patch.object(I.secrets, 'token_hex',
                                       lambda n=None, real=real: 'feedfacecafe' if n == 6 else real(n)):
                    with self.assertRaises(FileExistsError):
                        tree.install()
                self.assert_nothing_outside_changed(tree, before)
                self.assertTrue(tree.path(f'{directory}/.{name}.install-feedfacecafe').is_symlink())

    def test_a_link_in_place_of_a_new_config_directory_changes_nothing_outside_the_home(self):
        for directory in ('.config', 'xq'):
            with self.subTest(directory):
                tree = Tree(self)
                attack = Attack(tree, self, on='mkdir', prefix=directory, target=str(tree.path('/etc/sudoers.d')),
                                exact=True)
                before = tree.snapshot()
                with self.assertRaisesRegex(RuntimeError, 'is a symbolic link or not a directory; refused'):
                    tree.install()
                self.assertEqual(attack.done, [directory])
                self.assert_nothing_outside_changed(tree, before)

    def test_a_config_directory_replaced_once_it_was_opened_changes_nothing_outside_the_home(self):
        tree = Tree(self)
        sudoers = str(tree.path('/etc/sudoers.d'))
        real = tree.chown

        def chown(fd, uid, gid, where):
            real(fd, uid, gid, where)
            if str(where) == '/home/chris/.config/xq':
                xq = tree.path(where)
                xq.rename(xq.with_name('xq-moved-away'))
                xq.symlink_to(sudoers)
        self.enterContext(mock.patch.object(I, 'chown', chown))
        before = tree.snapshot()
        with self.assertRaisesRegex(RuntimeError, '/home/chris/.config/xq is a symbolic link or not a directory; refused'):
            tree.install()
        self.assertEqual(tree.owners['/home/chris/.config/xq'], (1000, 1000))
        self.assertEqual(stat.S_IMODE(tree.path('/home/chris/.config/xq-moved-away').stat().st_mode), 0o755,
                         'the mode went to the directory root created, through its descriptor')
        self.assert_nothing_outside_changed(tree, before)

    def test_bashrc_is_read_through_the_descriptor_that_was_checked(self):
        tree = Tree(self)
        bashrc = tree.path('/home/chris/.bashrc')
        real = tree.owner

        def owner(info, where):
            if str(where) == '/home/chris/.bashrc' and not bashrc.is_symlink():
                bashrc.rename(bashrc.with_name('.bashrc-moved-away'))
                bashrc.symlink_to(tree.path('/etc/shadow'))
            return real(info, where)
        with mock.patch.object(I, 'owner', owner):
            self.assertEqual(I.read_bashrc(ACCOUNT, HOME), (BASHRC, 0o644), 'what was checked, not the link')
        bashrc.unlink()
        bashrc.symlink_to(tree.path('/etc/shadow'))
        with self.assertRaisesRegex(RuntimeError, r'^Existing \.bashrc must be a normal file owned by the target '
                                                  r'account; merge symlinked dotfiles manually \(.*symbolic link'):
            I.read_bashrc(ACCOUNT, HOME)
        self.assertEqual(tree.by_name, [])

    def test_bashrc_that_is_not_the_accounts_own_file_is_refused(self):
        tree = Tree(self)
        tree.owners['/home/chris/.bashrc'] = (0, 0)
        with self.assertRaisesRegex(RuntimeError, r'^Existing \.bashrc must be a normal file owned by the target account'):
            I.read_bashrc(ACCOUNT, HOME)
        tree.owners.clear()
        tree.path('/home/chris/.bashrc').unlink()
        os.mkfifo(tree.path('/home/chris/.bashrc'))
        with self.assertRaisesRegex(RuntimeError, 'is not a regular file'):
            I.read_bashrc(ACCOUNT, HOME)                    # and does not wait for a writer
        tree.path('/home/chris/.bashrc').unlink()
        self.assertEqual(I.read_bashrc(ACCOUNT, HOME), (b'', None))
        before = tree.snapshot()
        tree.install(original=b'')
        self.assertEqual(tree.path('/home/chris/.bashrc').read_bytes(), I.SOURCE_BLOCK.encode())
        self.assertEqual(stat.S_IMODE(tree.path('/home/chris/.bashrc').stat().st_mode), 0o644)
        self.assert_nothing_outside_changed(tree, before)

    def test_a_bashrc_changed_during_the_installation_is_not_replaced(self):
        tree = Tree(self)
        real = tree.command

        def command(name, *args, **options):
            if (name, *args[:1]) == ('systemd-analyze', 'verify'):
                tree.put('/home/chris/.bashrc', BASHRC + b'# edited meanwhile\n', 0o644)
            return real(name, *args, **options)
        self.enterContext(mock.patch.object(I, 'command', command))
        with self.assertRaisesRegex(RuntimeError, r'^\.bashrc changed during installation; no replacement performed\.$'):
            tree.install()
        self.assertEqual(tree.path('/home/chris/.bashrc').read_bytes(), BASHRC + b'# edited meanwhile\n')

    def test_a_bashrc_changed_right_after_its_replacement_is_reported_and_not_checked_by_name(self):
        """bash -n checks the bytes read back through the checked descriptor; other bytes stop the installation."""
        tree = Tree(self)
        real = I.write_file

        def write_file(logical, data, *rest, **options):
            real(logical, data, *rest, **options)
            if str(logical) == '/home/chris/.bashrc':
                tree.path(logical).write_bytes(data + b'# edited right after\n')
        self.enterContext(mock.patch.object(I, 'write_file', write_file))
        with self.assertRaisesRegex(RuntimeError, r'^\.bashrc changed right after its replacement; '
                                                  r'inspect it before using the switch\.$'):
            tree.install()
        self.assertNotIn(('bash', '-n'), tree.commands)
        self.assertEqual(tree.by_name, [])

    def test_the_loaded_core_unit_must_run_prepare_and_attach_as_root(self):
        """What ON checks before its first change, once systemd has read the units: prepare and attach as
        root (+), neither allowed to fail, and nothing newer on disk than what systemd holds. Until then
        the boot reset is not enabled."""
        tree = Tree(self)
        tree.install()
        calls = tree.commands
        self.assertLess(calls.index(('systemctl', 'daemon-reload')), calls.index(HOOKS_SHOW))
        self.assertLess(calls.index(HOOKS_SHOW), calls.index(('systemctl', 'enable', 'xq-proxy-boot.service')))
        prepare = 'prepare ; flags=privileged'
        attach = 'attach ; flags=privileged'
        cases = {
            'the unit of 2026-11-27, without prepare': (done(0, LOADED_HOOKS.split('\n', 1)[1]),
                                                        'the loaded xq-proxy.service does not run ExecStartPre=+'
                                                        '/usr/local/sbin/xq-proxyctl prepare as root'),
            'prepare as the core\'s user': (done(0, LOADED_HOOKS.replace(prepare, 'prepare ; flags=')),
                                            'the loaded xq-proxy.service does not run ExecStartPre=+'
                                            '/usr/local/sbin/xq-proxyctl prepare as root'),
            'attach whose failure is ignored': (done(0, LOADED_HOOKS.replace(attach, 'attach ; flags=ignore-failure '
                                                                                     'privileged')),
                                                'the loaded xq-proxy.service does not run ExecStartPost=+'
                                                '/usr/local/sbin/xq-proxyctl attach as root'),
            'attach of another controller': (done(0, LOADED_HOOKS.replace('xq-proxyctl attach', 'xq-proxyctl attach2')),
                                             'the loaded xq-proxy.service does not run ExecStartPost=+'
                                             '/usr/local/sbin/xq-proxyctl attach as root'),
            'the file changed after the reload': (done(0, LOADED_HOOKS.replace('NeedDaemonReload=no',
                                                                               'NeedDaemonReload=yes')),
                                                  'the loaded xq-proxy.service is older than its file '
                                                  '(NeedDaemonReload=yes)'),
            'systemd does not answer': (done(1, '', 'Failed to connect to bus: No such file or directory'),
                                        'systemctl show xq-proxy.service failed: Failed to connect to bus: '
                                        'No such file or directory'),
        }
        for label, (shown, said) in cases.items():
            with self.subTest(label):
                tree = Tree(self)
                tree.hooks = shown
                with self.assertRaisesRegex(RuntimeError, '^' + re.escape(f'Unexpected core unit after daemon-reload '
                                                                          f'({said}); inspect systemd before using '
                                                                          'the switch.') + '$'):
                    tree.install()
                self.assertIn(HOOKS_SHOW, tree.commands)
                self.assertNotIn(('systemctl', 'enable', 'xq-proxy-boot.service'), tree.commands)
                (backup,) = tree.path('/var/backups').iterdir()
                self.assertFalse(json.loads((backup / 'installation.json').read_text())['boot_unit_enabled'])


class CoreUnitTests(unittest.TestCase):
    """The core unit the installation writes runs the controller's prepare and attach as root, each once."""

    PREPARE = 'ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare\n'
    ATTACH = 'ExecStartPost=+/usr/local/sbin/xq-proxyctl attach\n'
    NO_PREPARE = 'xq-proxy.service must set ExecStartPre= exactly once, to +/usr/local/sbin/xq-proxyctl prepare'
    NO_ATTACH = 'xq-proxy.service must set ExecStartPost= exactly once, to +/usr/local/sbin/xq-proxyctl attach'

    def units(self):
        """Core units that do not run prepare and attach as ON needs, and what is said of each."""
        def replaced(line, by):
            self.assertEqual(SHIPPED_UNIT.count(line), 1)
            return SHIPPED_UNIT.replace(line, by)
        prepare, attach = self.PREPARE, self.ATTACH
        return {
            'the unit of 2026-11-27, without prepare': (replaced(prepare, ''), self.NO_PREPARE),
            'prepare as the core\'s user': (replaced(prepare, prepare.replace('=+', '=')), self.NO_PREPARE),
            'prepare whose failure is ignored': (replaced(prepare, prepare.replace('=+', '=-+')), self.NO_PREPARE),
            'prepare twice': (replaced(prepare, prepare * 2), self.NO_PREPARE),
            'prepare reset by an empty assignment': (replaced(prepare, prepare + 'ExecStartPre=\n'), self.NO_PREPARE),
            'another command before the core': (replaced(prepare, prepare + 'ExecStartPre=/bin/true\n'), self.NO_PREPARE),
            'attach missing': (replaced(attach, ''), self.NO_ATTACH),
            'attach of another controller': (replaced(attach, attach.replace('/usr/local/sbin', '/usr/sbin')),
                                             self.NO_ATTACH),
            'prepare where attach belongs': (replaced(attach, attach.replace('attach', 'prepare')), self.NO_ATTACH),
        }

    def test_the_shipped_unit_runs_prepare_and_attach_as_root(self):
        self.assertIsNone(I.unit_hook_issue(SHIPPED_UNIT))
        self.assertIsNone(I.unit_capability_issue(SHIPPED_UNIT))
        for label, (text, said) in self.units().items():
            with self.subTest(label):
                self.assertEqual(I.unit_hook_issue(text), said)

    def test_the_shipped_unit_feeds_the_core_its_configuration_on_standard_input(self):
        """2026-12-09 (revision D, item 17): sing-box reads the configuration once, from standard input
        systemd opens on the file, so a SIGHUP cannot make it reload and build xq-tun again; never
        -c /dev/stdin, which sing-box opens again on a reload, nor the path itself."""
        text = (I.SOURCE / I.SERVICE).read_text()
        self.assertEqual(re.findall(r'^StandardInput=(.*)$', text, re.M), ['file:/etc/xq-proxy/sing-box.json'])
        self.assertEqual(re.findall(r'^ExecStart=(.*)$', text, re.M), ['/usr/bin/sing-box run -c stdin'])
        self.assertNotRegex(text, r'(?m)^(?!#).*(/dev/stdin|run -c /etc/xq-proxy)')

    def test_read_sources_refuses_such_a_unit_before_anything_is_installed(self):
        tree = Tree(self)
        source = tree.tmp / 'source'
        source.mkdir()
        for name in ('xq-proxyctl', 'xq-proxy.service', 'xq-proxy-boot.service', 'proxy.bash'):
            shutil.copyfile(HERE.parent / name, source / name)
        self.enterContext(mock.patch.object(I, 'SOURCE', source))
        self.assertEqual(sorted(I.read_sources()), sorted(['xq-proxyctl', 'xq-proxy.service', 'xq-proxy-boot.service',
                                                           'proxy.bash']))
        for label, (text, said) in self.units().items():
            with self.subTest(label):
                (source / 'xq-proxy.service').write_text(text)
                with self.assertRaisesRegex(RuntimeError, '^' + re.escape('The archived core unit does not record and '
                                                                          f'attach the core\'s start: {said}.') + '$'):
                    I.read_sources()


class HookContractTests(unittest.TestCase):
    """install.py keeps its own copies of the controller's hook contract: CORE_HOOKS, CONTROLLER and privileged_hook
    are the controller's UNIT_HOOKS, INSTALLED and privileged_hook. What install() accepts of the loaded core unit
    after its daemon-reload, the controller's ON (unit_fault()) accepts, and what that ON refuses, install() refuses."""

    COMMAND = ('{{ path={} ; argv[]={} ; flags={} ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; '
               'status=0/0 }}')

    def setUp(self):
        self.scope = I.controller_scope(CONTROLLER.read_bytes())

    def ex(self, key, action, flags='privileged', path=str(I.CONTROLLER)):
        """One command of the property key + 'Ex' as systemd 255 prints it."""
        return f'{key}Ex=' + self.COMMAND.format(path, f'{path} {action}', flags)

    def shown(self, lines, argv):
        """systemctl show of the core unit as systemd answers it: of `lines`, the properties asked for."""
        self.assertEqual((Path(argv[0]).name, argv[1], argv[-1]), ('systemctl', 'show', I.SERVICE))
        asked = {arg.split('=', 1)[1] for arg in argv if arg.startswith('--property=')}
        return done(0, ''.join(line + '\n' for line in lines if line.partition('=')[0] in asked))

    def judged(self, lines):
        """What install() finds wrong with this loaded core unit (as it checks it after daemon-reload), and what
        the controller's ON does (unit_fault(), through the controller's own run())."""
        self.scope['run'] = lambda argv, **options: self.shown(lines, argv)
        with mock.patch.object(I, 'command', lambda name, *args, **options: self.shown(lines, [name, *args])):
            found = I.loaded_unit_issue() or I.loaded_hook_issue()
        return found, self.scope['unit_fault']()

    def test_the_copies_are_the_controllers(self):
        scope = self.scope
        self.assertEqual(list(I.CORE_HOOKS), [(written, action) for _, written, action in scope['UNIT_HOOKS']])
        self.assertEqual([shown for shown, _, _ in scope['UNIT_HOOKS']], [key + 'Ex' for key, _ in I.CORE_HOOKS])
        self.assertEqual(str(I.CONTROLLER), scope['INSTALLED'])
        results = set()
        for action, other in (('prepare', 'attach'), ('attach', 'prepare')):
            for path in (str(I.CONTROLLER), '/usr/sbin/xq-proxyctl'):
                for argv in (f'{path} {action}', f'{path} {action} now', f'{path} {other}'):
                    for flags in ('privileged', '', 'ignore-failure privileged', 'privileged no-env-expand',
                                  'no-setuid', 'ignore-failure'):
                        value = self.COMMAND.format(path, argv, flags)
                        with self.subTest(value=value):
                            results.add(I.privileged_hook(value, action))
                            self.assertEqual(I.privileged_hook(value, action), scope['privileged_hook'](value, action))
        self.assertEqual(results, {True, False})
        # The property without Ex shows no +: it is no command of either.
        plain = ('{ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl prepare ; '
                 'ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }')
        self.assertEqual((I.privileged_hook(plain, 'prepare'), scope['privileged_hook'](plain, 'prepare')),
                         (False, False))

    def test_the_loaded_unit_install_accepts_is_one_the_controllers_on_accepts(self):
        prepare, attach = self.ex('ExecStartPre', 'prepare'), self.ex('ExecStartPost', 'attach')
        self.assertEqual(f'{prepare}\n{attach}\nNeedDaemonReload=no\n', LOADED_HOOKS, 'what the installations get')
        capabilities = [f'AmbientCapabilities={CAPABILITIES}', f'CapabilityBoundingSet={CAPABILITIES}']
        self.assertEqual(self.judged([*capabilities, prepare, attach, 'NeedDaemonReload=no']), (None, None))
        no_prepare = ('the loaded xq-proxy.service does not run ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare '
                      'as root')
        no_attach = 'the loaded xq-proxy.service does not run ExecStartPost=+/usr/local/sbin/xq-proxyctl attach as root'
        cases = {
            'the unit of 2026-11-27, without prepare': ([*capabilities, attach, 'NeedDaemonReload=no'], no_prepare),
            'prepare as the core\'s user': ([*capabilities, self.ex('ExecStartPre', 'prepare', ''), attach,
                                             'NeedDaemonReload=no'], no_prepare),
            'attach whose failure is ignored': ([*capabilities, prepare,
                                                 self.ex('ExecStartPost', 'attach', 'ignore-failure privileged'),
                                                 'NeedDaemonReload=no'], no_attach),
            'attach of another controller': ([*capabilities, prepare,
                                              self.ex('ExecStartPost', 'attach', path='/usr/sbin/xq-proxyctl'),
                                              'NeedDaemonReload=no'], no_attach),
            'the file changed after the reload': ([*capabilities, prepare, attach, 'NeedDaemonReload=yes'],
                                                  'the loaded xq-proxy.service is older than its file '
                                                  '(NeedDaemonReload=yes)'),
            'no capability for the entry': ([line.replace(' cap_net_bind_service', '') for line in capabilities]
                                            + [prepare, attach, 'NeedDaemonReload=no'],
                                            'the loaded xq-proxy.service AmbientCapabilities lacks '
                                            'CAP_NET_BIND_SERVICE'),
        }
        for label, (lines, said) in cases.items():
            with self.subTest(label):
                found, refused = self.judged(lines)
                self.assertIsNotNone(refused, 'the controller\'s ON accepts this unit')
                self.assertEqual(found, said)


class EmptyOutputTests(unittest.TestCase):
    """A command that prints nothing, or not what it lists, never ends install.py in a traceback (json.loads('') of
    ip, nft or systemctl, IndexError on an empty sing-box version) nor lets a check pass: preflight() refuses with
    what was asked and what came back, at that command, before any change; install() stops with the same clarity.
    Empty output that means "none" (conntrack zone, ss listeners, is-enabled of a unit that is not there) is accepted.

    preflight() runs offline here: its host checks, the controller's tools and the files it reads are stood in for
    (the controller and units are this directory's), and every command is answered from memory."""

    VERSION_TEXT = ('sing-box version 1.14.4\n\nEnvironment: go1.26.10 linux/amd64\n'
                    'Tags: with_gvisor,with_quic,with_dhcp\nRevision: c005f35300ce76427dc285481ec5695f5b179cd2\n')
    NFT = {'nftables': [{'metainfo': {'version': '1.0.9', 'release_name': 'Old Doc Yak #3', 'json_schema_version': 1}},
                        {'table': {'family': 'inet', 'name': 'someone_else', 'handle': 1}}]}
    LINKS = [{'ifindex': 1, 'ifname': 'lo', 'flags': ['LOOPBACK', 'UP', 'LOWER_UP'], 'mtu': 65536},
             {'ifindex': 2, 'ifname': 'eth0', 'flags': ['BROADCAST', 'MULTICAST', 'UP', 'LOWER_UP'], 'mtu': 1500}]
    RULES = {'-4': [{'priority': 0, 'src': 'all', 'table': '255'}, {'priority': 32766, 'src': 'all', 'table': '254'},
                    {'priority': 32767, 'src': 'all', 'table': '253'}],
             '-6': [{'priority': 0, 'src': 'all', 'table': '255'}, {'priority': 32766, 'src': 'all', 'table': '254'}]}
    ROUTES = {'-4': [{'dst': 'default', 'gateway': '172.21.32.1', 'dev': 'eth0', 'flags': []},
                     {'type': '2', 'dst': '127.0.0.1', 'dev': 'lo', 'table': '255', 'flags': []}],
              '-6': [{'dst': 'fe80::/64', 'dev': 'eth0', 'metric': 256, 'flags': []},
                     {'type': '2', 'dst': '::1', 'dev': 'lo', 'table': '255', 'flags': []}]}
    MAIN = [{'dst': 'default', 'gateway': '172.21.32.1', 'dev': 'eth0', 'flags': []},
            {'dst': '172.21.32.0/20', 'dev': 'eth0', 'protocol': 'kernel', 'scope': 'link', 'prefsrc': '172.21.38.15',
             'flags': []}]
    PROBE = ('unshare', '--net', '--', '/bin/sh', '-c')

    def setUp(self):
        self.tree = Tree(self)
        core = self.tree.tmp / 'sing-box'
        core.write_bytes(b'#!/bin/false\n')
        resolver = self.tree.tmp / 'resolv.conf'
        resolver.write_bytes(b'nameserver 10.255.255.254\n')
        sysctl = self.tree.tmp / 'proc-sys-net'
        (sysctl / 'ipv6').mkdir(parents=True)
        sources = {name: (HERE.parent / name).read_bytes()
                   for name in ('xq-proxyctl', 'xq-proxy.service', 'xq-proxy-boot.service', 'proxy.bash')}
        self.scope = I.controller_scope(sources['xq-proxyctl'])
        for name, value in (('CORE', core), ('RESOLVER', resolver), ('SYSCTL', sysctl), ('TUN_DEVICE', Path(os.devnull)),
                            ('target_account', lambda: (ACCOUNT, HOME)), ('host_issue', lambda: None),
                            ('read_sources', lambda: dict(sources)), ('missing_tools', lambda scope: []),
                            ('threshold_issue', lambda port: None), ('lexists', lambda path: False),
                            ('directory_issue', lambda account, home: None), ('command', self.command)):
            self.enterContext(mock.patch.object(I, name, value))
        self.enterContext(mock.patch.object(I.os, 'geteuid', return_value=0))
        self.enterContext(mock.patch.object(I.platform, 'release', return_value='6.18.58.1-microsoft-standard-WSL2'))
        self.enterContext(mock.patch.object(I.shutil, 'which', lambda name, path=None: '/usr/bin/' + name))
        for module in (I.pwd, I.grp):
            lookup = 'getpwnam' if module is I.pwd else 'getgrnam'
            self.enterContext(mock.patch.object(module, lookup, side_effect=KeyError('no xq-proxy here')))
        self.calls = []
        self.replies = {
            ('wslinfo', '--networking-mode'): done(0, 'nat\n'),
            (str(core), 'version'): done(0, self.VERSION_TEXT),
            **{('systemctl', 'show', unit, '-p', 'LoadState', '--value'): done(0, 'not-found\n') for unit in I.UNITS},
            ('systemctl', 'is-active', '--quiet', 'sing-box.service'): done(3),
            ('systemctl', 'is-enabled', 'sing-box.service'): done(1, '', 'Failed to get unit file state for '
                                                                         'sing-box.service: No such file or directory'),
            ('nft', '-j', 'list', 'ruleset'): done(0, json.dumps(self.NFT)),
            ('ip', '-j', 'link', 'show'): done(0, json.dumps(self.LINKS)),
            **{('ip', '-N', '-j', family, 'rule', 'show'): done(0, json.dumps(rules)) for family, rules in self.RULES.items()},
            **{('ip', '-N', '-j', family, 'route', 'show', 'table', 'all'): done(0, json.dumps(routes))
               for family, routes in self.ROUTES.items()},
            ('ip', '-j', '-4', 'route', 'show', 'table', 'main'): done(0, json.dumps(self.MAIN)),
            ('ip', '-j', 'link', 'show', 'dev', 'eth0'): done(0, json.dumps(self.LINKS[1:])),
            (self.scope['CONNTRACK'], '-L', '-f', 'ipv4', '--zone', str(self.scope['DNS_ZONE'])):
                done(0, '', 'conntrack v1.4.8 (conntrack-tools): 0 flow entries have been shown.\n'),
            tuple(I.listener_command(self.scope['DNS_PORT'])): done(0, ''),
            ('nft', '--check', '-f', '-'): done(),
            ('bash', '-n'): done(),
        }

    def command(self, name, *args, check=True, data=None):
        """install.py's command(), answered from memory: a failure with check raises as the real one does."""
        call = (name, *args)
        self.calls.append(call)
        if call[:5] == self.PROBE and len(call) == 6:
            result = done()
        elif call in self.replies:
            result = self.replies[call]
        else:
            raise AssertionError(f'install.py issued an unexpected command: {call}')
        if check and result.returncode:
            raise RuntimeError(f'{name} {" ".join(args)} failed: {result.stderr.strip()}')
        return result

    def test_preflight_passes_on_what_the_commands_print_here(self):
        before = self.tree.snapshot()
        account, home, _, original, _, port = I.preflight()
        self.assertEqual((account, home, original, port), (ACCOUNT, HOME, BASHRC, 40))
        self.assertEqual(self.tree.snapshot(), before)
        self.assertEqual(sum(call[:5] == self.PROBE for call in self.calls), 1, 'the routing probe ran')
        self.assertIn(('nft', '--check', '-f', '-'), self.calls)

    def test_each_listing_that_prints_nothing_or_no_list_is_refused_where_it_is_read(self):
        lists = {('nft', '-j', 'list', 'ruleset'): 'the nftables ruleset',
                 ('ip', '-j', 'link', 'show'): 'the network interfaces',
                 ('ip', '-N', '-j', '-4', 'rule', 'show'): 'the -4 policy routing rules',
                 ('ip', '-N', '-j', '-6', 'rule', 'show'): 'the -6 policy routing rules',
                 ('ip', '-N', '-j', '-4', 'route', 'show', 'table', 'all'): 'the -4 routes',
                 ('ip', '-N', '-j', '-6', 'route', 'show', 'table', 'all'): 'the -6 routes',
                 ('ip', '-j', '-4', 'route', 'show', 'table', 'main'): 'the main IPv4 routing table',
                 ('ip', '-j', 'link', 'show', 'dev', 'eth0'): 'the interface eth0'}
        for call, what in lists.items():
            nft = call[0] == 'nft'
            shape = 'object with a list of objects under "nftables"' if nft else 'list of objects'
            for printed in ('', '\n', '  \n'):
                said = f'{" ".join(call)} printed nothing, so {what} cannot be checked; refused before any change.'
                self.assert_refused_at(call, done(0, printed), said)
            for printed in ('not json', '{"nftables":', '[1, 2]', '["lo"]', '{}', 'null', '[]' if nft else '{"x": []}',
                            '{"nftables": {}}' if nft else '[{"ifname": "lo"}, "eth0"]'):
                said = (f'{" ".join(call)} printed no JSON {shape} ({printed!r}), so {what} cannot be checked; '
                        'refused before any change.')
                self.assert_refused_at(call, done(0, printed), said)

    def test_a_command_that_prints_nothing_is_refused_where_it_is_read(self):
        version = (str(I.CORE), 'version')
        cases = {
            ('wslinfo', '--networking-mode'): (done(0, ''), 'wslinfo --networking-mode printed nothing, so WSL NAT '
                                                            'networking cannot be confirmed; refused before any change.'),
            version: (done(0, ''), 'This bundle was validated with official sing-box 1.14.4 including with_gvisor; '
                                   f'{I.CORE} version printed nothing.'),
            **{('systemctl', 'show', unit, '-p', 'LoadState', '--value'):
               (done(0, '\n'), f'Cannot read whether systemd knows {unit} (systemctl show -p LoadState printed nothing); '
                               'refused before any change.') for unit in I.UNITS},
        }
        for call, (result, said) in cases.items():
            self.assert_refused_at(call, result, said)
        # What they print otherwise is named too, and a failed systemctl is no "not-found".
        self.assert_refused_at(('wslinfo', '--networking-mode'), done(0, 'mirrored\n'),
                               'This archived controller expects WSL NAT networking, not mirrored networking.')
        self.assert_refused_at(version, done(0, 'sing-box version 1.13.0\n'),
                               'This bundle was validated with official sing-box 1.14.4 including with_gvisor; '
                               f"{I.CORE} version printed 'sing-box version 1.13.0'.")
        self.assert_refused_at(('systemctl', 'show', I.SERVICE, '-p', 'LoadState', '--value'),
                               done(1, '', 'Failed to connect to bus: No such file or directory'),
                               f'Cannot read whether systemd knows {I.SERVICE} (systemctl show -p LoadState printed '
                               'nothing, exit 1: Failed to connect to bus: No such file or directory); refused before any '
                               'change.')
        self.assert_refused_at(('systemctl', 'show', I.SERVICE, '-p', 'LoadState', '--value'), done(0, 'loaded\n'),
                               f'Existing systemd unit: {I.SERVICE}')

    def assert_refused_at(self, call, result, said):
        """preflight() with `call` answered by `result`: RuntimeError `said`, raised at that call (nothing asked
        after it), and nothing changed."""
        with self.subTest(call=' '.join(call), printed=result.stdout):
            saved = self.replies[call]
            self.replies[call] = result
            self.calls.clear()
            before = self.tree.snapshot()
            try:
                with self.assertRaises(RuntimeError) as raised:
                    I.preflight()
            finally:
                self.replies[call] = saved
            self.assertEqual(str(raised.exception), said)
            self.assertEqual(self.calls[-1], call, 'refused where the output was read')
            self.assertEqual(self.tree.snapshot(), before)

    def test_install_stops_clearly_when_systemd_prints_nothing_after_the_reload(self):
        capabilities = ('systemctl', 'show', '--property=AmbientCapabilities', '--property=CapabilityBoundingSet',
                        I.SERVICE)
        for label, call, said in (
                ('capabilities', capabilities, 'Unexpected core unit after daemon-reload (systemctl show xq-proxy.service '
                                               'printed nothing); inspect systemd before using the switch.'),
                ('hooks', HOOKS_SHOW, 'Unexpected core unit after daemon-reload (systemctl show xq-proxy.service '
                                      'printed nothing); inspect systemd before using the switch.'),
                ('autostart', ('systemctl', 'is-enabled', I.SERVICE), 'Unexpected core autostart state (systemctl '
                                                                      'is-enabled printed nothing); inspect systemd '
                                                                      'before using the switch.')):
            with self.subTest(label):
                tree = Tree(self)
                answer = tree.command

                def command(name, *args, call=call, answer=answer, **options):
                    return done(0, '') if (name, *args) == call else answer(name, *args, **options)

                self.enterContext(mock.patch.object(I, 'command', command))
                with self.assertRaisesRegex(RuntimeError, '^' + re.escape(said) + '$'):
                    tree.install()
                (backup,) = tree.path('/var/backups').iterdir()
                record = json.loads((backup / 'installation.json').read_text())
                self.assertTrue(record['created_files'])
                # Stopped at the last check, after the boot unit was enabled: not complete (item 16).
                self.assertIs(record['completed'], False)
                self.assertIs(record['boot_unit_enabled'], label == 'autostart')


class HostTests(unittest.TestCase):
    """host_issue(), with a /proc of the test's own: PID 1 must be systemd, and this process in its network namespace."""

    NOT_HOST = ('Not in the network namespace of PID 1: the firewall and routing checks would not see the network '
                'systemd starts the proxy in. Run the installer in the distribution itself.')

    def proc(self, *, comm='systemd\n', same=True, readable=True):
        root = Path(tempfile.mkdtemp(prefix='xq-install-proc-'))
        self.addCleanup(shutil.rmtree, root, True)
        for pid in ('1', 'self'):
            (root / pid / 'ns').mkdir(parents=True)
        (root / '1' / 'comm').write_text(comm)
        (root / '1' / 'ns' / 'net').write_text('net:[4026531840]\n')
        if same:
            os.link(root / '1' / 'ns' / 'net', root / 'self' / 'ns' / 'net')      # one namespace: one inode
        else:
            (root / 'self' / 'ns' / 'net').write_text('net:[4026532412]\n')
        if not readable:
            (root / '1' / 'ns' / 'net').unlink()
        self.enterContext(mock.patch.object(I, 'PID1', root / '1'))
        self.enterContext(mock.patch.object(I, 'NETNS', root / 'self' / 'ns' / 'net'))

    def test_the_host_namespace_is_told_by_device_and_inode(self):
        self.proc()
        self.assertIsNone(I.host_issue())
        self.proc(same=False)
        self.assertEqual(I.host_issue(), self.NOT_HOST)
        self.proc(readable=False)
        self.assertRegex(I.host_issue(), r'^Cannot compare this process with PID 1 \(\[Errno 2\] .*\)\.$')

    def test_pid_1_is_systemd_before_anything_else(self):
        self.proc(comm='init\n', same=False)
        self.assertEqual(I.host_issue(), 'PID 1 must be systemd. Configure WSL systemd and fully restart the '
                                         'distribution first.')

    def test_preflight_refuses_another_namespace_before_it_looks_at_anything_else(self):
        self.enterContext(mock.patch.object(I.os, 'geteuid', return_value=0))
        self.enterContext(mock.patch.object(I, 'target_account', return_value=(ACCOUNT, HOME)))
        self.enterContext(mock.patch.object(I.platform, 'release', return_value='6.18.58.1-microsoft-standard-WSL2'))
        past = AssertionError('preflight went past the host check')
        self.enterContext(mock.patch.object(I.shutil, 'which', side_effect=past))
        self.enterContext(mock.patch.object(I, 'command', side_effect=past))
        self.enterContext(mock.patch.object(I, 'read_sources', side_effect=past))
        self.proc(same=False)
        with self.assertRaisesRegex(RuntimeError, '^' + re.escape(self.NOT_HOST) + '$'):
            I.preflight()
        self.proc()
        with self.assertRaisesRegex(AssertionError, 'past the host check'):
            I.preflight()


class ReservedPriorityTests(unittest.TestCase):
    """A fresh installation needs every priority the controller reserves free, per family, as its ON judges it."""

    def test_each_family_is_checked_for_the_priorities_the_controller_reserves_there(self):
        scope = I.controller_scope(CONTROLLER.read_bytes())
        for family in ('-4', '-6'):
            # What the routing probe adds is what is reserved: no more, no less.
            self.assertEqual({priority for listed, priority, _ in scope['wanted_rules']({'uid': 0}) if listed == family},
                             set(scope['RESERVED'][family]), family)
        listed = [{'priority': 0, 'src': 'all', 'table': '255'}, {'priority': 32766, 'src': 'all', 'table': '254'}]
        v4 = 'Reserved policy routing priority is already in use (-4: {}; reserved: 18388–18395, 18400–18402).'
        v6 = 'Reserved policy routing priority is already in use (-6: {}; reserved: 18388–18392, 18402).'
        for family, priorities, said in (('-4', [], None), ('-6', [], None),
                                         ('-4', [18388], v4.format('18388')),
                                         ('-4', [18395, 18390, 18390], v4.format('18390, 18395')),
                                         ('-4', [18400, 18402], v4.format('18400, 18402')),
                                         ('-4', [18387, 18396, 18399, 18403], None),
                                         ('-6', [18392], v6.format('18392')),
                                         ('-6', [18388, 18402], v6.format('18388, 18402')),
                                         ('-6', [18393, 18400, 18401], None)):     # none of the controller's for IPv6
            with self.subTest(family=family, priorities=priorities):
                rules = listed + [{'priority': priority, 'src': 'all', 'fwmark': '0x1', 'table': '100'}
                                  for priority in priorities]
                self.assertEqual(I.reserved_issue(scope, family, rules), said)


class DirectoryTrustTests(unittest.TestCase):
    """Where install.py writes as root, only root, or below the home only the account, may change anything."""

    def test_directories_that_others_could_change_are_refused_before_any_write(self):
        def mode(logical, value):
            return lambda tree: tree.path(logical).chmod(value)

        def owned(logical, ids):
            return lambda tree: tree.owners.__setitem__(logical, ids)

        def linked(logical, target):
            def apply(tree):
                tree.path(target).mkdir(exist_ok=True)
                tree.path(logical).symlink_to(tree.path(target))
            return apply

        def made(logical, value=0o755):
            def apply(tree):
                tree.path(logical).mkdir()
                tree.path(logical).chmod(value)
            return apply

        cases = {
            # Every directory on the way, / itself among them.
            '/ world-writable': (mode('/', 0o777),
                                 'Unsafe system directory: / is writable by others than root (mode 0777); refused.'),
            '/ not root': (owned('/', (1000, 1000)), 'Unsafe system directory: / is not owned by root; refused.'),
            'controller directory group-writable': (mode('/usr/local/sbin', 0o2775),
                                                    'Unsafe system directory: /usr/local/sbin is writable by others than root (mode 2775); refused.'),
            'unit directory not root': (owned('/etc/systemd/system', (1000, 1000)),
                                        'Unsafe system directory: /etc/systemd/system is not owned by root; refused.'),
            'backups world-writable': (mode('/var/backups', 0o777),
                                       'Unsafe system directory: /var/backups is writable by others than root (mode 0777); refused.'),
            'backups missing': (lambda tree: tree.path('/var/backups').rmdir(), 'Missing system directory: /var/backups'),
            '/home world-writable': (mode('/home', 0o1777), 'Target home must be a normal directory owned by the target '
                                     'account, below directories only root can change: /home is writable by others than root'),
            'home of another account': (owned('/home/chris', (1001, 1001)), '/home/chris is not owned by chris; refused.'),
            'home writable by all': (mode('/home/chris', 0o757), '/home/chris is writable by other users (mode 0757)'),
            'home writable by another group': (lambda tree: (tree.path('/home/chris').chmod(0o770),
                                                             tree.owners.__setitem__('/home/chris', (1000, 27))),
                                               '/home/chris is writable by other users (mode 0770)'),
            '.config a link': (linked('/home/chris/.config', '/etc/sudoers.d/x'),
                               'User configuration directory is not an owned normal directory: /home/chris/.config '
                               '(/home/chris/.config is a symbolic link or not a directory; refused).'),
            '.config of root': (lambda tree: (made('/home/chris/.config')(tree),
                                              tree.owners.__setitem__('/home/chris/.config', (0, 0))),
                                '/home/chris/.config is not owned by chris; refused'),
            '.config writable by all': (made('/home/chris/.config', 0o777), '/home/chris/.config is writable by other users'),
            '.config/xq a link': (lambda tree: (made('/home/chris/.config')(tree),
                                                linked('/home/chris/.config/xq', '/etc/sudoers.d/y')(tree)),
                                  '/home/chris/.config/xq is a symbolic link or not a directory; refused'),
        }
        for label, (apply, said) in cases.items():
            with self.subTest(label):
                tree = Tree(self)
                apply(tree)
                before = tree.snapshot()
                self.assertIn(said, I.directory_issue(ACCOUNT, HOME) or '')
                self.assertEqual(tree.snapshot(), before)

    def test_directories_of_root_and_of_the_account_alone_are_accepted(self):
        tree = Tree(self)
        self.assertIsNone(I.directory_issue(ACCOUNT, HOME))
        tree.path('/home/chris').chmod(0o770)            # writable by the account's own group
        tree.path('/home/chris/.config').mkdir()
        tree.path('/home/chris/.config').chmod(0o2775)
        tree.owners['/home/chris/.config'] = (1000, 1000)
        tree.path('/usr/local/sbin').chmod(0o2755)       # a setgid directory that only root can write
        tree.owners['/usr/local/sbin'] = (0, 50)
        self.assertIsNone(I.directory_issue(ACCOUNT, HOME))

    def test_an_untrusted_home_stops_a_write_before_it_reaches_the_home(self):
        tree = Tree(self)
        tree.path('/home/chris').chmod(0o777)
        before = tree.snapshot()
        with self.assertRaisesRegex(RuntimeError, '/home/chris is writable by other users'):
            I.write_file(HOME / '.bashrc', b'x', 0o644, 1000, 1000, ACCOUNT)
        with self.assertRaisesRegex(RuntimeError, r'is not a plain absolute path'):
            I.open_dir('/home/chris/../../etc', ACCOUNT)
        self.assertEqual(tree.snapshot(), before)


if __name__ == '__main__':
    unittest.main(verbosity=2)
