#!/usr/bin/python3 -I
"""Upgrade an existing installation of the WSL-wide proxy, in place, to the files in this directory.

    sudo python3 -I upgrade.py --check               # read-only: prints the plan, changes nothing
    sudo python3 -I upgrade.py --list                # read-only: lists upgrade and initial-install backups
    sudo python3 -I upgrade.py --install             # back up, replace, verify; restores on failure
    sudo python3 -I upgrade.py --rollback /var/backups/xq-proxy-before-upgrade-...

A machine that already runs this scheme must not run install.py again. This script
replaces the four installed files instead:

    xq-proxyctl            /usr/local/sbin/xq-proxyctl                 0755 root:root
    xq-proxy.service       /etc/systemd/system/xq-proxy.service        0644 root:root
    xq-proxy-boot.service  /etc/systemd/system/xq-proxy-boot.service   0644 root:root
    proxy.bash             ~SUDO_USER/.config/xq/proxy.bash            0644 that user

Every installed file must be byte-identical to this directory's file or to a
released revision listed in RELEASES; anything else is a local modification and
is refused, and so is a source (install.py among them) that does not match
../../SHA256SUMS. Files are replaced only from a clean OFF, read without either
controller: no ON marker, no guard table, no rule at 18400-18402 (IPv6: 18402) and
none of this feature's at 18388-18395, an empty table 20260, the core unit not
running, no xq-tun, no connection in conntrack zone 20262. A new revision may
change the guard, the DNS entry port and the units; replaced while ON, the
kernel would keep the old rules and old DNS mappings would lead to the old
entry. What the new revision needs of this machine is checked before anything
is replaced, by install.py's own checks: a core unit that gives the core its
capabilities and runs the controller's prepare and attach as root, a DNS entry
port that is free and that only the core can bind, the tools its controller
runs by absolute path, a kernel that loads its guard (nft --check) and holds
its routing (in a throwaway network namespace), and no rule of anyone else at
a priority it reserves (18388-18395 are new; its ON would refuse over them).

--install backs up every file it replaces, and state.json, to a new 0700
directory below /var/backups with a manifest; replaces each file atomically;
reloads systemd only when it wrote a unit (systemd goes by the file's mtime, not
its bytes) or holds an older copy of one; then checks the installed files and
the core unit as systemd has loaded it (its capabilities, prepare and attach as
root), runs the new controller's status and checks the clean OFF again. It never
starts or stops a service and never runs on or off: the proxy stays OFF and the
network is not touched. Any failure puts the backup back, and so do Ctrl-C,
SIGHUP (the terminal closed) and SIGTERM; output that can no longer be shown
(| head, a closed terminal) stops nothing, and all of it is kept in the backup's
upgrade.log. An --install that ended without recording its result (killed, or
the machine stopped) leaves a manifest that still says backed-up: the next
--install finishes its verification and names that backup for --rollback.
--rollback restores such a backup, also only from a clean OFF. Ctrl-C, SIGHUP and
SIGTERM stop it only before its first change; from then on they are ignored and it
completes, its output kept in upgrade.log whether or not it can be shown. One ended
outright (killed, the machine stopped) leaves a manifest that says rolling-back; one
that could not put back every file or reload systemd says rollback-failed, and an
--install whose own restore could not says restore-failed. Until a --rollback of that
backup has put back the rest and checked every file and systemd, recording rolled-back,
--check and --install name it and replace nothing, whether or not files are to be
replaced; it does so even when every file is already back (a daemon-reload by hand, a
restart), and only then records the result. A backup whose files have since become
something else can no longer be rolled back and stands in no one's way; while one
that can is open, no other backup is rolled back. The controller's
lock is not taken: do not switch the proxy while this runs.

--root DIR puts DIR in front of every absolute path. It exists for
tests/test_upgrade.py, which also injects the command runner; without one, no
command is executed in that mode.
"""
import sys
sys.dont_write_bytecode = True

import argparse
import ast
from collections import namedtuple
import contextlib
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import signal
import stat
import subprocess
import syslog
import threading
import time

VERSION = '1.14.4'
CORE_USER = 'xq-proxy'
SERVICE = 'xq-proxy.service'
BOOT = 'xq-proxy-boot.service'
UNITS = (SERVICE, BOOT)
CONTROLLER = Path('/usr/local/sbin/xq-proxyctl')
UNIT_DIR = Path('/etc/systemd/system')
STATE = Path('/var/lib/xq-proxy')
ENABLED = STATE / 'enabled'
STATEFILE = STATE / 'state.json'
RUN_MARKER = Path('/run/xq-proxy-enabled')
RESOLV = Path('/etc/resolv.conf')
CORE = Path('/usr/bin/sing-box')
CONNTRACK = '/usr/sbin/conntrack'
BACKUPS = Path('/var/backups')
BACKUP_PREFIX = 'xq-proxy-before-upgrade-'
BACKUP_NAME = re.compile(re.escape(BACKUP_PREFIX) + r'\d{8}T\d{6}Z-[0-9a-f]{8}')
INSTALL_BACKUP_PREFIX = 'xq-proxy-before-install-'
# install.py names it with 8 hex digits; before 2026-11-28 it used tempfile.mkdtemp, whose 8 characters
# are lower-case letters, digits and '_' (the 2026-11-14 backup on the original machine is one).
INSTALL_BACKUP_NAME = re.compile(re.escape(INSTALL_BACKUP_PREFIX) + r'[0-9a-z_]{8}')
INSTALL_MANIFEST = 'installation.json'
MANIFEST = 'manifest.json'
FORMAT = 'xq-proxy-upgrade-backup/1'
MANIFEST_RESULTS = {
    'installed': '升级完成（可作为 --rollback 候选）',
    'rolled-back': '已回滚',
    'backed-up': '升级中断（已换上文件但未记录最终验证结果）',
    'rolling-back': '回滚中断（需先用 --rollback 补完）',
    'restored': '当次升级失败并已自动恢复原文件',
    'not-installed': '当次升级在替换文件前停止',
    'restore-failed': '当次升级失败且自动恢复未全部完成（需先用 --rollback 放回并核对）',
    'rollback-failed': '回滚未全部完成（需先用 --rollback 补完并核对）',
}
# What a change of the installed files left unfinished: some files may be the backup's copies and some
# what its upgrade installed, and systemd may hold other units than the disk. --check and --install
# refuse until a --rollback of that backup has checked every file and systemd (open_records()).
OPEN_RESULTS = ('rolling-back', 'rollback-failed', 'restore-failed')
TUN = 'xq-tun'
TABLE = '20260'
PRIORITIES = (18400, 18401, 18402)
# Those of them where every revision has its rules, per family: any rule there counts as this
# feature's. No revision has added an IPv6 rule at 18400 or 18401; one there is someone else's.
FAMILY_PRIORITIES = {'-4': PRIORITIES, '-6': PRIORITIES[2:]}
# The rules the 2026-11-28 revision added ahead of those, at priorities no earlier revision
# uses, all for what is sent from lo: TCP and UDP to port 53 (IPv4 into TABLE, IPv6 refused),
# then one private range each into main. Only in exactly that shape is a rule there this feature's.
DNS_RULES = {18388: ('udp', 'ipproto-17'), 18389: ('tcp', 'ipproto-6')}
LAN_RULES = {'-4': dict(zip(range(18390, 18396), ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16',
                                                   '224.0.0.0/4', '255.255.255.255/32'))),
             '-6': dict(zip(range(18390, 18393), ('fc00::/7', 'fe80::/10', 'ff00::/8')))}
DNS_ZONE = 20262
DNS_MARK = 0x02000000           # a DNS mapping of the zone
CORE_MARK = 0x04000000          # a connection the core began
# The DNS entry of this feature: 127.0.0.1:40, and 127.0.0.1:1053 before the entry moved.
DNS_ENTRIES = {('127.0.0.1', '40'), ('127.0.0.1', '1053')}
# The OFF of these controller releases deletes only the zone's DNS-marked mappings; the OFF
# of later revisions deletes the feature's other connections there as well (see zone_kind()).
MAPPINGS_ONLY_OFF = ('2026-11-14', '2026-11-15')
TUN_DNS = b'172.30.255.2'
LEGACY_DNS_HEADER = b'# Managed by xq-proxy'
SAFE_PATH = '/usr/sbin:/usr/bin:/sbin:/bin'
ENV = {'PATH': SAFE_PATH, 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
SCRIPT = Path(__file__).resolve()
SOURCE = SCRIPT.parent
NAMES = ('xq-proxyctl', SERVICE, BOOT, 'proxy.bash')
MODES = {'xq-proxyctl': 0o755, SERVICE: 0o644, BOOT: 0o644, 'proxy.bash': 0o644}
INSTALLER = 'install.py'        # not installed: its checks of a revision are run on the new one
UNIT_PROPERTIES = ('LoadState', 'ActiveState', 'SubState', 'UnitFileState',
                   'FragmentPath', 'DropInPaths', 'NeedDaemonReload', 'MainPID')
# What the core unit as systemd has loaded it must give, as install.py requires it after its
# daemon-reload and the new controller's ON (unit_fault(), which names only the DNS entry's
# capability) before its first change: the core's capabilities, as systemctl show names them,
# and the controller's prepare before the core and attach once it runs, as root (+), neither
# allowed to fail. Only the Ex property of a command shows its +.
CORE_CAPABILITIES = ('cap_net_admin', 'cap_net_raw', 'cap_net_bind_service')
CORE_HOOKS = (('ExecStartPre', 'prepare'), ('ExecStartPost', 'attach'))
LOADED_PROPERTIES = ('AmbientCapabilities', 'CapabilityBoundingSet', 'NeedDaemonReload',
                     *(key + 'Ex' for key, _ in CORE_HOOKS))
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FAILURES = (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError)

# Every released revision of the managed files, by sha256. A revision is added here
# when it is released, so that the next upgrade recognises it on disk; any other
# content found installed is a local modification and is never overwritten.
# Labels are release dates; two releases of one day (2026-12-09) are told apart as 修订 C and 修订 D.
RELEASES = {
    'xq-proxyctl': {
        '6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708': '2026-11-14',
        '73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3': '2026-11-15',
        '13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e': '2026-11-27',
        'a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78': '2026-11-28',
        '6b45c3c2b2e197204f036e877d95eeda73bff03b51b4c0b38b5481a201bbc4be': '2026-12-04',
        'a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882': '2026-12-05',
        '072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a': '2026-12-09 修订 C',
        '51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712': '2026-12-09 修订 D',
        'b326a0d8d087cba04af7036d57c6803bf348769b5a6889ce0c610928c29d968f': '2026-12-10 修订 E',
        '2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d': '2026-12-10 修订 F',
        '704305c42dcc35f472382e48a1581ebf8c4a578fd12e1f1722e30e4d187fd4f7': '2026-12-11 修订 G',
    },
    SERVICE: {
        'c1d5352ada541ee0eccfbe8381181e83c451b5f3cf44c3788ceb0573ce412a37': '2026-11-14、2026-11-15',
        'bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0': '2026-11-27',
        '0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6': '2026-11-28',
        'a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb': '2026-12-04、2026-12-05、2026-12-09 修订 C',
        'db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab':
            '2026-12-09 修订 D、2026-12-10 修订 E、2026-12-10 修订 F、2026-12-11 修订 G',
    },
    BOOT: {
        '5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4':
            '2026-11-14、2026-11-15、2026-11-27、2026-11-28、2026-12-04、2026-12-05、2026-12-09 修订 C、'
            '2026-12-09 修订 D、2026-12-10 修订 E、2026-12-10 修订 F、2026-12-11 修订 G',
    },
    'proxy.bash': {
        '7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799': '2026-11-14、2026-11-15、2026-11-27',
        'b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c': '2026-11-28',
        'd20218c94525aa320e822678f245ca1b3263cbcaff07caff9b8c870e3a191305': '2026-12-04',
        '1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0':
            '2026-12-05、2026-12-09 修订 C、2026-12-09 修订 D、2026-12-10 修订 E、2026-12-10 修订 F、2026-12-11 修订 G',
    },
}

NEED_ROOT = ('需要 root：请在安装本方案的普通账号下用 sudo 运行，例如\n'
             f'  sudo python3 -I {SCRIPT} --check\n'
             '（--root 只用于离线测试。）')
NOT_HOST = '当前不在宿主（PID 1）的网络命名空间中：这里看到的开关、规则和路由不代表宿主；拒绝'

Found = namedtuple('Found', 'data mode uid gid')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def short(data):
    return digest(data)[:12] + '…'


def utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


class System:
    """The machine as the upgrade sees it: paths, commands, accounts and owners.

    tests/test_upgrade.py uses --root and replaces run() (the command runner),
    account(), owner(), chown(), host_issues() and event(); to test host_issues()
    itself it gives another `proc` and kernel_release(). With --root and no
    runner every command is refused, so that mode cannot act on the real host.
    """

    def __init__(self, root=None, runner=None, source=SOURCE, proc=Path('/proc')):
        self.root = Path(os.path.abspath(root)) if root is not None else None
        self.runner = runner
        self.source = Path(source)
        self.proc = Path(proc)

    def path(self, logical):
        logical = Path(logical)
        return logical if self.root is None else self.root.joinpath(*logical.parts[1:])

    def run(self, args, *, data=None, timeout=60):
        args = [str(item) for item in args]
        if self.runner is not None:
            return self.runner(args, data=data, timeout=timeout)
        if self.root is not None:
            raise RuntimeError('--root 只用于离线测试，命令必须由测试注入的执行器应答；未执行：' + ' '.join(args))
        program = args[0] if args[0].startswith('/') else shutil.which(args[0], path=SAFE_PATH)
        if not program:
            raise RuntimeError(f'缺少命令：{args[0]}')
        stdin = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
        try:
            return subprocess.run([program, *args[1:]], **stdin, capture_output=True, encoding='utf-8',
                                  errors='replace', timeout=timeout, env=dict(ENV), cwd='/', close_fds=True)
        except subprocess.TimeoutExpired:
            raise RuntimeError(' '.join(args) + f'：{timeout} 秒内没有结束') from None
        except OSError as exc:
            raise RuntimeError(' '.join(args) + f'：无法执行（{exc.strerror}）') from None

    def euid(self):
        return os.geteuid()

    def account(self, name):
        return pwd.getpwnam(name)

    def root_ids(self):
        """The owner that stands for root:root; under --root, the owner of that directory."""
        if self.root is None:
            return 0, 0
        info = os.stat(self.root)
        return info.st_uid, info.st_gid

    def owner(self, info, where):
        return info.st_uid, info.st_gid

    def chown(self, fd, uid, gid, where):
        os.fchown(fd, uid, gid)

    def families(self):
        """The address families that can hold this feature's rules and routes. A kernel booted
        with ipv6.disable=1 has no IPv6 rules or routes, and ip cannot list them."""
        return ('-4', '-6') if Path('/proc/sys/net/ipv6').is_dir() else ('-4',)

    def kernel_release(self):
        return platform.release()

    def host_issues(self):
        """Why this process does not see the host it would change: WSL2, systemd, the host network.
        Two processes share a network namespace when their ns/net has the same device and inode."""
        if self.root is not None:
            return []
        issues = []
        release = self.kernel_release()
        if 'microsoft' not in release.lower() or 'wsl2' not in release.lower():
            issues.append(f'本工具只用于 WSL2 上的本方案（当前内核 {release}）')
        try:
            if (self.proc / '1' / 'comm').read_text().strip() != 'systemd':
                issues.append('PID 1 不是 systemd；本方案的单元需要 WSL 的 systemd')
            here, host = os.stat(self.proc / 'self' / 'ns' / 'net'), os.stat(self.proc / '1' / 'ns' / 'net')
            if (here.st_dev, here.st_ino) != (host.st_dev, host.st_ino):
                issues.append(NOT_HOST)
        except OSError as exc:
            issues.append(f'无法核对 PID 1 和网络命名空间：{exc}')
        return issues

    def event(self, message, priority=syslog.LOG_INFO):
        """Record a change in the journal; never in --root mode."""
        if self.root is not None:
            return
        try:
            syslog.openlog('xq-proxy-upgrade', syslog.LOG_PID, syslog.LOG_DAEMON)
            syslog.syslog(priority, message.replace('\n', ' | ')[:1200])
        except OSError:
            pass


class Output:
    """Everything said, also kept for the backup's upgrade.log. Saying never fails: output
    that can no longer be shown (a closed pipe, a hung-up terminal) loses the screen, never
    the upgrade, its restore or its log."""

    def __init__(self):
        self.lines = []
        self.lost = False

    def say(self, text=''):
        self.lines.append(text)
        if not self.lost:
            self.lost = not shown(text, sys.stdout)


def shown(text, stream):
    """Print `text`; False when the stream can no longer take it. The stream's descriptor then
    goes to /dev/null, so that nothing fails on it later, the flush at exit included."""
    try:
        print(text, file=stream, flush=True)
        return True
    except (OSError, ValueError):           # EPIPE, EIO, an encoding the terminal lacks, a closed file
        with contextlib.suppress(OSError, ValueError, AttributeError):
            null = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(null, stream.fileno())
            finally:
                os.close(null)
        return False


class Stopped(KeyboardInterrupt):
    """SIGHUP or SIGTERM during --install: handled as Ctrl-C is, by putting the backup back."""


class Interruptions:
    """While files are replaced and verified, Ctrl-C, SIGHUP (the terminal closed) and SIGTERM
    stop that work as a failure does, so that the backup is put back. Once putting it back has
    begun, or the work is done, any further one is ignored, by the commands the restore runs
    as well (an ignored signal stays ignored across exec): nothing interrupts a restore."""

    SIGNALS = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)

    def __init__(self):
        self.armed, self.saved = True, {}

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            for number in self.SIGNALS:
                self.saved[number] = signal.signal(number, self.handle)
        return self

    def __exit__(self, *exc):
        for number, handler in self.saved.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
        return False

    def handle(self, number, frame):
        if self.armed:
            self.armed = False
            if number == signal.SIGINT:
                raise KeyboardInterrupt
            raise Stopped(f'收到 {signal.Signals(number).name}')

    def disarm(self):
        self.armed = False
        for number in self.saved:
            signal.signal(number, signal.SIG_IGN)


