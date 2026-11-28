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
import shutil
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
INSTALL = HERE.parent / 'install.py'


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