# ---- files: reached without symbolic links, writable only by whom they should be

def unsafe(system, info, where, account=None):
    """Why `info` is controlled by someone other than root (or, under its home, the account); else ''."""
    uid, gid = system.owner(info, where)
    mode = stat.S_IMODE(info.st_mode)
    if account is None:
        if uid != system.root_ids()[0]:
            return f'{where} 不属于 root'
        if mode & 0o022:
            return f'{where} 可被 root 以外的用户写入（权限 {mode:04o}）'
        return ''
    if uid != account.pw_uid:
        return f'{where} 不属于 {account.pw_name}'
    if mode & 0o002 or (mode & 0o020 and gid != account.pw_gid):
        return f'{where} 可被其他用户写入（权限 {mode:04o}）'
    return ''


def open_dir(system, logical, account=None):
    """A descriptor of directory `logical`, reached without following a symbolic link.

    Each component must be a directory that only root can change or, from the
    account's home downwards, only that account. FileNotFoundError when one is
    missing; RuntimeError when one cannot be trusted.
    """
    home = Path(account.pw_dir) if account is not None else None
    fd = os.open(system.path('/'), DIRECTORY)
    try:
        where = Path('/')
        for part in ('', *Path(logical).parts[1:]):
            if part:
                where = where / part
                try:
                    child = os.open(part, DIRECTORY, dir_fd=fd)
                except FileNotFoundError:
                    raise
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise RuntimeError(f'{where} 是符号链接或不是目录；拒绝') from None
                    raise RuntimeError(f'无法打开 {where}：{exc.strerror}') from None
                os.close(fd)
                fd = child
            below_home = home is not None and (where == home or home in where.parents)
            problem = unsafe(system, os.fstat(fd), where, account if below_home else None)
            if problem:
                raise RuntimeError(problem + '；拒绝')
        return fd
    except BaseException:
        os.close(fd)
        raise


def inspect(system, logical, account=None, *, content=True):
    """The regular file at `logical` as Found, or None when it does not exist."""
    logical = Path(logical)
    try:
        directory = open_dir(system, logical.parent, account)
    except FileNotFoundError:
        return None
    try:
        try:
            fd = os.open(logical.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RuntimeError(f'{logical} 是符号链接；拒绝') from None
            raise RuntimeError(f'无法读取 {logical}：{exc.strerror}') from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError(f'{logical} 不是普通文件；拒绝')
            chunks = []
            while content and (chunk := os.read(fd, 1 << 20)):
                chunks.append(chunk)
            return Found(b''.join(chunks), stat.S_IMODE(info.st_mode), *system.owner(info, logical))
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def write_file(system, logical, data, mode, uid, gid, account=None):
    """Replace `logical` atomically: a new file in the same directory, written and flushed
    with its final owner and mode, renamed over the old name, then the directory flushed."""
    logical = Path(logical)
    directory = open_dir(system, logical.parent, account)
    try:
        temp = f'.{logical.name}.upgrade-{secrets.token_hex(6)}'
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                     dir_fd=directory)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                system.chown(fd, uid, gid, logical)
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp, logical.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=directory)
            raise
        os.fsync(directory)
    finally:
        os.close(directory)


def present(system, logical):
    try:
        os.lstat(system.path(logical))
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise RuntimeError(f'无法检查 {logical}：{exc.strerror}') from None


# ---- what is installed, and what this directory would install

class Entry:
    """One managed file: where it goes, what it must become, and what is there now."""

    def __init__(self, name, path, new, uid, gid, account=None):
        self.name, self.path, self.new = name, Path(path), new
        self.mode, self.uid, self.gid = MODES[name], uid, gid
        self.account = account          # owner of the home that holds the file, else None
        self.found = None
        self.state = 'absent'           # current | metadata | release | unknown | untrusted | absent
        self.installed = None           # rollback: sha256 the upgrade installed

    @property
    def replace(self):
        return self.state in ('release', 'metadata')

    def wanted(self, found):
        return found is not None and (found.data, found.mode, found.uid, found.gid) == (
            self.new, self.mode, self.uid, self.gid)


class Plan:
    def __init__(self, source):
        self.source = source
        self.sources = {}
        self.account = None
        self.entries = []
        self.core = ''
        self.core_uid = None
        self.units = {}
        self.reload = False             # systemd holds an older copy of a unit than the disk
        self.problems = []              # refusals whatever the switch says
        self.residue = []               # what a clean OFF must not have
        self.backups = ''               # why no backup could be made, which matters only for a change
        self.on = False
        self.state = None
        self.installer = None           # install.py of the source directory, run for its checks
        self.sums = False               # every source is the reviewed one of SHA256SUMS
        self.revision = []              # what the new revision needs of this machine and does not find
        self.pending = []               # unfinished --install of this revision: (backup, manifest, entries)
        self.records = []               # backups of OPEN_RESULTS: (backup, manifest, files changed since)

    @property
    def changes(self):
        return [entry for entry in self.entries if entry.replace]

    @property
    def units_changed(self):
        return [entry.name for entry in self.changes if entry.name in UNITS and entry.found.data != entry.new]

    @property
    def units_written(self):
        """The units to be written, for their content or for their mode or owner alone. systemd 255
        sets NeedDaemonReload by the file's mtime, not its bytes: each of them is to be reloaded."""
        return [entry.name for entry in self.changes if entry.name in UNITS]

    @property
    def needed(self):
        return bool(self.changes) or self.reload or bool(self.pending)

    def blockers(self):
        """The problems, what stands in the way only because files are to be replaced, and an unfinished
        change of the files, which stands in the way whether or not any is to be replaced."""
        return (self.problems + ([self.backups] if self.changes and self.backups else [])
                + (self.revision if self.changes else []) + self.unfinished_records())

    def unfinished_records(self):
        """A --rollback that ended (rolling-back) or failed (rollback-failed), or an --install whose own
        restore failed (restore-failed), may have left some files as its backup has them and some as the
        upgrade installed them, and systemd holding other units than the disk. An upgrade over that would
        back up a mixture, undoing it would take both backups in the right order, and the files of a
        restore-failed upgrade never passed its verification, even when they are all this directory's:
        that backup's --rollback is finished first. One whose files have since become something else
        can no longer be rolled back, and stands in no one's way (describe() names it). Newest first."""
        found = []
        for backup, manifest, changed in reversed(self.records):
            if changed:
                continue
            command = f'sudo python3 -I {SCRIPT} --rollback {backup}'
            result = manifest.get('result')
            if result == 'rolling-back':
                found.append(f'{backup} 的回滚（{manifest.get("rollback_started", "?")} 开始）没有完成：已安装的文件可能一部分'
                             f'已放回、一部分仍是升级换上的版本。先补完回滚：{command}，再重新检查和升级')
            elif result == 'rollback-failed':
                found.append(f'{backup} 的回滚（{manifest.get("rolled_back", "?")} 结束）没有全部完成：已安装的文件可能一部分'
                             '已放回、一部分仍是升级换上的版本，systemd 也可能仍是之前载入的单元。排除原因后先补完回滚：'
                             f'{command}（逐个核对文件和 systemd，全部通过才记下 rolled-back），再重新检查和升级')
            else:
                found.append(f'{backup} 的升级（{manifest.get("created", "?")} 开始）失败，自动恢复没有全部完成：已安装的文件'
                             '可能一部分已放回、一部分仍是那次升级换上、没有通过验证的版本，systemd 也可能仍是之前载入的单元。'
                             f'排除原因后先补完恢复：{command}（逐个核对文件和 systemd，全部通过才记下 rolled-back），'
                             '再重新检查和升级')
        return found

    def refused(self):
        return bool(self.blockers()) or (self.needed and bool(self.residue))


def read_sources(system, source):
    """The four files this directory installs, with the checks install.py makes on them."""
    result = {}
    for name in NAMES:
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f'缺少源文件或源文件是符号链接：{path}')
        result[name] = path.read_bytes()
    try:
        ast.parse(result['xq-proxyctl'].decode(), filename='xq-proxyctl')
        text = result['proxy.bash'].decode()
        boot = result[BOOT].decode()
        core = result[SERVICE].decode()
    except (SyntaxError, ValueError) as exc:
        raise RuntimeError(f'源文件无法解析：{exc}') from None
    checked = system.run(['bash', '-n'], data=text)
    if checked.returncode:
        raise RuntimeError('源 proxy.bash 没有通过 bash -n：' + checked.stderr.strip())
    if (not re.search(r'^ExecStart=.*/usr/local/sbin/xq-proxyctl boot-off\s*$', boot, re.M)
            or 'ConditionPathExists=' in boot or re.search(r'^Restart=', boot, re.M)):
        raise RuntimeError('源 xq-proxy-boot.service 不是每次启动都无条件恢复 OFF 的版本')
    # The new controller attaches routes only to a core start that its prepare recorded.
    for key, action in CORE_HOOKS:
        if [value.strip() for value in re.findall(rf'^{key}=(.*)$', core, re.M)] != [f'+{CONTROLLER} {action}']:
            raise RuntimeError(f'源 {SERVICE} 不是以 root 执行 prepare 和 attach 的版本'
                               f'（{key}= 应只设一次，为 +{CONTROLLER} {action}）')
    return result


def read_installer(source):
    """install.py of this directory. It is not installed; its checks of a fresh installation
    are run on the new revision before anything is replaced (revision_issues())."""
    path = source / INSTALLER
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f'缺少源文件或源文件是符号链接：{path}')
    data = path.read_bytes()
    try:
        ast.parse(data.decode(), filename=INSTALLER)
    except (SyntaxError, ValueError) as exc:
        raise RuntimeError(f'源文件无法解析：{exc}') from None
    return data


def check_sums(source, sources):
    """The sources must be the reviewed ones listed in WSL_TUN/SHA256SUMS."""
    sums = source.parent.parent / 'SHA256SUMS'
    prefix = f'{source.parent.name}/{source.name}/'
    try:
        text = sums.read_text()
    except OSError as exc:
        raise RuntimeError(f'无法读取 {sums}（{exc.strerror}），不能确认源文件是已审阅的版本') from None
    listed = {}
    for line in text.splitlines():
        match = re.fullmatch(r'([0-9a-f]{64}) [ *](.+)', line.strip())
        if match:
            listed[match.group(2)] = match.group(1)
    wrong = [name for name in sources if listed.get(prefix + name) != digest(sources[name])]
    if wrong:
        raise RuntimeError(f'源文件与 {sums} 不一致：' + '、'.join(wrong)
                           + f'。请在 {sums.parent} 执行 sha256sum -c SHA256SUMS，确认是已审阅的版本')


def target_account(system, name):
    name = name or os.environ.get('SUDO_USER')
    if (not name or name == 'root') and system.root is not None and system.euid() != 0:
        name = pwd.getpwuid(os.getuid()).pw_name
    if not name or name == 'root':
        raise RuntimeError('请在安装本方案的普通账号下用 sudo 运行（需要 SUDO_USER），或用 --user 指定 proxy.bash 所属账号')
    try:
        account = system.account(name)
    except KeyError:
        raise RuntimeError(f'账号 {name} 不存在') from None
    if account.pw_uid == 0 or not account.pw_dir.startswith('/'):
        raise RuntimeError(f'{name} 必须是有绝对路径主目录的普通账号')
    return account


def destination(name, account):
    if name == 'proxy.bash':
        return Path(account.pw_dir) / '.config/xq/proxy.bash'
    return CONTROLLER if name == 'xq-proxyctl' else UNIT_DIR / name


def metadata_problem(where, mode, uid, gid, account, root_uid):
    """Why a managed file with this mode and owner cannot be trusted, or ''.

    The one test of both ends, so that what --install accepts and backs up is exactly what
    --rollback puts back: a file of root is owned by root, of any group, and writable by
    root alone; proxy.bash is owned by the account and writable by its primary group at
    most; neither has a setuid, setgid or sticky bit.
    """
    if mode & ~0o777:
        return f'{where} 有 setuid、setgid 或 sticky 位（权限 {mode:04o}）'
    if account is not None:
        if uid != account.pw_uid:
            return f'{where} 不属于 {account.pw_name}'
        if mode & 0o002 or (mode & 0o020 and gid != account.pw_gid):
            return f'{where} 可被其他用户写入（权限 {mode:04o}）'
        return ''
    if uid != root_uid:
        return f'{where} 不属于 root'
    if mode & 0o022:
        return f'{where} 可被 root 以外的用户写入（权限 {mode:04o}）'
    return ''


def classify(system, entry, source):
    """Sets entry.found and entry.state; returns the refusal for this file, or ''."""
    entry.state = 'untrusted'           # until the file has been read and judged
    entry.found = found = inspect(system, entry.path, entry.account)
    if found is None:
        entry.state = 'absent'
        return f'没有找到已安装的 {entry.path}；本工具只升级现有安装，首次安装请用 install.py'
    problem = metadata_problem(entry.path, found.mode, found.uid, found.gid, entry.account, system.root_ids()[0])
    if problem:
        return problem + '；不能确认它没有被改动过，拒绝覆盖'
    if found.data == entry.new:
        entry.state = 'current' if entry.wanted(found) else 'metadata'
    elif digest(found.data) in RELEASES[entry.name]:
        entry.state = 'release'
    else:
        entry.state = 'unknown'
        return (f'{entry.path}（sha256 {short(found.data)}）既不是本目录的版本，也不是已发布的版本，视为本地修改；'
                f'拒绝覆盖。请先人工核对：diff -u {entry.path} {source / entry.name}')
    return ''


def check_core(system, plan):
    found = inspect(system, CORE, content=False)
    if found is None:
        raise RuntimeError(f'缺少 {CORE}；请先按指南安装官方 sing-box {VERSION} 包')
    if found.uid != system.root_ids()[0] or found.mode & 0o022 or not found.mode & 0o100:
        raise RuntimeError(f'{CORE} 的属主或权限异常（{found.mode:04o}）')
    shown = system.run([CORE, 'version'])
    lines = shown.stdout.splitlines()
    if (shown.returncode or not lines or lines[0].strip() != f'sing-box version {VERSION}'
            or 'with_gvisor' not in shown.stdout):
        raise RuntimeError(f'{CORE} 不是验证过的官方 sing-box {VERSION}（含 with_gvisor）：'
                           + (lines[0].strip() if lines else shown.stderr.strip() or f'exit {shown.returncode}'))
    plan.core = lines[0].strip()


def check_core_user(system, plan):
    try:
        account = system.account(CORE_USER)
    except KeyError:
        raise RuntimeError(f'专用账号 {CORE_USER} 不存在；这台机器不是本方案的现有安装') from None
    if account.pw_uid == 0:
        raise RuntimeError(f'专用账号 {CORE_USER} 的 UID 是 0')
    plan.core_uid = account.pw_uid


def unit_properties(system, unit):
    shown = system.run(['systemctl', 'show', unit, '--property=' + ','.join(UNIT_PROPERTIES)])
    if shown.returncode:
        raise RuntimeError(f'无法读取 {unit} 的 systemd 状态：' + (shown.stderr.strip() or f'exit {shown.returncode}'))
    values = dict(line.split('=', 1) for line in shown.stdout.splitlines() if '=' in line)
    missing = [key for key in UNIT_PROPERTIES if key not in values]
    if missing:
        raise RuntimeError(f'systemctl show {unit} 缺少属性：' + ', '.join(missing))
    return values


def unit_issues(system):
    """The units as systemd has loaded them. Returns (issues, properties of each unit)."""
    issues, shown = [], {}
    for unit in UNITS:
        values = shown[unit] = unit_properties(system, unit)
        if values['LoadState'] != 'loaded':
            issues.append(f'systemd 没有正常加载 {unit}（LoadState={values["LoadState"]}）')
        elif values['FragmentPath'] != str(UNIT_DIR / unit):
            issues.append(f'systemd 加载的 {unit} 来自 {values["FragmentPath"] or "（无）"}，不是 {UNIT_DIR / unit}；拒绝')
        if values['DropInPaths'].strip():
            issues.append(f'{unit} 有 drop-in 覆盖（{values["DropInPaths"].strip()}）；拒绝在未知的覆盖之上升级')
    if shown[BOOT]['UnitFileState'] != 'enabled':
        issues.append(f'{BOOT} 没有启用（UnitFileState={shown[BOOT]["UnitFileState"]}）；'
                      '每次启动恢复 OFF 依赖它，本工具不改启用状态')
    if shown[SERVICE]['UnitFileState'] not in ('disabled', 'static'):
        issues.append(f'{SERVICE} 被设为自动启动（UnitFileState={shown[SERVICE]["UnitFileState"]}），与默认 OFF 不符')
    return issues, shown


def privileged_hook(value, action):
    """Whether one command of an Exec*Ex property, as systemctl show prints it ('{ path=… ;
    argv[]=… ; flags=… ; …}'), is the controller's action, run as root (+), its failure the start's."""
    match = re.match(r'\{ path=(\S*) ; argv\[\]=(.*?) ; flags=(.*?) ; ', value)
    if not match:
        return False
    flags = match.group(3).split()
    return (match.group(1) == str(CONTROLLER) and match.group(2) == f'{CONTROLLER} {action}'
            and 'privileged' in flags and 'ignore-failure' not in flags)


def loaded_core_issues(system):
    """What keeps the new controller's ON from starting the core under the core unit as systemd
    holds it now, read through system.run as that ON reads it (LOADED_PROPERTIES), with every
    capability of the core, as install.py requires them."""
    shown = system.run(['systemctl', 'show', SERVICE, '--property=' + ','.join(LOADED_PROPERTIES)])
    if shown.returncode:
        return [f'无法读取 systemd 加载的 {SERVICE} 的单元设置：' + failed(shown)]
    # systemctl show prints a property once per command it holds, and one without any not at all.
    values = {}
    for line in shown.stdout.splitlines():
        name, separator, value = line.partition('=')
        if separator:
            values.setdefault(name, []).append(value)
    issues = []
    for name in ('AmbientCapabilities', 'CapabilityBoundingSet'):
        missing = [cap.upper() for cap in CORE_CAPABILITIES if cap not in ' '.join(values.get(name, [])).split()]
        if missing:
            issues.append(f'{name} 缺少 ' + ' '.join(missing))
    for key, action in CORE_HOOKS:
        if not any(privileged_hook(value, action) for value in values.get(key + 'Ex', [])):
            issues.append(f'没有以特权（+）执行的 {key}=+{CONTROLLER} {action}')
    reload = values.get('NeedDaemonReload', ['未知'])[-1]
    if reload != 'no':
        issues.append(f'单元文件已改动、尚未重新载入（NeedDaemonReload={reload}）')
    return issues


def read_state(system):
    """state.json as (dict, Found), or (None, None) when there is none."""
    found = inspect(system, STATEFILE)
    if found is None:
        return None, None
    try:
        state = json.loads(found.data)
    except ValueError:
        raise RuntimeError(f'{STATEFILE} 不是有效的 JSON') from None
    if not isinstance(state, dict):
        raise RuntimeError(f'{STATEFILE} 不是 JSON 对象')
    return state, found


def json_list(system, args, what):
    shown = system.run(args)
    if shown.returncode:
        raise RuntimeError(f'无法读取{what}：' + (shown.stderr.strip() or f'exit {shown.returncode}'))
    try:
        value = json.loads(shown.stdout or '[]')
    except ValueError:
        raise RuntimeError(f'无法解析{what}') from None
    if not isinstance(value, list):
        raise RuntimeError(f'无法解析{what}')
    return [item for item in value if isinstance(item, dict)]


class Lasting(str):
    """A residue item that `xq-proxyctl off` may not remove; `kind` says which:
    'leftover' (this feature's, without the DNS mark) or 'foreign' (not this feature's)."""

    def __new__(cls, text, kind):
        item = super().__new__(cls, text)
        item.kind = kind
        return item


def zone_kind(line):
    """What one connection that `conntrack -L --zone 20262` lists is.

    The rule of the controller's own_flow(), read the same way (one tuple from each src= on):
    a connection is this feature's when it carries the DNS mark or the core's connection mark;
    when either of its tuples has a DNS entry, old or new, as its source or destination (a
    late answer of the core, a query sent to the entry itself); or when its original tuple is
    TCP or UDP to port 53: the guard's only other rule that sets the zone (th dport 53) puts
    those there, and its block-only form marks none of them.

    'mapping': it has the DNS mark; the OFF of every controller deletes it. 'leftover': this
    feature's otherwise; only the OFF of the revisions after 2026-11-15 deletes those.
    'foreign': anything else.
    """
    fields = line.split()
    protocol, mark, tuples = (fields[0] if fields else ''), 0, []
    for field in fields[1:]:
        key, _, value = field.partition('=')
        if key == 'src':
            tuples.append({})
        if key in ('src', 'dst', 'sport', 'dport') and tuples:
            tuples[-1].setdefault(key, value)
        elif key == 'mark':
            with contextlib.suppress(ValueError):
                mark = int(value, 0)
    if mark & DNS_MARK:
        return 'mapping'
    entry = any((found.get('src'), found.get('sport')) in DNS_ENTRIES
                or (found.get('dst'), found.get('dport')) in DNS_ENTRIES for found in tuples)
    query = protocol in ('tcp', 'udp') and bool(tuples) and tuples[0].get('dport') == '53'
    if mark & CORE_MARK or entry or query:
        return 'leftover'
    return 'foreign'


def own_rule(rule, family):
    """Whether a rule at a priority of DNS_RULES or LAN_RULES is this feature's, as ip -j lists it,
    with -N or without (main as 254, the transport as ipproto-17, unreachable as 7): the shape the
    2026-11-28 controller adds there, and nothing more. A destination of host length
    (255.255.255.255) is listed without its length."""
    priority, table = rule.get('priority'), str(rule.get('table'))
    extra = set(rule) - {'priority', 'src', 'table'}
    if rule.get('src', 'all') != 'all' or rule.get('iif') != 'lo':
        return False
    if priority in DNS_RULES:
        if rule.get('ipproto') not in DNS_RULES[priority] or str(rule.get('dport')) != '53':
            return False
        if family == '-4':
            return extra == {'iif', 'ipproto', 'dport'} and table == TABLE
        return (extra == {'iif', 'ipproto', 'dport', 'action'} and 'table' not in rule
                and str(rule.get('action')) in ('7', 'unreachable'))
    network = LAN_RULES[family].get(priority)
    if network is None or not {'iif', 'dst'} <= extra <= {'iif', 'dst', 'dstlen'} or table not in ('main', '254'):
        return False
    try:
        listed = ipaddress.ip_network(f"{rule['dst']}/{rule.get('dstlen', 32 if family == '-4' else 128)}")
    except ValueError:
        return False
    return listed == ipaddress.ip_network(network)


def spans(priorities):
    """Priorities as the messages spell them: in order, each run of consecutive ones as first–last."""
    runs = []
    for priority in sorted(priorities):
        if runs and priority == runs[-1][1] + 1:
            runs[-1][1] = priority
        else:
            runs.append([priority, priority])
    return [f'{first}–{last}' if first != last else str(first) for first, last in runs]


def kernel_residue(system):
    """This feature's kernel objects, listed without either controller. Unreadable is not clean."""
    issues = []

    def guard():
        shown = system.run(['nft', '-j', 'list', 'tables'])
        if shown.returncode:
            raise RuntimeError('无法列出 nft 表：' + (shown.stderr.strip() or f'exit {shown.returncode}'))
        try:
            tables = [item.get('table') for item in json.loads(shown.stdout)['nftables'] if isinstance(item, dict)]
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('无法解析 nft 表的列表') from None
        if any(isinstance(table, dict) and (table.get('family'), table.get('name')) == ('inet', 'xq_proxy')
               for table in tables):
            issues.append('内核中仍有防直连规则表 inet xq_proxy')

    def routing(family, label):
        rules = json_list(system, ['ip', '-j', family, 'rule', 'show'], f' {label} 策略路由规则')
        # Any rule at 18400-18402 (IPv6: 18402); at a priority only the 2026-11-28 revision uses, its
        # own rules alone: anyone else's there is what that revision needs free (revision_issues()).
        used = sorted({rule.get('priority') for rule in rules
                       if rule.get('priority') in FAMILY_PRIORITIES[family] or own_rule(rule, family)})
        if used:
            issues.append(f'仍有 {label} 策略路由规则 ' + '、'.join(map(str, used)))
        # Every table, numerically, filtered by number: asking for TABLE alone fails until
        # its first route exists, and only the wording of that error tells it from a failure.
        dump = json_list(system, ['ip', '-N', '-j', family, 'route', 'show', 'table', 'all'], f' {label} 路由')
        routes = [route for route in dump if str(route.get('table')) == TABLE]
        if routes:
            issues.append(f'路由表 {TABLE} 仍有 {label} 路由：' + '；'.join(map(route_text, routes[:3])))

    def link():
        if any(item.get('ifname') == TUN for item in json_list(system, ['ip', '-j', 'link', 'show'], '网络接口')):
            issues.append(f'TUN 接口 {TUN} 仍存在')

    def mappings():
        shown = system.run([CONNTRACK, '-L', '-f', 'ipv4', '--zone', str(DNS_ZONE)])
        if shown.returncode:
            raise RuntimeError(f'无法列出 conntrack zone {DNS_ZONE}：'
                               + (shown.stderr.strip() or f'exit {shown.returncode}'))
        kinds = [zone_kind(line) for line in shown.stdout.splitlines() if line.strip()]
        if kinds.count('mapping'):
            issues.append(f'conntrack zone {DNS_ZONE} 仍有 {kinds.count("mapping")} 条本功能的 DNS 映射')
        if kinds.count('leftover'):
            issues.append(Lasting(f'conntrack zone {DNS_ZONE} 仍有 {kinds.count("leftover")} 条本功能留下、'
                                  '但没有 DNS 标记的连接（涉及 DNS 入口 127.0.0.1:40 或 127.0.0.1:1053、'
                                  f'带核心连接标记 {CORE_MARK:#010x}，或是发往 53 端口的 TCP/UDP）', 'leftover'))
        if kinds.count('foreign'):
            issues.append(Lasting(f'conntrack zone {DNS_ZONE} 有 {kinds.count("foreign")} 条不属于本功能的连接'
                                  '（没有本功能的标记，不涉及它的 DNS 入口，也不是发往 53 端口的 TCP/UDP）', 'foreign'))

    checks = [guard] + [lambda family=family: routing(family, 'IPv4' if family == '-4' else 'IPv6')
                        for family in system.families()] + [link, mappings]
    for check in checks:
        try:
            check()
        except RuntimeError as exc:
            issues.append(str(exc))
    return issues


ROUTE_TYPES = {'0': 'unspec', '1': 'unicast', '2': 'local', '3': 'broadcast', '4': 'anycast', '5': 'multicast',
               '6': 'blackhole', '7': 'unreachable', '8': 'prohibit', '9': 'throw', '10': 'nat'}


def route_text(route):
    """A route of `ip -N -j route show` as ip would print it, roughly."""
    kind = ROUTE_TYPES.get(str(route.get('type', '1')), str(route.get('type')))
    words = ([] if kind == 'unicast' else [kind]) + [str(route.get('dst', '?'))]
    for key in ('dev', 'metric'):
        if route.get(key) is not None:
            words += [key, str(route[key])]
    return ' '.join(words)


def legacy_resolver(system):
    """The resolver that the controller before 2026-11-14 wrote while ON."""
    try:
        data = system.path(RESOLV).read_bytes()
    except OSError:
        return False
    servers = [fields[1] for fields in (line.split(b'#', 1)[0].split() for line in data.splitlines())
               if len(fields) >= 2 and fields[0] == b'nameserver']
    return LEGACY_DNS_HEADER in data or TUN_DNS in servers


def off_residue(system):
    """(on, issues): what a clean OFF must not have, read independently of either controller."""
    issues, on, phase = [], False, None
    for marker in (ENABLED, RUN_MARKER):
        try:
            if present(system, marker):
                issues.append(f'开关为 ON：存在 {marker}')
                on = True
        except RuntimeError as exc:
            issues.append(str(exc))
    try:
        state, _ = read_state(system)
        phase = (state or {}).get('phase')
    except (RuntimeError, OSError) as exc:
        issues.append(str(exc))
    for unit in UNITS:
        try:
            values = unit_properties(system, unit)
        except RuntimeError as exc:
            issues.append(str(exc))
            continue
        active = values['ActiveState']
        if unit == SERVICE and active not in ('inactive', 'failed'):
            issues.append(f'代理核心 {SERVICE} 为 {active}（{values["SubState"]}）')
            on = on or active in ('active', 'activating', 'reloading')
        elif unit == BOOT and active in ('activating', 'deactivating', 'reloading'):
            issues.append(f'启动复位 {BOOT} 正在执行（{active}）；等它结束后再试')
    issues.extend(kernel_residue(system))
    if legacy_resolver(system):
        issues.append(f'{RESOLV} 仍是旧版控制器写入的 TUN DNS')
    if not on and phase not in (None, 'off'):
        issues.append(f'{STATEFILE} 记录的阶段是 {phase!r}：上次 ON/OFF 没有完整结束')
    return on, issues


def installer_scope(source, data):
    """install.py's constants and functions, from the very bytes check_sums() accepted.
    Executing it only defines them; its main() runs only as __main__."""
    scope = {'__name__': 'xq_upgrade_installer', '__file__': str(source / INSTALLER)}
    try:
        exec(compile(data, str(source / INSTALLER), 'exec'), scope)
    except Exception as exc:
        raise RuntimeError(f'无法载入 {source / INSTALLER}：{exc}') from None
    return scope


def failed(done):
    return done.stderr.strip() or done.stdout.strip() or f'exit {done.returncode}'


def core_pid(system):
    """The main process of the core's unit, or None: not running, or systemd cannot say."""
    try:
        value = unit_properties(system, SERVICE)['MainPID'].strip()
    except RuntimeError:
        return None
    return int(value) if value.isdigit() and int(value) > 0 else None


def held_by(line, pid):
    """Whether process `pid` alone holds the socket of one line of ss -p. ss names every holder
    as ("name",pid=N,fd=M); the name is the process's own choice and may say anything, but the
    pid after it is always there, so each pid in the line must be `pid`. A socket no process
    is seen to hold (one passed in a message, one of another namespace) is nobody's here."""
    return pid is not None and {int(number) for number in re.findall(r'pid=(\d+)', line)} == {pid}


def revision_issues(system, plan):
    """What this directory's revision needs of this machine and does not find, by the checks
    install.py makes before a fresh installation, on the new controller's own constants: a core
    unit that gives the core its capabilities and runs the controller's prepare and attach as
    root, a DNS entry port that is free (one the running core alone holds is checked again after
    OFF) and that only the core can bind, the tools the controller runs by their absolute paths,
    a kernel that loads its guard (nft --check, both forms) and holds its rules and resident
    routes (in a throwaway network namespace), and the priorities it reserves free of anyone
    else's rules. Read-only."""
    installer = installer_scope(plan.source, plan.installer)
    controller = plan.sources['xq-proxyctl']
    try:
        scope = installer['controller_scope'](controller)
        port = scope['DNS_PORT']
        routing = installer['routing_probe'](scope, '-6' in system.families())
        reserved = {family: frozenset(scope['RESERVED'][family]) for family in system.families()}
    except (RuntimeError, KeyError, TypeError, ValueError) as exc:
        return [f'无法从新版控制器读出它对本机的要求（{type(exc).__name__}: {exc}）；不能确认它能在这里开启，拒绝']
    entry = f'127.0.0.1:{port}'
    issues = []
    unit = plan.sources[SERVICE].decode()
    if issue := installer['unit_capability_issue'](unit):
        issues.append(f'新版本的 {SERVICE} 不让代理核心绑定 DNS 入口 {entry}（{issue}），新版控制器会拒绝开启')
    if issue := installer['unit_hook_issue'](unit):
        issues.append(f'新版本的 {SERVICE} 没有以 root 执行新版控制器的 prepare 和 attach（{issue}），新版控制器会拒绝开启')
    sysctl = system.path(Path('/proc/sys/net'))
    if installer['threshold_issue'](port, sysctl):
        try:
            start = installer['port_threshold'](sysctl)
        except (OSError, ValueError) as exc:
            issues.append(f'无法读取 net.ipv4.ip_unprivileged_port_start（{exc}）：不能确认新版本的 DNS 入口 {entry} '
                          '只有代理核心能绑定')
        else:
            issues.append(f'net.ipv4.ip_unprivileged_port_start 为 {start}：任何用户都能绑定新版本的 DNS 入口 {entry}，'
                          f'新版控制器会拒绝开启；请先把它恢复为大于 {port} 的值（内核默认 1024）')
    shown = system.run(installer['listener_command'](port))
    if shown.returncode:
        issues.append(f'无法列出端口 {port} 上的监听：{failed(shown)}')
    elif found := installer['listeners'](shown.stdout):
        # While ON, the core of the installed revision may hold this very entry: that is no
        # conflict, and whether the port is free is only known once OFF has stopped the core.
        # It still stands in the way, as the ON it comes with does.
        core = core_pid(system)
        others = [line for line in found if not held_by(line, core)]
        if others:
            issues.append(f'TCP/UDP 端口 {port} 已被占用，新版控制器的 DNS 入口 {entry} 需要它：' + '；'.join(others))
        else:
            issues.append(f'TCP/UDP 端口 {port} 现由本功能的代理核心监听（{SERVICE} 的主进程，PID {core}）：'
                          'ON 时由本功能核心占用，OFF 后再检查新版本的 DNS 入口是否空闲')
    missing = installer['missing_tools'](scope, where=lambda path: str(system.path(Path(path))))
    if missing:
        issues.append('新版控制器按绝对路径运行的工具缺失：' + '、'.join(missing))
    shown = system.run(['ip', '-j', '-4', 'route', 'show', 'table', 'main'])
    try:
        upstream = installer['default_gateway'](json.loads(shown.stdout or '[]')) if not shown.returncode else None
    except (ValueError, TypeError, AttributeError, KeyError):
        upstream = None
    if upstream is None:
        issues.append('找不到物理网卡的 IPv4 默认网关（ip -4 route show table main），无法试载新版控制器的防直连规则')
    else:
        try:
            probes = installer['guard_probes'](controller, *upstream, f'xq_upgrade_probe_{os.getpid()}')
        except RuntimeError as exc:
            probes = []
            issues.append(f'无法生成新版控制器的防直连规则：{exc}')
        for text in probes:
            done = system.run(['nft', '--check', '-f', '-'], data=text)
            if done.returncode:
                issues.append(f'内核或 nftables 不能载入新版控制器的防直连规则（nft --check：{failed(done)}）')
                break
    done = system.run(routing)
    if done.returncode:
        issues.append(f'内核不能容纳新版控制器的策略路由和路由表 {scope.get("TABLE", TABLE)} 的常驻路由'
                      f'（在临时网络命名空间中试加：{failed(done)}）')
    # A priority the new revision reserves and no earlier one used, taken by a rule that is not this
    # feature's: the new ON refuses over it, and no OFF removes it. This feature's own rules there,
    # and any rule at 18400-18402 (IPv6: 18402), are residue (kernel_residue()).
    for family in system.families():
        label = 'IPv4' if family == '-4' else 'IPv6'
        try:
            rules = json_list(system, ['ip', '-j', family, 'rule', 'show'], f' {label} 策略路由规则')
        except RuntimeError as exc:
            issues.append(f'{exc}；不能确认新版本要用的 {label} 策略路由优先级空闲')
            continue
        taken = sorted({rule['priority'] for rule in rules if rule.get('priority') in reserved[family]
                        and rule['priority'] not in FAMILY_PRIORITIES[family] and not own_rule(rule, family)})
        if taken:
            issues.append(f'{label} 策略路由优先级 ' + '、'.join(map(str, taken)) + ' 已被其他规则占用；新版本开启会拒绝'
                          f'（新版本的 {label} 规则使用 ' + '、'.join(spans(reserved[family]))
                          + '，xq-proxyctl off 不删除不属于本功能的规则）。请先把这些规则移到其他优先级'
                          f'（ip {family} rule show 列出它们）')
    return issues


def examine(system, source, user):
    """Read-only. Everything --install needs to know, and every reason it would refuse."""
    plan = Plan(source)
    problems = plan.problems

    def attempt(check):
        try:
            return check()
        except FAILURES as exc:
            problems.append(str(exc) if isinstance(exc, RuntimeError) else f'{type(exc).__name__}: {exc}')
            return None

    problems.extend(system.host_issues())
    plan.sources = attempt(lambda: read_sources(system, source)) or {}
    plan.installer = attempt(lambda: read_installer(source))
    if plan.sources and plan.installer is not None:
        plan.sums = bool(attempt(lambda: check_sums(source, {**plan.sources, INSTALLER: plan.installer}) or True))
    plan.account = attempt(lambda: target_account(system, user))
    if plan.sources and plan.account:
        for name in NAMES:
            owner = (plan.account.pw_uid, plan.account.pw_gid) if name == 'proxy.bash' else system.root_ids()
            entry = Entry(name, destination(name, plan.account), plan.sources[name], *owner,
                          plan.account if name == 'proxy.bash' else None)
            plan.entries.append(entry)
            refusal = attempt(lambda: classify(system, entry, source))
            if refusal:
                problems.append(refusal)
    # Only reviewed code is executed, and only when it is to be installed.
    if plan.sums and plan.changes:
        plan.revision = attempt(lambda: revision_issues(system, plan)) or []
    if plan.sources:
        plan.pending = unfinished(system, plan)
    plan.records = open_records(system)
    attempt(lambda: check_core(system, plan))
    attempt(lambda: check_core_user(system, plan))
    shown = attempt(lambda: unit_issues(system))
    if shown:
        problems.extend(shown[0])
        plan.units = shown[1]
        plan.reload = any(values['NeedDaemonReload'] == 'yes' for values in plan.units.values())
    with contextlib.suppress(*FAILURES):        # off_residue() reports a state file it cannot read
        plan.state = inspect(system, STATEFILE)
    try:
        os.close(open_dir(system, BACKUPS))
    except FileNotFoundError:
        plan.backups = f'缺少 {BACKUPS}，无法备份要替换的文件'
    except FAILURES as exc:
        plan.backups = f'{BACKUPS} 不能用来存放备份：{exc}'
    plan.on, plan.residue = off_residue(system)
    return plan


# ---- reporting

STATE_LABELS = {'current': '不变', 'metadata': '重装', 'release': '替换', 'unknown': '拒绝',
                'untrusted': '拒绝', 'absent': '缺失'}


def owner_text(entry):
    return f'{entry.mode:04o} ' + (entry.account.pw_name if entry.account is not None else 'root:root')


def describe(plan, out):
    out.say(f'源目录：{plan.source}')
    for name, data in plan.sources.items():
        release = RELEASES[name].get(digest(data))
        out.say(f'  {name:<22} sha256 {short(data)}' + (f'（即 {release} 发布版）' if release else '（未登记的新修订）'))
    if plan.account is not None:
        out.say(f'目标账号：{plan.account.pw_name}（UID {plan.account.pw_uid}），proxy.bash 归它所有')
    if plan.core:
        out.say(f'核心：{CORE}，{plan.core}')
    if plan.core_uid is not None:
        out.say(f'专用账号：{CORE_USER}（UID {plan.core_uid}）')
    if plan.entries:
        out.say('已安装文件：')
    for entry in plan.entries:
        label = STATE_LABELS[entry.state]
        if entry.state == 'current':
            out.say(f'  {label}  {entry.path}：已是本目录的版本（{owner_text(entry)}）')
        elif entry.state == 'release':
            release = RELEASES[entry.name][digest(entry.found.data)]
            out.say(f'  {label}  {entry.path}：{release} 发布版 {short(entry.found.data)} → '
                    f'本目录版本 {short(entry.new)}（{owner_text(entry)}）')
        elif entry.state == 'metadata':
            out.say(f'  {label}  {entry.path}：内容已是本目录版本，权限 {entry.found.mode:04o}、'
                    f'属主 {entry.found.uid}:{entry.found.gid} 改为 {owner_text(entry)}')
        else:
            out.say(f'  {label}  {entry.path}')
    if plan.units:
        if plan.units_changed:
            out.say('systemd：' + '、'.join(plan.units_changed) + ' 有变化，替换后核对并执行 systemctl daemon-reload')
        elif plan.units_written:
            out.say('systemd：' + '、'.join(plan.units_written) + ' 内容不变、只改权限或属主，写入后仍执行 '
                    'systemctl daemon-reload（systemd 按单元文件的修改时间判断它是否改动）')
        elif plan.reload:
            out.say('systemd：内存中的单元比磁盘上的旧（NeedDaemonReload=yes），将执行 systemctl daemon-reload')
        else:
            out.say('systemd：单元没有变化，不需要 daemon-reload')
    if plan.state is not None:
        out.say(f'状态文件：{STATEFILE}（只备份，不改动）')
    for backup, manifest, _ in plan.pending:
        out.say(f'未完成的升级：{backup}（{manifest.get("created", "?")} 建立，清单结果仍是 backed-up：'
                '文件换上之后没有记下结果）；--install 补做验证')
    for backup, manifest, changed in plan.records:
        result, command = manifest.get('result'), f'sudo python3 -I {SCRIPT} --rollback {backup}'
        if changed:
            out.say(f'不能再回滚的失败记录：{backup}（清单结果 {result}）：' + '、'.join(map(str, changed))
                    + ' 已既不是这份备份的副本，也不是那次升级换上的版本（之后被其他升级或回滚改动）；它不挡升级')
        elif result == 'rolling-back':
            out.say(f'未完成的回滚：{backup}（{manifest.get("rollback_started", "?")} 开始，清单结果仍是 rolling-back：'
                    f'可能只放回了一部分文件）；用 {command} 补完')
        elif result == 'rollback-failed':
            out.say(f'未收尾的回滚：{backup}（{manifest.get("rolled_back", "?")} 结束，清单结果是 rollback-failed：可能只放回了'
                    f'一部分文件，或 systemd 没有重新载入）；用 {command} 补完并核对')
        else:
            out.say(f'未收尾的升级恢复：{backup}（{manifest.get("created", "?")} 建立，清单结果是 restore-failed：升级失败后的'
                    f'自动恢复可能只放回了一部分文件，或 systemd 没有重新载入）；用 {command} 补完并核对')
    if plan.residue:
        out.say('开关与残留：' + ('ON' if plan.on else 'OFF，但不干净'))
        for issue in plan.residue:
            out.say('  - ' + issue)
    else:
        added = spans({*DNS_RULES, *LAN_RULES['-4'], *LAN_RULES['-6']})
        out.say(f'开关与残留：干净的 OFF（没有 ON 标记、防直连规则表、策略路由 {"、".join(spans(FAMILY_PRIORITIES["-4"]))}'
                f'（IPv6 为 {"、".join(spans(FAMILY_PRIORITIES["-6"]))}）的规则和'
                f'本功能在 {"、".join(added)} 的规则、路由表 {TABLE} 的路由、{TUN} 和 conntrack zone {DNS_ZONE} 中的连接）')


def clears_leftovers(system, newer):
    """Whether the OFF of the controller now installed also deletes this feature's connections
    of the zone that have no DNS mark (zone_kind()). Those of MAPPINGS_ONLY_OFF do not; the
    revisions after them do: `newer` (sha256 of this directory's controller, or of the one a
    backup's upgrade installed) and any later release. A controller that is none of these
    (a local modification) is not relied on."""
    try:
        found = inspect(system, CONTROLLER)
    except FAILURES:
        return False
    if found is None:
        return False
    release = RELEASES['xq-proxyctl'].get(digest(found.data))
    return digest(found.data) in newer or (release is not None and release not in MAPPINGS_ONLY_OFF)


def guidance(out, action, problems, *, on, residue, then, leftovers_off=False):
    """Why nothing is done, and how to get to where it can be. `leftovers_off`: the installed
    controller's OFF deletes the zone's connections without the DNS mark too."""
    out.say(f'不能{action}（未改动任何东西）：')
    for issue in dict.fromkeys(problems):
        out.say('  - ' + issue)
    if residue:
        out.say(f'  - 不是干净的 OFF（{len(residue)} 项，见上）')
    if on:
        out.say('代理当前为 ON。新版本可能改动防直连规则、DNS 入口端口和服务单元；在 ON 时替换，'
                '内核里仍是旧规则，旧的 DNS 映射仍指向旧入口，所以只在干净的 OFF 下替换。')
        out.say('请在自己的终端（不要在依赖本机网络的会话里）依次执行：')
        out.say('  1. xq_proxyoff        即 sudo /usr/local/sbin/xq-proxyctl off；断开经代理的连接，恢复普通网络')
        out.say('  2. xq_proxystatus     应显示已关闭，且没有“检查异常”行')
        for number, command in enumerate(then, 3):
            out.say(f'  {number}. {command}')
    elif residue:
        lasting = [issue for issue in residue if isinstance(issue, Lasting)]
        leftovers = [issue for issue in lasting if issue.kind == 'leftover']
        foreign = [issue for issue in lasting if issue.kind == 'foreign']
        if len(lasting) < len(residue) or (leftovers and leftovers_off):
            out.say('OFF 状态仍有本功能的残留：先执行 sudo /usr/local/sbin/xq-proxyctl off 清理，'
                    '用 xq_proxystatus 确认已关闭且没有“检查异常”。')
        if leftovers and not leftovers_off:
            out.say(f'conntrack zone {DNS_ZONE} 中本功能留下、没有 DNS 标记的连接，已安装的控制器的 OFF 删不掉：'
                    f'{"、".join(MAPPINGS_ONLY_OFF)} 版的 OFF 只删带 DNS 标记的映射，本目录的新版 OFF 才删这些。'
                    '它们会自行过期（UDP 约 30 秒，中途接管、没有回应的 TCP 最长约 5 分钟；'
                    f'sudo {CONNTRACK} -L -f ipv4 --zone {DNS_ZONE} 每行第三列是剩余秒数），等过期即可'
                    + ('' if foreign else f'；不想等，也可以立即删除：sudo {CONNTRACK} -D -f ipv4 --zone {DNS_ZONE}') + '。')
        if foreign:
            out.say(f'conntrack zone {DNS_ZONE} 中不属于本功能的连接，任何版本的 xq-proxyctl off 都不会删，'
                    'xq_proxyon 也会因此拒绝开启：请先查明是哪个程序在用这个 zone'
                    f'（sudo {CONNTRACK} -L -f ipv4 --zone {DNS_ZONE}），等它不再使用、这些连接过期之后再试。')
        out.say('然后再执行：')
        for command in then:
            out.say('  ' + command)


def rollback_commands(out, backups, lead):
    """The --rollback commands for `backups`, newest first: the order that undoes them."""
    if len(backups) == 1:
        out.say(f'{lead}：sudo python3 -I {SCRIPT} --rollback {backups[0]}')
    elif backups:
        out.say(f'{lead}，依次执行：')
        for backup in backups:
            out.say(f'  sudo python3 -I {SCRIPT} --rollback {backup}')


def next_steps(out, backups, controller, renewed=False):
    """What to try after an upgrade. `backups`: what --rollback takes, newest first;
    `controller`: the installed controller, whose boot-off the journal must show; `renewed`:
    proxy.bash got new content, whose functions a shell started before it does not have.

    The restart comes while ON, before any OFF: started from OFF, boot-off has nothing to reset
    and still records the same 'boot-off completed', which proves nothing about resetting an ON.
    Only then ON again, and the OFF last, from a proxy that was reset and switched on afresh."""
    prefix = digest(controller)[:12]
    first = 2 if renewed else 1
    out.say('下一步请在自己的终端执行（开启后 WSL 发往公网的流量经过 TUN，私网地址直连；依赖本机网络的会话会受影响）：')
    if renewed:
        out.say('  1. 新开一个 Bash 终端，或在本终端执行 source ~/.bashrc')
        out.say('     proxy.bash 已更新，之前打开的终端里仍是旧版 xq_proxy* 函数；下面几步要用新版')
    out.say(f'  {first}. xq_proxyon')
    out.say('     即 sudo /usr/local/sbin/xq-proxyctl on；应返回 0 并显示公网出口 IP')
    out.say(f'  {first + 1}. xq_proxystatus')
    out.say('     应返回 0：已开启，没有“检查异常”行，默认 DNS 探测成功')
    out.say(f'  {first + 2}. systemctl show -p MainPID --value xq-proxy.service')
    out.say('     记下核心 PID；再执行一次 xq_proxyon，PID 应不变（重复 ON 不重启健康的核心）')
    out.say(f'  {first + 3}. 保持 ON（不要先 xq_proxyoff），在 Windows PowerShell 执行 wsl --terminate <发行版名>，'
            '完整重启发行版（wsl --shutdown 关闭所有发行版并冷启动 WSL 虚拟机，也可以）；重新进入后先不要 ON：')
    out.say('     xq_proxystatus 应为 OFF；sudo journalctl -b -t xq-proxyctl --no-pager 中应有一条'
            f'“boot-off completed: … controller {prefix}”')
    out.say(f'     （{prefix} 是新版控制器 sha256 的前 12 位。WSL 不重启虚拟机时，-b 也列出升级前旧版控制器写的 '
            'boot-off completed，它们不带这个前缀，不算数。从 OFF 重启时 boot-off 没有东西可复位，'
            '也会记下 boot-off completed（0 rules, 0 routes…），所以要在 ON 时重启；wsl --shutdown 冷启动时内核本来是空的，'
            '计数同样为 0，复位以重启前最后一条为 on completed、重启后为 OFF 为证）')
    out.say(f'  {first + 4}. xq_proxyon，然后 xq_proxystatus')
    out.say('     应返回 0：已开启，没有“检查异常”行，默认 DNS 探测成功')
    out.say(f'  {first + 5}. xq_proxyoff，然后 xq_proxystatus')
    out.say('     应为已关闭，且没有残留')
    rollback_commands(out, backups, '回到升级前的版本（同样须先 OFF）')


# ---- changes

def mode_text(mode):
    return f'{mode:04o}'


def write_manifest(system, backup, manifest):
    write_file(system, backup / MANIFEST, (json.dumps(manifest, indent=2, ensure_ascii=False) + '\n').encode(),
               0o600, *system.root_ids())


def save_log(system, backup, out, name='upgrade.log'):
    with contextlib.suppress(*FAILURES):
        write_file(system, backup / name, ('\n'.join(out.lines) + '\n').encode(), 0o600,
                   *system.root_ids())


def new_backup(system):
    """A new, empty 0700 root directory below /var/backups."""
    directory = open_dir(system, BACKUPS)
    try:
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        for _ in range(16):
            name = f'{BACKUP_PREFIX}{stamp}-{secrets.token_hex(4)}'
            try:
                os.mkdir(name, 0o700, dir_fd=directory)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError(f'无法在 {BACKUPS} 下新建备份目录')
        fd = os.open(name, DIRECTORY, dir_fd=directory)
        try:
            system.chown(fd, *system.root_ids(), BACKUPS / name)
            os.fchmod(fd, 0o700)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)
    finally:
        os.close(directory)
    return BACKUPS / name


def back_up(system, plan, backup):
    """Copies of every file to be replaced and of state.json, each re-read, then the manifest."""
    root_ids = system.root_ids()
    files = []
    for entry in plan.changes:
        write_file(system, backup / entry.name, entry.found.data, 0o600, *root_ids)
        files.append({
            'name': entry.name, 'path': str(entry.path), 'copy': entry.name,
            'sha256': digest(entry.found.data), 'mode': mode_text(entry.found.mode),
            'uid': entry.found.uid, 'gid': entry.found.gid,
            'release': RELEASES[entry.name].get(digest(entry.found.data), '本目录版本'),
            'installed': {'sha256': digest(entry.new), 'mode': mode_text(entry.mode),
                          'uid': entry.uid, 'gid': entry.gid},
        })
    state = None
    if plan.state is not None:
        write_file(system, backup / 'state.json', plan.state.data, 0o600, *root_ids)
        state = {'path': str(STATEFILE), 'copy': 'state.json', 'sha256': digest(plan.state.data),
                 'mode': mode_text(plan.state.mode), 'uid': plan.state.uid, 'gid': plan.state.gid,
                 'restore': False}
    for item in files + ([state] if state else []):
        copy = inspect(system, backup / item['copy'])
        if copy is None or digest(copy.data) != item['sha256']:
            raise RuntimeError(f'备份副本 {backup / item["copy"]} 与原文件不一致')
    manifest = {
        'format': FORMAT, 'created': utc(), 'tool': str(SCRIPT), 'source': str(plan.source),
        'user': {'name': plan.account.pw_name, 'uid': plan.account.pw_uid,
                 'gid': plan.account.pw_gid, 'home': plan.account.pw_dir},
        'files': files, 'state': state, 'units_changed': plan.units_changed, 'result': 'backed-up',
    }
    write_manifest(system, backup, manifest)
    return manifest


def controller_status(system, out):
    done = system.run([CONTROLLER, 'status'], timeout=120)
    for line in (done.stdout + done.stderr).strip().splitlines():
        out.say('  | ' + line)
    return done.returncode


def verify_units(system):
    """systemd's own check of both installed units, before systemd loads them."""
    done = system.run(['systemd-analyze', 'verify', *(UNIT_DIR / unit for unit in UNITS)], timeout=120)
    if done.returncode:
        raise RuntimeError('systemd-analyze verify 没有通过：' + (done.stderr.strip() or f'exit {done.returncode}'))


def reload_units(system):
    done = system.run(['systemctl', 'daemon-reload'], timeout=120)
    if done.returncode:
        raise RuntimeError('systemctl daemon-reload 失败：' + (done.stderr.strip() or f'exit {done.returncode}'))


def verify(system, plan, out, units):
    """After the files are in place: their bytes and owners, systemd (when `units` changed
    or were reloaded), the core unit as systemd holds it now, the new controller's status,
    a clean OFF."""
    for entry in plan.entries:
        if not entry.wanted(inspect(system, entry.path, entry.account)):
            raise RuntimeError(f'{entry.path} 替换后的内容、权限或属主与预期不符')
    out.say('已核对：四个文件的 sha256、权限和属主与本目录版本一致')
    if units:
        issues, shown = unit_issues(system)
        stale = [unit for unit, values in shown.items() if values['NeedDaemonReload'] != 'no']
        if issues or stale:
            raise RuntimeError('daemon-reload 之后单元状态异常：'
                               + '；'.join(issues + [f'{unit} 仍需 daemon-reload' for unit in stale]))
        out.say('已核对：systemd 已加载新单元，启动复位仍启用，核心单元不自启')
    # What install.py checks after its daemon-reload and the new controller's ON before its first
    # change, of the unit systemd holds now (after any daemon-reload), never of the one read
    # before the files were replaced.
    issues = loaded_core_issues(system)
    if issues:
        raise RuntimeError(f'systemd 加载的 {SERVICE} 不能按新版控制器的要求启动代理核心：' + '；'.join(issues))
    out.say(f'已核对：systemd 加载的 {SERVICE} 给代理核心所需的能力，并以 root 执行 prepare 和 attach')
    out.say(f'新版控制器 {CONTROLLER} status：')
    code = controller_status(system, out)
    if code:
        raise RuntimeError(f'新版控制器的 status 退出码为 {code}，期望 OFF 且为 0')
    _, issues = off_residue(system)
    if issues:
        raise RuntimeError('升级后不再是干净的 OFF：' + '；'.join(issues))
    out.say('已核对：status 退出码 0；仍是干净的 OFF')


def put_back(system, entries, reload_after, out):
    """Write each entry's `new` content back. Returns (files that failed, the reload's error or '')."""
    failed = []
    for entry in entries:
        try:
            if entry.wanted(inspect(system, entry.path, entry.account)):
                continue
            write_file(system, entry.path, entry.new, entry.mode, entry.uid, entry.gid, entry.account)
            if entry.wanted(inspect(system, entry.path, entry.account)):
                out.say(f'已恢复 {entry.path}')
            else:
                failed.append(f'{entry.path} 恢复后与备份不一致')
        except FAILURES as exc:
            failed.append(f'{entry.path}：{exc}')
    reload_failed = ''
    if reload_after:
        try:
            reload_units(system)
            out.say('已执行 systemctl daemon-reload')
        except FAILURES as exc:
            reload_failed = str(exc)
    return failed, reload_failed


def not_in_place(system, entries):
    """After a put_back(): each entry as its backup has it (sha256, mode, owner), and systemd holding the units on
    the disk, since a daemon-reload that exits 0 may load nothing. What is not, as lines for report_put_back()."""
    issues = []
    for entry in entries:
        try:
            if not entry.wanted(inspect(system, entry.path, entry.account)):
                issues.append(f'{entry.path} 与备份中的内容、权限或属主不一致')
        except FAILURES as exc:
            issues.append(f'{entry.path}：{exc}')
    try:
        issues += [f'{unit} 仍需 daemon-reload（NeedDaemonReload=yes）' for unit in UNITS
                   if unit_properties(system, unit)['NeedDaemonReload'] != 'no']
    except FAILURES as exc:
        issues.append(str(exc))
    return issues


def report_put_back(out, failed, reload_failed, backup, unverified=()):
    """What a restore left undone, and the --rollback that finishes it, checks it and records its result:
    a daemon-reload by hand would leave the record open."""
    command = f'sudo python3 -I {SCRIPT} --rollback {backup}'
    if failed or unverified:
        out.say('恢复没有全部完成：' if failed else '恢复后的核对没有通过：')
        for item in [*failed, *([reload_failed] if reload_failed else []), *unverified]:
            out.say('  - ' + item)
        out.say(f'备份完整保留在 {backup}。排除原因后执行：{command}；在此之前 --check 和 --install 会拒绝。')
    elif reload_failed:
        out.say(f'文件已恢复，但 {reload_failed}。systemd 可能仍载入着之前的单元：排除原因后执行 {command}'
                '（补做 daemon-reload，核对后记下结果）；在此之前 --check 和 --install 会拒绝。')


def after_restore(system, out):
    """Report only: the controller now in place, and whether this is still a clean OFF."""
    try:
        out.say(f'恢复后的控制器 {CONTROLLER} status：')
        code = controller_status(system, out)
        _, issues = off_residue(system)
        for issue in issues:
            out.say('  残留：' + issue)
        return code == 0 and not issues
    except FAILURES as exc:
        out.say(f'无法完成恢复后的检查：{exc}')
        return False


def previous(entry):
    """The entry as it was before the upgrade, for put_back()."""
    old = Entry(entry.name, entry.path, entry.found.data, entry.found.uid, entry.found.gid, entry.account)
    old.mode = entry.found.mode
    return old


def install(system, plan, out):
    """Back up, replace, reload, verify; any failure, Ctrl-C, SIGHUP or SIGTERM puts back what
    this run replaced. An earlier --install of this revision that stopped before recording
    its result (plan.pending) is finished by the same verification, and named for --rollback."""
    backup = manifest = None
    written, reloaded = [], False
    pending = [earlier for earlier, _, _ in reversed(plan.pending)]        # newest first
    controller = next(entry.new for entry in plan.entries if entry.name == 'xq-proxyctl')
    with Interruptions() as interruptions:
        try:
            try:
                if plan.changes:
                    backup = new_backup(system)
                    out.say(f'备份目录：{backup}')
                    manifest = back_up(system, plan, backup)
                on, issues = off_residue(system)
                if issues:
                    raise RuntimeError('检查之后状态有变化，不再是干净的 OFF：' + '；'.join(issues))
                for entry in plan.changes:
                    if inspect(system, entry.path, entry.account) != entry.found:
                        raise RuntimeError(f'{entry.path} 在检查之后被改动；停止升级')
                    written.append(entry)
                    write_file(system, entry.path, entry.new, entry.mode, entry.uid, entry.gid, entry.account)
                    out.say(f'已替换 {entry.path}')
                if plan.units_changed:
                    verify_units(system)
                if plan.units_written or plan.reload:
                    reload_units(system)
                    reloaded = True
                    out.say('已执行 systemctl daemon-reload')
                if pending:
                    out.say('补做上次中断的升级的验证：' + '、'.join(map(str, pending)))
                verify(system, plan, out,
                       reloaded or any(earlier.get('units_changed') for _, earlier, _ in plan.pending))
                interruptions.disarm()
            except (*FAILURES, KeyboardInterrupt) as exc:
                interruptions.disarm()          # nothing stops what follows
                out.say(f'失败：{str(exc) or type(exc).__name__}')
                if not written:
                    out.say('本次没有替换任何文件；上次中断的升级换上的文件保持现状（即本目录的版本）。' if pending else
                            '还没有替换任何文件；网络和服务没有改动。')
                    rollback_commands(out, pending, '回到升级前的版本（须先 OFF）')
                    if manifest is not None:
                        manifest['result'] = 'not-installed'
                        with contextlib.suppress(*FAILURES):
                            write_manifest(system, backup, manifest)
                    return 1
                out.say('按备份恢复升级前的文件……')
                touched_units = any(entry.name in UNITS for entry in written)
                restored = [previous(entry) for entry in reversed(written)]
                failed, reload_failed = put_back(system, restored, touched_units or reloaded, out)
                unverified = [] if failed or reload_failed else not_in_place(system, restored)
                healthy = after_restore(system, out)
                report_put_back(out, failed, reload_failed, backup, unverified)
                if not failed and not reload_failed and not unverified:
                    out.say('已恢复本次替换前的文件；代理保持 OFF，网络没有改动。' if healthy else
                            '已恢复本次替换前的文件，但恢复后的检查不正常；请执行 xq_proxystatus 查看。')
                out.say(f'备份保留在 {backup}')
                if pending:
                    out.say('上次中断的升级换上的文件不在本次的备份中，保持现状（即本目录的版本）。')
                    rollback_commands(out, pending, '回到升级前的版本（须先 OFF）')
                incomplete = bool(failed or reload_failed or unverified)
                manifest['result'] = 'restore-failed' if incomplete else 'restored'
                with contextlib.suppress(*FAILURES):
                    write_manifest(system, backup, manifest)
                system.event(f'upgrade failed and was {"partly " if incomplete else ""}restored from {backup}: {exc}',
                             syslog.LOG_WARNING)
                return 1
            for earlier, record, _ in plan.pending:     # their upgrade is now complete and verified
                record['result'] = 'installed'
                record['installed'] = utc()
                try:
                    write_manifest(system, earlier, record)
                except FAILURES as exc:
                    out.say(f'注意：{earlier} 的清单结果没有更新（{exc}）；备份本身完整，--rollback 仍可使用。')
            if manifest is not None:
                manifest['result'] = 'installed'
                manifest['installed'] = utc()
                try:
                    write_manifest(system, backup, manifest)
                except FAILURES as exc:              # the upgrade itself is complete and verified
                    out.say(f'注意：备份清单的结果没有更新（{exc}）；备份本身完整，--rollback 仍可使用。')
            # Every record still open here could not be rolled back when this upgrade was planned (the plan
            # refuses over one that can): this verified upgrade replaces it, for as long as it stays installed.
            for earlier, record, changed in (plan.records if backup is not None else []):
                if not changed:
                    continue
                record['superseded_by'] = str(backup)
                with contextlib.suppress(*FAILURES):
                    write_manifest(system, earlier, record)
            system.event('upgrade installed: '
                         + (', '.join(f'{entry.name} {short(entry.new)}' for entry in written) or 'no file replaced')
                         + ('; daemon-reload' if reloaded else '') + (f'; backup {backup}' if backup else '')
                         + ('; verified the interrupted upgrade of ' + ', '.join(map(str, pending)) if pending else ''))
            out.say('升级完成：代理保持 OFF，网络和服务没有改动。')
            # New content of proxy.bash, from this run or from the interrupted one it completed.
            renewed = (any(entry.name == 'proxy.bash' and entry.found.data != entry.new for entry in written)
                       or any(entry.name == 'proxy.bash' and digest(entry.new) != entry.installed
                              for _, _, entries in plan.pending for entry in entries))
            next_steps(out, ([backup] if backup else []) + pending, controller, renewed)
            return 0
        finally:
            if backup is not None:
                save_log(system, backup, out)
            elif pending:
                save_log(system, pending[0], out, 'completion.log')


def own_backups(system):
    """Every backup below /var/backups that load_backup() accepts, oldest first, as (backup,
    manifest, entries); one that does not load is skipped."""
    try:
        directory = open_dir(system, BACKUPS)
    except FAILURES:
        return []
    try:
        names = sorted(name for name in os.listdir(directory) if BACKUP_NAME.fullmatch(name))
    finally:
        os.close(directory)
    found = []
    for name in names:
        try:
            manifest, entries = load_backup(system, BACKUPS / name)
        except FAILURES:
            continue
        found.append((BACKUPS / name, manifest, entries))
    return found


def unfinished(system, plan):
    """The backups of an --install of this revision that ended before it recorded its result:
    the manifest still says backed-up, and every file it lists was to become this directory's
    version. Oldest first, as (backup, manifest, entries); one that does not load is skipped."""
    new = {name: digest(data) for name, data in plan.sources.items()}
    return [(backup, manifest, entries) for backup, manifest, entries in own_backups(system)
            if manifest.get('result') == 'backed-up' and entries
            and all(entry.installed == new.get(entry.name) for entry in entries)]


def moved_on(entry, now):
    """Whether a file of a backup is now, by content, neither the backup's copy nor what its upgrade
    installed: a later upgrade, another backup's rollback or a local edit changed it, and this backup's
    --rollback refuses to overwrite it."""
    return now is not None and digest(now.data) not in (entry.installed, digest(entry.new))


def open_records(system):
    """The backups whose last change of the installed files did not complete (OPEN_RESULTS), oldest first,
    as (backup, manifest, the files that have since moved on). A file that cannot be read counts as not
    moved: classify() refuses it, and the record keeps standing in the way. One that a verified upgrade
    has replaced (superseded_by, see install()) is left out while that upgrade's backup says installed."""
    backups = own_backups(system)
    results = {str(backup): manifest.get('result') for backup, manifest, _ in backups}
    found = []
    for backup, manifest, entries in backups:
        later = manifest.get('superseded_by')
        if manifest.get('result') not in OPEN_RESULTS or (isinstance(later, str) and results.get(later) == 'installed'):
            continue
        changed = []
        for entry in entries:
            try:
                now = inspect(system, entry.path, entry.account)
            except FAILURES:
                continue
            if moved_on(entry, now):
                changed.append(entry.path)
        found.append((backup, manifest, changed))
    return found


def note_result(manifest, result, at):
    """Set the manifest's result, keeping the one it replaces (and when) in its history."""
    if manifest.get('result') != result:
        manifest.setdefault('history', []).append({'result': manifest.get('result'), 'until': at})
    manifest['result'] = result


# ---- rollback

def load_backup(system, logical):
    """The manifest of a backup made by --install, and its files as entries, every copy checked."""
    if logical.parent != BACKUPS or not BACKUP_NAME.fullmatch(logical.name):
        raise RuntimeError(f'{logical} 不是本工具在 {BACKUPS} 下建立的备份目录')
    found = inspect(system, logical / MANIFEST)
    if found is None:
        raise RuntimeError(f'{logical} 中没有 {MANIFEST}')
    root_uid = system.root_ids()[0]
    manifest_problem = metadata_problem(logical / MANIFEST, found.mode, found.uid, found.gid, None, root_uid)
    if manifest_problem:
        raise RuntimeError(manifest_problem + '；拒绝')
    try:
        manifest = json.loads(found.data)
    except ValueError:
        raise RuntimeError(f'{logical / MANIFEST} 不是有效的 JSON') from None
    if not isinstance(manifest, dict) or manifest.get('format') != FORMAT or not isinstance(manifest.get('files'), list):
        raise RuntimeError(f'{logical / MANIFEST} 不是本工具的备份清单')
    user = manifest.get('user') if isinstance(manifest.get('user'), dict) else {}
    try:
        account = system.account(user.get('name'))
    except (KeyError, TypeError):
        raise RuntimeError(f'备份清单中的账号 {user.get("name")!r} 不存在') from None
    if (account.pw_uid, account.pw_gid, account.pw_dir) != (user.get('uid'), user.get('gid'), user.get('home')):
        raise RuntimeError(f'账号 {account.pw_name} 与备份时不同（UID、GID 或主目录变了）；拒绝')
    entries, seen = [], set()
    for item in manifest['files']:
        name = item.get('name') if isinstance(item, dict) else None
        if name not in NAMES or name in seen or item.get('copy') != name:
            raise RuntimeError(f'备份清单中有未知或重复的文件：{name!r}')
        seen.add(name)
        path = destination(name, account)
        if item.get('path') != str(path):
            raise RuntimeError(f'备份清单把 {name} 记在 {item.get("path")}，不是 {path}；拒绝')
        copy = inspect(system, logical / name)
        expected_sha = item.get('sha256')
        if not isinstance(expected_sha, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha):
            raise RuntimeError(f'备份清单中 {name} 的 sha256 字段无效')
        if copy is None or digest(copy.data) != expected_sha:
            raise RuntimeError(f'备份副本 {logical / name} 缺失或与清单的 sha256 不一致')
        copy_problem = metadata_problem(logical / name, copy.mode, copy.uid, copy.gid, None, root_uid)
        if copy_problem:
            raise RuntimeError(copy_problem + '；拒绝')
        try:
            mode, uid, gid = int(item['mode'], 8), item['uid'], item['gid']
            installed = item['installed']['sha256']
        except (KeyError, TypeError, ValueError):
            raise RuntimeError(f'备份清单中 {name} 的记录不完整') from None
        if not isinstance(installed, str) or not re.fullmatch(r'[0-9a-f]{64}', installed):
            raise RuntimeError(f'备份清单中 {name} 的 installed.sha256 字段无效')
        user_file = name == 'proxy.bash'
        # Exactly what classify() accepted when this backup was made: no more, no less.
        if (not all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in (uid, gid))
                or metadata_problem(path, mode, uid, gid, account if user_file else None, system.root_ids()[0])):
            raise RuntimeError(f'备份清单中 {name} 的权限或属主不合理；拒绝')
        entry = Entry(name, path, copy.data, uid, gid, account if user_file else None)
        entry.mode, entry.installed = mode, installed
        entries.append(entry)
    return manifest, entries


def rollback(system, given, out):
    """Put a backup that --install made back, from a clean OFF.

    Ctrl-C, SIGHUP and SIGTERM stop it only while it reads and checks: nothing has been changed
    then. Once the first change is near they are ignored, as by install()'s restore (and so by
    the commands it runs): a rollback that has begun completes. What no handler sees (SIGKILL,
    the machine stopping) can still end it between two files; the manifest says rolling-back
    from before the first write until the result is recorded. Each file is then either the
    backup's copy or still what the upgrade installed, which the next --rollback of that backup
    accepts as it is, putting back the rest (with the daemon-reload a stale unit needs) and
    saying that it finishes the interrupted one; --check and --install name such a backup and
    replace nothing until it is finished."""
    logical = Path(os.path.abspath(given))
    with Interruptions() as interruptions:
        try:
            return restore(system, logical, out, interruptions)
        except KeyboardInterrupt as exc:        # raised only while armed: before any change
            out.say(f'回滚中断：{str(exc) or type(exc).__name__}。还没有放回任何文件（未改动任何东西）；'
                    f'需要时重新执行：sudo python3 -I {SCRIPT} --rollback {logical}')
            return 1


def restore(system, logical, out, interruptions):
    """rollback() under its Interruptions: the checks, then the restore, which nothing stops.

    A backup of OPEN_RESULTS is never taken as done because its files are already in place (a
    daemon-reload by hand, a restart): every file and systemd are checked, and only then is
    rolled-back recorded, which lets --check and --install go on. A backup that is not open is not
    rolled back while another one is open and can still be: undoing an older upgrade under an
    unfinished newer one would leave that one's files neither its copies nor what it installed."""
    problems = list(system.host_issues())
    manifest, entries = load_backup(system, logical)
    result = manifest.get('result')
    out.say(f'备份目录：{logical}（{manifest.get("created", "?")} 建立，结果 {result or "?"}）')
    # An earlier --rollback of this backup ended after it began changing files (rolling_back()).
    finishing = result == 'rolling-back'
    closing = result in OPEN_RESULTS
    if finishing:
        out.say(f'上次回滚（{manifest.get("rollback_started", "?")} 开始）没有记下结果，可能只放回了一部分文件；'
                '本次逐个核对，放回其余的文件，再检查状态')
    elif closing:
        out.say(f'清单结果是 {result}（{MANIFEST_RESULTS[result]}）：本次逐个核对已安装的文件和 systemd，放回其余的文件，'
                '全部核对通过才记下 rolled-back')
    else:
        for other, record, changed in open_records(system):
            if other != logical and not changed:
                problems.append(f'{other} 的清单结果是 {record.get("result")}（{MANIFEST_RESULTS[record.get("result")]}）：'
                                f'先补完它：sudo python3 -I {SCRIPT} --rollback {other}，再回滚这份备份')
    pending = []
    for entry in entries:
        now = inspect(system, entry.path, entry.account)
        if entry.wanted(now):
            out.say(f'  不变  {entry.path}：已是备份中的版本')
        elif moved_on(entry, now):
            problems.append(f'{entry.path}（sha256 {short(now.data)}）在升级之后又被改动；拒绝覆盖，请人工核对')
        else:
            pending.append(entry)
            out.say(f'  恢复  {entry.path}：{short(now.data) if now else "（缺失）"} → 备份中的 {short(entry.new)}'
                    f'（{mode_text(entry.mode)} {entry.uid}:{entry.gid}）')
    if manifest.get('state'):
        out.say(f'状态文件 {STATEFILE} 保持现状（升级前的副本 {logical / "state.json"} 只供核对）')
    # A restore whose daemon-reload failed, or never came, leaves the right files but a stale systemd.
    stale = [unit for unit in UNITS if unit_properties(system, unit)['NeedDaemonReload'] == 'yes']
    if stale:
        out.say('systemd：' + '、'.join(stale) + ' 在内存中的副本与磁盘不同，将执行 systemctl daemon-reload')
    on, residue = off_residue(system) if pending or stale or closing else (False, [])
    if residue:
        out.say('开关与残留：' + ('ON' if on else 'OFF，但不干净'))
        for issue in residue:
            out.say('  - ' + issue)
    if problems or residue:
        newer = {entry.installed for entry in entries if entry.name == 'xq-proxyctl'}
        src_digest = safe_source_digest(system.source / 'xq-proxyctl')
        if src_digest:
            newer.add(src_digest)
        guidance(out, '回滚', problems, on=on, residue=residue,
                 then=[f'sudo python3 -I {SCRIPT} --rollback {logical}'], leftovers_off=clears_leftovers(system, newer))
        return 1
    if not pending and not stale and not closing:
        out.say('已是备份中的版本，无需回滚。')
        return 0
    # From here on nothing stops the rollback: not a signal, not output that cannot be shown.
    interruptions.disarm()
    changing = bool(pending or stale)
    if changing and not finishing:
        started = utc()
        note_result(manifest, 'rolling-back', started)
        manifest['rollback_started'] = started
        try:
            write_manifest(system, logical, manifest)
        except FAILURES as exc:
            out.say(f'不能回滚（未改动任何东西）：无法在 {logical / MANIFEST} 中记下回滚开始（{exc}）；'
                    '被中断的回滚要靠这条记录才能被认出')
            return 1
    elif not changing:
        out.say('文件都已是备份中的版本，systemd 也已载入磁盘上的单元：本次只核对并记下结果')
    try:
        failed, reload_failed = put_back(system, pending,
                                         bool(stale) or any(entry.name in UNITS for entry in pending), out)
        # Whatever was put back now or before, by this tool or by hand: every file of the backup as it has
        # it, and systemd holding the units on the disk (a daemon-reload that exits 0 may load nothing).
        unverified = [] if failed or reload_failed else not_in_place(system, entries)
        complete = not failed and not reload_failed and not unverified
        if complete:
            out.say(f'已核对：备份中的 {len(entries)} 个文件的 sha256、权限和属主都已在原位，systemd 已载入磁盘上的单元')
        healthy = after_restore(system, out)
        ended = utc()
        on_disk = 'rolling-back' if changing or finishing else result
        note_result(manifest, 'rolled-back' if complete else 'rollback-failed', ended)
        manifest['rolled_back'] = ended
        try:
            write_manifest(system, logical, manifest)
            unrecorded = ''
        except FAILURES as exc:
            unrecorded = str(exc)
        system.event(f'rollback from {logical}: '
                     + ('failed: ' + '; '.join(filter(None, failed + [reload_failed] + unverified)) if not complete
                        else 'files restored' if pending else 'systemd reloaded' if stale else 'checked in place')
                     + ('; finished an interrupted rollback' if finishing else '')
                     + (f'; closed the {result} record' if closing and not finishing and complete else '')
                     + (f'; result not recorded: {unrecorded}' if unrecorded else ''),
                     syslog.LOG_WARNING if not complete or not healthy or unrecorded else syslog.LOG_INFO)
        if not complete:
            report_put_back(out, failed, reload_failed, logical, unverified)
            if unrecorded:
                out.say(f'（清单结果也没能更新：{unrecorded}；它仍是 {on_disk}）')
            return 1
        if unrecorded:
            out.say(f'文件和 systemd 已核对，但无法在 {logical / MANIFEST} 中记下结果（{unrecorded}）：清单结果仍是 '
                    f'{on_disk}，--check 和 --install 仍会拒绝。排除原因后再执行一次：sudo python3 -I {SCRIPT} --rollback '
                    f'{logical}（文件已在原位，只核对并记下结果）')
            return 1
        if closing and not finishing:
            out.say(f'已在 {logical / MANIFEST} 记下 rolled-back（原为 {result}）：--check 和 --install 不再因这份备份拒绝')
        out.say('回滚完成：代理保持 OFF，网络和服务没有改动。' if healthy else
                '文件已恢复，但恢复后的检查不正常；请执行 xq_proxystatus 查看。')
        return 0 if healthy else 1
    finally:
        save_log(system, logical, out)


def safe_source_digest(path):
    """SHA256 of regular file `path` opened without following symlinks or blocking on FIFOs; else None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        hasher = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return None
    finally:
        os.close(fd)


def backup_revision_label(name, sha256_hex, system):
    known = RELEASES.get(name, {}).get(sha256_hex)
    if known:
        return known
    if safe_source_digest(system.source / name) == sha256_hex:
        return f'本目录版本 ({sha256_hex[:12]}…)'
    return f'{sha256_hex[:12]}…'


def backup_span(entries, system):
    """Source -> target revision summary for a verified upgrade backup."""
    preferred = next((entry for entry in entries if entry.name == 'xq-proxyctl'), entries[0])
    before = backup_revision_label(preferred.name, digest(preferred.new), system)
    after = backup_revision_label(preferred.name, preferred.installed, system)
    return f'{before} → {after}'


def inspect_install_backup(system, logical):
    """Validate a first-install backup directory made by install.py; returns a one-line summary."""
    if logical.parent != BACKUPS or not INSTALL_BACKUP_NAME.fullmatch(logical.name):
        raise RuntimeError(f'{logical} 名称不符合首次安装备份格式')
    fd = open_dir(system, logical)
    os.close(fd)
    manifest_found = inspect(system, logical / INSTALL_MANIFEST)
    if manifest_found is None:
        raise RuntimeError(f'缺少 {INSTALL_MANIFEST}')
    problem = metadata_problem(logical / INSTALL_MANIFEST, manifest_found.mode, manifest_found.uid,
                               manifest_found.gid, None, system.root_ids()[0])
    if problem:
        raise RuntimeError(problem)
    try:
        record = json.loads(manifest_found.data)
    except ValueError:
        raise RuntimeError(f'{INSTALL_MANIFEST} 不是有效的 JSON') from None
    if not isinstance(record, dict):
        raise RuntimeError(f'{INSTALL_MANIFEST} 不是 JSON 对象')
    user = record.get('user')
    existed = record.get('bashrc_existed')
    boot_ok = record.get('boot_unit_enabled')
    rc_ok = record.get('bashrc_updated')
    hashes = record.get('source_sha256')
    # install.py writes completed only after its last check (the core's autostart, after enabling the
    # boot unit); records from before 2026-12-09 have no such field.
    completed = record.get('completed')
    if (not isinstance(user, str) or not user or not isinstance(existed, bool)
            or not isinstance(boot_ok, bool) or not isinstance(rc_ok, bool) or not isinstance(hashes, dict)
            or 'completed' in record and not isinstance(completed, bool) or completed and not (boot_ok and rc_ok)):
        raise RuntimeError(f'{INSTALL_MANIFEST} 字段不完整或类型异常')
    bashrc_found = inspect(system, logical / 'bashrc')
    if bashrc_found is None:
        raise RuntimeError('缺少 bashrc 备份副本')
    problem = metadata_problem(logical / 'bashrc', bashrc_found.mode, bashrc_found.uid,
                               bashrc_found.gid, None, system.root_ids()[0])
    if problem:
        raise RuntimeError(problem)
    if not existed and bashrc_found.data != b'':
        raise RuntimeError('bashrc_existed 为 false，但 bashrc 副本非空')
    ctl_hash = hashes.get('xq-proxyctl')
    rev = (backup_revision_label('xq-proxyctl', ctl_hash, system)
           if isinstance(ctl_hash, str) and re.fullmatch(r'[0-9a-f]{64}', ctl_hash) else '未知版本')
    if completed is None:
        status = ('首次安装完成' if boot_ok and rc_ok else '首次安装中断（未全部完成）') + \
            '（旧版 install.py 的记录没有完成标记，按开机复位单元和 .bashrc 推断）'
    else:
        status = '首次安装完成' if completed else '首次安装中断（未全部完成）'
    rc_note = '含原 .bashrc 备份' if existed else '安装前无 .bashrc（空副本）'
    return f'账号 {user}，安装版本 {rev}，{rc_note}，状态：{status}（仅首次安装记录，不可作为 --rollback 目标）'


def list_backups(system, out):
    """Read-only inventory of /var/backups/xq-proxy-*: separates upgrade backups from initial-install
    records and reports any corrupt or unknown entry as unverifiable without touching anything."""
    try:
        fd = open_dir(system, BACKUPS)
    except FileNotFoundError:
        raise RuntimeError(f'缺少 {BACKUPS}') from None
    try:
        names = sorted(name for name in os.listdir(fd) if name.startswith('xq-proxy-'))
    finally:
        os.close(fd)
    upgrade_names = [name for name in names if name.startswith(BACKUP_PREFIX)]
    install_names = [name for name in names if name.startswith(INSTALL_BACKUP_PREFIX)]
    other_names = [name for name in names if name not in upgrade_names and name not in install_names]
    bad = 0
    out.say(f'备份根目录：{BACKUPS}（升级备份 {len(upgrade_names)} 个，首次安装备份 {len(install_names)} 个'
            + (f'，其他异常条目 {len(other_names)} 个' if other_names else '') + '）')
    if not names:
        out.say('未发现任何 xq-proxy 备份目录。')
        return 0
    if upgrade_names:
        out.say('升级备份（供 --rollback 使用）：')
        parsed_upgrades = []
        for name in upgrade_names:
            logical = BACKUPS / name
            try:
                manifest, entries = load_backup(system, logical)
                result = manifest.get('result')
                if not isinstance(result, str) or result not in MANIFEST_RESULTS:
                    raise RuntimeError(f'清单记录了未知结果 {result!r}')
                if not entries:
                    raise RuntimeError('清单中没有受管文件记录')
                parsed_upgrades.append((logical, manifest, entries, result))
            except FAILURES as exc:
                parsed_upgrades.append((logical, None, None, exc))
        installed_paths = [loc for loc, _, _, res in parsed_upgrades if res == 'installed']
        for logical, manifest, entries, result in parsed_upgrades:
            if manifest is None:
                bad += 1
                out.say(f'  {logical}')
                out.say(f'    结果：无法核验 — {result}')
                continue
            raw_created = manifest.get('created')
            created = raw_created if isinstance(raw_created, str) and raw_created else '?'
            extra_time = ''
            rb_done = manifest.get('rolled_back')
            rb_start = manifest.get('rollback_started')
            inst_done = manifest.get('installed')
            if result == 'rolled-back' and isinstance(rb_done, str) and rb_done:
                extra_time = f'，回滚于 {rb_done}'
            elif result == 'rolling-back' and isinstance(rb_start, str) and rb_start:
                extra_time = f'，回滚开始于 {rb_start}'
            elif result == 'installed' and isinstance(inst_done, str) and inst_done:
                extra_time = f'，完成于 {inst_done}'
            elif result == 'rollback-failed' and isinstance(rb_done, str) and rb_done:
                extra_time = f'，回滚结束于 {rb_done}'
            files_note = ', '.join(entry.name for entry in entries)
            result_desc = MANIFEST_RESULTS[result]
            if result == 'installed' and len(installed_paths) > 1 and logical != installed_paths[-1]:
                result_desc = '升级完成（多步升级的较早备份；如需回退请按从新到旧顺序先回滚后续备份）'
            history = manifest.get('history')
            earlier = [item.get('result') for item in history if isinstance(item, dict)] if isinstance(history, list) else []
            closed = [item for item in earlier if item in ('rollback-failed', 'restore-failed')]
            if result == 'rolled-back' and closed:
                result_desc += f'（此前为 {closed[-1]}，经 --rollback 核对后收尾）'
            out.say(f'  {logical}')
            out.say(f'    时间：{created}{extra_time} | 版本：{backup_span(entries, system)} | '
                    f'文件：{files_note} | 结果：{result} — {result_desc}')
    if install_names:
        out.say('首次安装备份（install.py 建立，单列备查，不可作为 --rollback 目标）：')
        for name in install_names:
            logical = BACKUPS / name
            try:
                summary = inspect_install_backup(system, logical)
                out.say(f'  {logical}')
                out.say(f'    {summary}')
            except FAILURES as exc:
                bad += 1
                out.say(f'  {logical}')
                out.say(f'    结果：无法核验 — {exc}')
    if other_names:
        out.say('未知 xq-proxy 条目：')
        for name in other_names:
            bad += 1
            out.say(f'  {BACKUPS / name}')
            out.say('    结果：无法核验 — 名称既不属于升级备份，也不属于首次安装备份')
    out.say('说明：最终能否回滚以 --rollback 自身的干净 OFF 检查和已安装文件校验为准；本工具不做自动清理。')
    return 1 if bad else 0


# ---- command line

def run_action(system, args):
    out = Output()
    if args.list:
        return list_backups(system, out)
    if args.rollback:
        return rollback(system, args.rollback, out)
    plan = examine(system, system.source, args.user)
    describe(plan, out)
    if plan.refused():
        # An open record is finished by its --rollback, newest first, which itself needs a clean OFF.
        records = [backup for backup, _, changed in reversed(plan.records) if not changed]
        guidance(out, '升级', plan.blockers(), on=(plan.needed or bool(records)) and plan.on,
                 residue=plan.residue if plan.needed or records else [],
                 then=[f'sudo python3 -I {SCRIPT} --rollback {backup}' for backup in records]
                 + [f'sudo python3 -I {SCRIPT} --check', f'sudo python3 -I {SCRIPT} --install'],
                 leftovers_off=clears_leftovers(system, {digest(data) for name, data in plan.sources.items()
                                                         if name == 'xq-proxyctl'}))
        return 1
    if not plan.needed:
        out.say('已是本目录的版本，无需升级。')
        return 0
    if args.check:
        out.say('检查通过，未改动任何东西。' + (f'执行升级：sudo python3 -I {SCRIPT} --install'
                                         if plan.changes or plan.reload else
                                         f'文件已是本目录的版本；补做上次升级的验证：sudo python3 -I {SCRIPT} --install'))
        return 0
    return install(system, plan, out)


def main(argv=None, *, system=None):
    parser = argparse.ArgumentParser(description='把已安装的 WSL 全流量代理原地升级为本目录的版本。',
                                     epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true', help='只读检查并打印升级计划，不改动任何东西')
    action.add_argument('--list', action='store_true', help='只读列出升级备份与首次安装备份及其核验状态')
    action.add_argument('--install', action='store_true', help='在干净的 OFF 下备份、原子替换并验证；失败时自动恢复')
    action.add_argument('--rollback', metavar='备份目录', help='把 --install 留下的备份放回原位（同样只在干净的 OFF 下）')
    parser.add_argument('--user', help='proxy.bash 所属的普通账号；默认取 SUDO_USER')
    parser.add_argument('--root', metavar='目录', help='仅供离线测试：所有绝对路径加此前缀，命令由测试注入')
    args = parser.parse_args(argv)
    if system is None:
        system = System(args.root)
    if system.root is None and system.euid() != 0:
        shown(NEED_ROOT, sys.stderr)
        return 1
    try:
        return run_action(system, args)
    except FAILURES as exc:
        shown('xq-proxy upgrade: ' + (str(exc) if isinstance(exc, RuntimeError) else f'{type(exc).__name__}: {exc}'),
              sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
