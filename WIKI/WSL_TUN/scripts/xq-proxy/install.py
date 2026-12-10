#!/usr/bin/python3 -I
"""Install the archived XQ proxy on a fresh WSL2 NAT distribution; starts OFF.

    sudo python3 -I install.py --check      # read-only: prerequisites, conflicts, kernel probes
    sudo python3 -I install.py              # the same checks, then the installation

No downloads, proxy traffic, network configuration, or credentials are performed here.
Run with sudo after installing dependencies, including conntrack. --check is read-only:
the kernel probes are nft --check runs and a routing probe in a throwaway network
namespace, which vanishes with its process; the host's network is never changed.
A machine that already runs this scheme is refused (see upgrade.py instead).

Files are written as upgrade.py writes them. Each directory on the way is opened without
following a symbolic link, and must be root's alone or, from the target account's home
down, that account's alone. A new file is created exclusively beside its final name, given
its owner and mode through its own descriptor, flushed, and renamed over the name; a new
directory gets its owner and mode through a descriptor too. Nothing in the home is changed
or read by its path as root, so a process of the account cannot redirect a write of this
script to another file.

upgrade.py executes this file for the checks a revision needs of the machine: loading it
defines constants and functions only.
"""
import sys
sys.dont_write_bytecode = True

import argparse
import ast
import contextlib
import errno
import grp
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shlex
import shutil
import stat
import subprocess

VERSION = '1.14.4'
SERVICE_USER = 'xq-proxy'
SERVICE = 'xq-proxy.service'
UNITS = (SERVICE, 'xq-proxy-boot.service')
CONTROLLER = Path('/usr/local/sbin/xq-proxyctl')
UNIT_DIR = Path('/etc/systemd/system')
STATE = Path('/var/lib/xq-proxy')
CONFIG = Path('/etc/xq-proxy')
BACKUPS = Path('/var/backups')
# Read only; tests/test_install.py points them at files of its own to run preflight() offline.
CORE = Path('/usr/bin/sing-box')
TUN_DEVICE = Path('/dev/net/tun')
RESOLVER = Path('/etc/resolv.conf')
SOURCE = Path(__file__).resolve().parent
SAFE_PATH = '/usr/sbin:/usr/bin:/sbin:/bin'
# Nothing of the caller's environment or working directory reaches a command.
ENV = {'PATH': SAFE_PATH, 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
SYSCTL = Path('/proc/sys/net')
# The tools the controller runs by these names of its own, at these absolute paths.
CONTROLLER_TOOLS = ('IP', 'NFT', 'SS', 'SYSTEMCTL', 'RUNUSER', 'PYTHON', 'CONNTRACK')
# The core unit's capabilities: the DNS entry is a privileged port, which the core must bind.
CORE_CAPABILITIES = ('CAP_NET_ADMIN', 'CAP_NET_RAW', 'CAP_NET_BIND_SERVICE')
# The controller as the core unit runs it, as root (+): prepare before the core starts, attach
# once it runs. systemd shows each command of these, with its flags, in the property + 'Ex'.
CORE_HOOKS = (('ExecStartPre', 'prepare'), ('ExecStartPost', 'attach'))
# Read only: the network namespace of this process, and the init it has to share it with.
NETNS = Path('/proc/self/ns/net')
PID1 = Path('/proc/1')
# The control lock of every controller before the one with a root-only lock directory.
LEGACY_LOCK = Path('/run/lock/xq-proxy.lock')
# Every file written, and every file of the home read, is reached from here one directory
# at a time; tests/test_install.py moves it to a temporary tree.
ROOT = Path('/')
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
SOURCE_BLOCK = '''\n# XQ WSL TUN controls: loading functions does not enable the proxy.
if [ -r "$HOME/.config/xq/proxy.bash" ]; then
  . "$HOME/.config/xq/proxy.bash"
fi
'''


def command(name, *args, check=True, data=None):
    executable = shutil.which(name, path=SAFE_PATH)
    if not executable:
        raise RuntimeError(f'Missing command: {name}')
    result = subprocess.run([executable, *args], input=data, text=True, capture_output=True,
                            timeout=30, env=ENV, cwd='/', close_fds=True)
    if check and result.returncode:
        raise RuntimeError(f'{name} {" ".join(args)} failed: {result.stderr.strip()}')
    return result


def lexists(path):
    return os.path.lexists(path)


def listing(what, name, *args, key=None):
    """What a listing command prints as JSON: a list of objects (with `key`, the list under that
    key of the object printed). Output that is empty, or not that, is refused: no check may pass
    on a listing it could not read, nor end in a traceback. Read-only, before any change."""
    shown = ' '.join((name, *args))
    output = command(name, *args).stdout
    if not output.strip():
        raise RuntimeError(f'{shown} printed nothing, so {what} cannot be checked; refused before any change.')
    try:
        value = json.loads(output)
        if key is not None:
            value = value[key]
    except (ValueError, KeyError, TypeError):
        value = None
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise RuntimeError(f'{shown} printed no JSON ' + (f'object with a list of objects under "{key}"' if key else
                                                           'list of objects')
                           + f' ({output.strip()[:80]!r}), so {what} cannot be checked; refused before any change.')
    return value


# ---- files: reached without symbolic links, writable only by whom they should be

def owner(info, where):
    """The owner of an opened file; tests/test_install.py replaces this."""
    return info.st_uid, info.st_gid


def chown(fd, uid, gid, where):
    """Give an opened file its owner; tests/test_install.py replaces this."""
    os.fchown(fd, uid, gid)


def unsafe(info, where, account=None):
    """Why `info` can be changed by someone other than root (or, in the account's home, that account); else ''."""
    uid, gid = owner(info, where)
    mode = stat.S_IMODE(info.st_mode)
    if account is None:
        if uid != 0:
            return f'{where} is not owned by root'
        if mode & 0o022:
            return f'{where} is writable by others than root (mode {mode:04o})'
        return ''
    if uid != account.pw_uid:
        return f'{where} is not owned by {account.pw_name}'
    if mode & 0o002 or (mode & 0o020 and gid != account.pw_gid):
        return f'{where} is writable by other users (mode {mode:04o})'
    return ''


def open_dir(logical, account=None):
    """A descriptor of directory `logical`, reached from ROOT without following a symbolic link.

    Each directory on the way must be owned by root and writable by root alone or, from
    the account's home downwards, owned by the account and writable by no other user.
    FileNotFoundError when one is missing; RuntimeError when one cannot be trusted.
    """
    logical = Path(logical)
    if not logical.is_absolute() or '..' in logical.parts:
        raise RuntimeError(f'{logical} is not a plain absolute path; refused')
    home = Path(account.pw_dir) if account is not None else None
    fd = os.open(ROOT, DIRECTORY)
    try:
        where = Path('/')
        for part in ('', *logical.parts[1:]):
            if part:
                where = where / part
                try:
                    child = os.open(part, DIRECTORY, dir_fd=fd)
                except FileNotFoundError:
                    raise
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise RuntimeError(f'{where} is a symbolic link or not a directory; refused') from None
                    raise RuntimeError(f'Cannot open {where}: {exc.strerror}') from None
                os.close(fd)
                fd = child
            below_home = home is not None and (where == home or home in where.parents)
            problem = unsafe(os.fstat(fd), where, account if below_home else None)
            if problem:
                raise RuntimeError(problem + '; refused')
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_file(logical, account=None):
    """(content, stat) of the regular file at `logical`, read through the one descriptor that
    was checked, or None when it does not exist. A symbolic link is refused, never followed."""
    logical = Path(logical)
    try:
        directory = open_dir(logical.parent, account)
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
                raise RuntimeError(f'{logical} is a symbolic link; refused') from None
            raise RuntimeError(f'Cannot read {logical}: {exc.strerror}') from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError(f'{logical} is not a regular file; refused')
            chunks = []
            while chunk := os.read(fd, 1 << 20):
                chunks.append(chunk)
            return b''.join(chunks), info
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def write_file(logical, data, mode, uid=0, gid=0, account=None):
    """Create or replace `logical` atomically: a new file in the same directory, created
    exclusively, written and flushed with its final owner and mode, renamed over the name,
    then the directory flushed. The name must then hold that very file; one swapped in
    meanwhile is refused (and was never followed)."""
    logical = Path(logical)
    directory = open_dir(logical.parent, account)
    try:
        temp = f'.{logical.name}.install-{secrets.token_hex(6)}'
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                     dir_fd=directory)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                chown(fd, uid, gid, logical)
                os.fchmod(fd, mode)
                os.fsync(fd)
                written = os.fstat(fd)
            finally:
                os.close(fd)
            os.replace(temp, logical.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=directory)
            raise
        os.fsync(directory)
        now = os.stat(logical.name, dir_fd=directory, follow_symlinks=False)
        if (now.st_dev, now.st_ino) != (written.st_dev, written.st_ino):
            raise RuntimeError(f'{logical} was replaced by something else while it was written; refused')
    finally:
        os.close(directory)


def make_directory(logical, mode, uid=0, gid=0, account=None, *, keep=True):
    """Create directory `logical` in its existing parent; its owner and then its mode are set
    through a descriptor opened without following a link. An existing directory keeps its
    owner, and its mode as well unless keep is false. True when it was created here."""
    logical = Path(logical)
    parent = open_dir(logical.parent, account)
    try:
        try:
            os.mkdir(logical.name, 0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            created = False
        try:
            fd = os.open(logical.name, DIRECTORY, dir_fd=parent)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise RuntimeError(f'{logical} is a symbolic link or not a directory; refused') from None
            raise RuntimeError(f'Cannot open {logical}: {exc.strerror}') from None
        try:
            if created:
                chown(fd, uid, gid, logical)
            if created or not keep:
                os.fchmod(fd, mode)
        finally:
            os.close(fd)
        if created:
            os.fsync(parent)
        return created
    finally:
        os.close(parent)


def backup_directory():
    """A new 0700 root directory below /var/backups for the original .bashrc and the record."""
    parent = open_dir(BACKUPS)
    try:
        for _ in range(16):
            name = f'xq-proxy-before-install-{secrets.token_hex(4)}'
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError(f'Cannot create a backup directory below {BACKUPS}.')
        fd = os.open(name, DIRECTORY, dir_fd=parent)
        try:
            chown(fd, 0, 0, BACKUPS / name)
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
        os.fsync(parent)
    finally:
        os.close(parent)
    return BACKUPS / name


def read_bashrc(account, target_home):
    """The account's ~/.bashrc as (content, mode), or (b'', None) when there is none.

    Read through one descriptor opened without following a link: it must be a regular
    file owned by the account, and what is read is the file that was checked."""
    bashrc = target_home / '.bashrc'
    try:
        found = read_file(bashrc, account)
    except RuntimeError as exc:
        raise RuntimeError('Existing .bashrc must be a normal file owned by the target account; '
                           f'merge symlinked dotfiles manually ({exc}).') from None
    if found is None:
        return b'', None
    data, info = found
    if owner(info, bashrc)[0] != account.pw_uid:
        raise RuntimeError('Existing .bashrc must be a normal file owned by the target account; '
                           'merge symlinked dotfiles manually.')
    return data, stat.S_IMODE(info.st_mode)


def directory_issue(account, target_home):
    """Why a directory this installation writes in cannot be trusted, or None. Where root's
    files go, each directory on the way must be root's alone; the home, and ~/.config and
    ~/.config/xq where they exist, the account's alone, below directories only root can change."""
    for directory in (CONTROLLER.parent, UNIT_DIR, BACKUPS, CONFIG.parent, STATE.parent):
        try:
            os.close(open_dir(directory))
        except FileNotFoundError:
            return f'Missing system directory: {directory}'
        except RuntimeError as exc:
            return f'Unsafe system directory: {exc}.'
    try:
        os.close(open_dir(target_home, account))
    except FileNotFoundError:
        return f'Target home {target_home} does not exist.'
    except RuntimeError as exc:
        return ('Target home must be a normal directory owned by the target account, '
                f'below directories only root can change: {exc}.')
    for directory in (target_home / '.config', target_home / '.config/xq'):
        try:
            os.close(open_dir(directory, account))
        except FileNotFoundError:
            break               # created by the installation, for the account
        except RuntimeError as exc:
            return f'User configuration directory is not an owned normal directory: {directory} ({exc}).'
    return None


def target_account():
    username = os.environ.get('SUDO_USER')
    if not username or username == 'root':
        if os.geteuid() != 0:
            username = pwd.getpwuid(os.getuid()).pw_name
        else:
            raise RuntimeError('Run from the intended non-root account with sudo; SUDO_USER is required.')
    account = pwd.getpwnam(username)
    if account.pw_uid == 0 or not account.pw_dir.startswith('/'):
        raise RuntimeError('Target must be a non-root Linux account with an absolute home directory.')
    return account, Path(account.pw_dir)


def unit_capability_issue(text):
    """Why a core unit's text would not let the core bind the DNS entry, or None.

    Each of AmbientCapabilities and CapabilityBoundingSet is set once, without inversion
    or reset, to a list that names every capability the core needs.
    """
    for key in ('AmbientCapabilities', 'CapabilityBoundingSet'):
        values = re.findall(rf'^{key}=(.*)$', text, re.M)
        if len(values) != 1 or values[0].strip().startswith('~'):
            return f'{SERVICE} must set {key}= exactly once, as a plain list'
        missing = [name for name in CORE_CAPABILITIES if name not in values[0].split()]
        if missing:
            return f'{SERVICE} {key}= lacks ' + ' '.join(missing)
    return None


def unit_hook_issue(text):
    """Why a core unit's text does not run the controller as ON needs it, or None.

    Each of ExecStartPre and ExecStartPost is set once, to the controller's prepare and attach,
    as root (+) and without '-', which would let the core run when either fails: attach gives
    the core its routes only for the start prepare recorded.
    """
    for key, action in CORE_HOOKS:
        if [value.strip() for value in re.findall(rf'^{key}=(.*)$', text, re.M)] != [f'+{CONTROLLER} {action}']:
            return f'{SERVICE} must set {key}= exactly once, to +{CONTROLLER} {action}'
    return None


def read_sources():
    result = {}
    for name in ('xq-proxyctl', *UNITS, 'proxy.bash'):
        path = SOURCE / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f'Missing or symlinked companion file: {path}')
        result[name] = path.read_bytes()
    ast.parse(result['xq-proxyctl'].decode(), filename='xq-proxyctl')
    command('bash', '-n', data=result['proxy.bash'].decode())
    boot = result['xq-proxy-boot.service'].decode()
    if ('ExecStart=/usr/local/sbin/xq-proxyctl boot-off' not in boot
            or 'ConditionPathExists=' in boot or '\nRestart=' in boot):
        raise RuntimeError('The archived boot unit is not the expected unconditional startup-OFF version.')
    issue = unit_capability_issue(result[SERVICE].decode())
    if issue:
        raise RuntimeError(f'The archived core unit cannot bind the DNS entry: {issue}.')
    issue = unit_hook_issue(result[SERVICE].decode())
    if issue:
        raise RuntimeError(f'The archived core unit does not record and attach the core\'s start: {issue}.')
    return result


def tracks_conntrack(value):
    """True if an nft JSON expression reads or sets a conntrack mark or zone."""
    if isinstance(value, dict):
        ct = value.get('ct')
        if isinstance(ct, dict) and ct.get('key') in ('mark', 'zone'):
            return True
        return any(tracks_conntrack(item) for item in value.values())
    return isinstance(value, list) and any(tracks_conntrack(item) for item in value)


def controller_scope(controller):
    """The archived controller's constants and functions, from its own source.

    Executing the module only defines constants and functions; its main() runs only as
    __main__. The checks below take the DNS entry, the tools' paths, the rules and routes
    and the resolver reading from it, so they cannot drift from what ON does.
    """
    scope = {'__name__': 'xq_install_probe'}
    try:
        exec(compile(controller, 'xq-proxyctl', 'exec'), scope)
    except Exception as exc:
        raise RuntimeError(f'Cannot load the archived controller: {exc}') from None
    return scope


def guard_probes(controller, gateway, interface, probe_table):
    """Render both guards the controller loads: ON, and the OFF shutdown stage.

    The controller's own guard_text is used so the probe cannot drift from what ON
    installs. Each text is renamed to a separate table for nft --check.
    """
    header = 'table inet xq_proxy {\n'
    probes = []
    try:
        scope = controller_scope(controller)
        for dns_active in (True, False):
            text = scope['guard_text']({'uid': 0, 'host': gateway, 'interface': interface},
                                       dns_active=dns_active)
            if not text.startswith(header):
                raise ValueError('unexpected table header')
            probes.append(f'table inet {probe_table} {{\n' + text[len(header):])
    except Exception as exc:
        raise RuntimeError(f'Cannot render the archived controller guard for the kernel probe: {exc}') from None
    return probes


def missing_tools(scope, where=None):
    """The tools the controller runs by its own absolute paths, never through PATH, that are
    not there: conntrack among them, without which OFF cannot remove its own DNS mappings.
    `where` maps a tool's path to the file to look at (upgrade.py's offline --root)."""
    missing = []
    for name in CONTROLLER_TOOLS:
        path = scope[name]
        found = where(path) if where is not None else path
        if not os.path.isabs(path) or not os.path.isfile(found) or not os.access(found, os.X_OK):
            missing.append(path + (' (package conntrack)' if name == 'CONNTRACK' else ''))
    return missing


def routing_probe(scope, ipv6=True):
    """The command that adds the controller's rules and resident routes in a throwaway
    network namespace: what the kernel must accept for ON (rules by input device,
    destination, UID range, and transport and port, unreachable ones among them; a
    blackhole and an unreachable route in the controller's table). The namespace and
    everything in it vanish with the command; the host's routing is never touched."""
    ip = scope['IP']
    lines = [[ip, '-4', 'route', 'add', *scope['BLACKHOLE'], 'table', scope['TABLE']]]
    if ipv6:
        lines.append([ip, '-6', 'route', 'add', *scope['UNREACHABLE'], 'table', scope['TABLE']])
    for family, priority, selector in scope['wanted_rules']({'uid': 0}):
        if family == '-4' or ipv6:
            lines.append([ip, family, 'rule', 'add', 'pref', str(priority), *selector])
    script = 'set -e\n' + ''.join(shlex.join(line) + '\n' for line in lines)
    return ['unshare', '--net', '--', '/bin/sh', '-c', script]


def port_threshold(sysctl=SYSCTL):
    """net.ipv4.ip_unprivileged_port_start, or None on a kernel without it. Raises OSError or
    ValueError when it is there but cannot be read as a number."""
    try:
        return int((sysctl / 'ipv4' / 'ip_unprivileged_port_start').read_text())
    except FileNotFoundError:
        return None         # kernels without this sysctl reserve every port below 1024


def threshold_issue(port, sysctl=SYSCTL):
    """Why any user could bind the DNS entry port, or None: ip_unprivileged_port_start."""
    try:
        start = port_threshold(sysctl)
    except (OSError, ValueError) as exc:
        return f'Cannot read net.ipv4.ip_unprivileged_port_start ({exc}).'
    if start is None or start > port:
        return None
    return (f'net.ipv4.ip_unprivileged_port_start is {start}: any user could bind the DNS entry '
            f'127.0.0.1:{port}. Restore a value above {port} (the kernel default is 1024) first.')


def listener_command(port):
    """ss listing every TCP and UDP socket that listens on `port`, with its process."""
    return ['ss', '-H', '-l', '-n', '-t', '-u', '-p', 'sport', '=', f':{port}']


def listeners(output):
    """The listening sockets of a listener_command() run, one line each."""
    return [' '.join(line.split()) for line in output.splitlines() if line.strip()]


def default_gateway(routes):
    """The physical IPv4 default route ON takes as its upstream, from `ip -j -4 route show
    table main`: (gateway, interface), or None when there is none."""
    defaults = [r for r in routes if r.get('dst') == 'default' and r.get('gateway') and r.get('dev')]
    if not defaults:
        return None
    selected = min(defaults, key=lambda route: route.get('metric', 0))
    return str(ipaddress.IPv4Address(selected['gateway'])), selected['dev']


# The resolver the controllers before 2026-11-14 wrote while ON: under their header, the TUN's far
# address as the nameserver. The controller no longer recognises it; this check is its own, and finds
# it as the controller did (stale_nameservers()) and as glibc reads it (2026-12-10, revision F).
STALE_HEADER = b'# Managed by xq-proxy'
STALE_TUN_DNS = '172.30.255.2'


def stale_nameservers(data):
    """Every nameserver word of resolv.conf data, read loosely as the controller read it until
    revision F: each line up to its first '#', split at any whitespace. Not what glibc asks."""
    result = []
    for line in data.decode(errors='replace').splitlines():
        fields = line.split('#', 1)[0].split()
        if len(fields) >= 2 and fields[0] == 'nameserver':
            result.append(fields[1])
    return result


def resolver_issue(scope, data):
    """What keeps the current resolver from being a normal OFF DNS that ON can take over,
    read as glibc reads it (the controller's own reading), or None."""
    found, _ = scope['resolver_config'](data)
    if (STALE_HEADER in data or STALE_TUN_DNS in stale_nameservers(data)
            or any(str(scope['taken_over'](address)) == STALE_TUN_DNS for address, _ in found)):
        return 'Stale XQ TUN DNS found. Restore the original resolver with the previous setup before installing.'
    used = found[:scope['MAXNS']]
    if not used:
        return 'The current resolver has no nameserver glibc accepts; establish normal OFF DNS first.'
    if any(address.is_unspecified or address.is_multicast for address, _ in used):
        return 'The current resolver contains an unusable nameserver address.'
    if not any(scope['taken_over'](address) for address, _ in used):
        return (f'glibc asks no IPv4 nameserver among the first {scope["MAXNS"]} of the current resolver; '
                'ON intercepts IPv4 DNS only and blocks IPv6. Establish normal IPv4 OFF DNS first.')
    return None


def deployment_paths(target_home, scope):
    """Everything an earlier deployment of this scheme leaves: any of them is a conflict."""
    targets = [CONTROLLER, target_home / '.config/xq/proxy.bash',
               scope['RUNTIME'], scope['LOCK_DIR'], LEGACY_LOCK]
    for name in (*UNITS, 'xq-proxy-health.service', 'xq-proxy-health.timer'):
        targets.extend((UNIT_DIR / name, UNIT_DIR / (name + '.d'),
                        UNIT_DIR / 'multi-user.target.wants' / name,
                        UNIT_DIR / 'timers.target.wants' / name))
    return targets


def loaded_unit_issue():
    """Why the core unit, as systemd has loaded it, would not let the core bind the DNS entry, or None."""
    shown = command('systemctl', 'show', '--property=AmbientCapabilities',
                    '--property=CapabilityBoundingSet', SERVICE, check=False)
    if shown.returncode:
        return f'systemctl show {SERVICE} failed: {shown.stderr.strip()}'
    if not shown.stdout.strip():
        return f'systemctl show {SERVICE} printed nothing'
    values = dict(line.split('=', 1) for line in shown.stdout.splitlines() if '=' in line)
    for key in ('AmbientCapabilities', 'CapabilityBoundingSet'):
        missing = [name for name in CORE_CAPABILITIES if name.lower() not in values.get(key, '').split()]
        if missing:
            return f'the loaded {SERVICE} {key} lacks ' + ' '.join(missing)
    return None


def privileged_hook(value, action):
    """Whether one command of an Exec*Ex property, as systemctl show prints it ('{ path=… ;
    argv[]=… ; flags=… ; …}'), is the controller's action, run as root (+), its failure the start's."""
    match = re.match(r'\{ path=(\S*) ; argv\[\]=(.*?) ; flags=(.*?) ; ', value)
    if not match:
        return False
    flags = match.group(3).split()
    return (match.group(1) == str(CONTROLLER) and match.group(2) == f'{CONTROLLER} {action}'
            and 'privileged' in flags and 'ignore-failure' not in flags)


def loaded_hook_issue():
    """Why the core unit, as systemd has loaded it, does not run the controller as ON needs it,
    or None: prepare and attach as root (+), neither of them allowed to fail, and nothing newer
    on disk than what is loaded. Only the Ex properties show the + of a command; systemctl show
    prints one once per command it holds, and not at all without one."""
    shown = command('systemctl', 'show', '--property=NeedDaemonReload',
                    *(f'--property={key}Ex' for key, _ in CORE_HOOKS), SERVICE, check=False)
    if shown.returncode:
        return f'systemctl show {SERVICE} failed: {shown.stderr.strip()}'
    if not shown.stdout.strip():
        return f'systemctl show {SERVICE} printed nothing'
    values = {}
    for line in shown.stdout.splitlines():
        name, separator, value = line.partition('=')
        if separator:
            values.setdefault(name, []).append(value)
    for key, action in CORE_HOOKS:
        if not any(privileged_hook(value, action) for value in values.get(key + 'Ex', [])):
            return f'the loaded {SERVICE} does not run {key}=+{CONTROLLER} {action} as root'
    reload = values.get('NeedDaemonReload', ['unknown'])[-1]
    if reload != 'no':
        return f'the loaded {SERVICE} is older than its file (NeedDaemonReload={reload})'
    return None


def host_issue():
    """Why this is not the system the installation is for, or None: PID 1 must be systemd, and
    this process in its network namespace, which the firewall and routing checks look at and
    systemd starts the proxy in. Two processes share one when their ns/net has the same device
    and inode; under unshare --pid --mount-proc, PID 1 is that namespace's own init."""
    try:
        if (PID1 / 'comm').read_text().strip() != 'systemd':
            return 'PID 1 must be systemd. Configure WSL systemd and fully restart the distribution first.'
        here, host = os.stat(NETNS), os.stat(PID1 / 'ns' / 'net')
    except OSError as exc:
        return f'Cannot compare this process with PID 1 ({exc}).'
    if (here.st_dev, here.st_ino) != (host.st_dev, host.st_ino):
        return ('Not in the network namespace of PID 1: the firewall and routing checks would not see the '
                'network systemd starts the proxy in. Run the installer in the distribution itself.')
    return None


def reserved_issue(scope, family, rules):
    """Why the rules of a family, as ip -N -j lists them, keep the controller's ON from adding its
    own there, or None: any rule at a priority it reserves for that family, as its ON judges it."""
    reserved = scope['RESERVED'][family]
    busy = sorted({rule['priority'] for rule in rules if rule.get('priority') in reserved})
    if not busy:
        return None
    return (f'Reserved policy routing priority is already in use ({family}: ' + ', '.join(map(str, busy))
            + '; reserved: ' + ', '.join(scope['priority_ranges'](reserved)) + ').')


def preflight():
    if os.geteuid() != 0:
        raise RuntimeError('Use sudo for --check as well, so firewall and routing checks are reliable.')
    account, target_home = target_account()
    release = platform.release().lower()
    if 'microsoft' not in release or 'wsl2' not in release:
        raise RuntimeError('This installer requires standard WSL2; it is not a general VPS installer.')
    issue = host_issue()
    if issue:
        raise RuntimeError(issue)
    required = ('bash', 'python3', 'curl', 'ip', 'ss', 'nft', 'runuser', 'useradd', 'unshare',
                'systemctl', 'systemd-analyze', 'wslinfo', 'sing-box')
    missing = [name for name in required if not shutil.which(name, path=SAFE_PATH)]
    if missing:
        raise RuntimeError('Install prerequisites first; missing: ' + ', '.join(missing))
    sources = read_sources()
    scope = controller_scope(sources['xq-proxyctl'])
    missing = missing_tools(scope)
    if missing:
        raise RuntimeError('Install prerequisites first; the controller runs these by their absolute paths, '
                           'missing: ' + ', '.join(missing))
    mode = command('wslinfo', '--networking-mode').stdout.strip().lower()
    if not mode:
        raise RuntimeError('wslinfo --networking-mode printed nothing, so WSL NAT networking cannot be confirmed; '
                           'refused before any change.')
    if mode != 'nat':
        raise RuntimeError(f'This archived controller expects WSL NAT networking, not {mode} networking.')
    tun = TUN_DEVICE
    if not tun.exists() or not stat.S_ISCHR(tun.stat().st_mode):
        raise RuntimeError(f'{TUN_DEVICE} must be an available character device.')
    if not CORE.is_file():
        raise RuntimeError(f'Install the official package with its binary at {CORE}.')
    version = command(str(CORE), 'version').stdout
    first = version.strip().splitlines()[0].strip() if version.strip() else ''
    if first != f'sing-box version {VERSION}' or 'with_gvisor' not in version:
        raise RuntimeError(f'This bundle was validated with official sing-box {VERSION} including with_gvisor; '
                           f'{CORE} version printed ' + (repr(first) if first else 'nothing') + '.')
    dns_port = scope['DNS_PORT']
    issue = threshold_issue(dns_port)
    if issue:
        raise RuntimeError(issue)

    resolver = RESOLVER
    resolved_resolver = resolver.resolve(strict=True)
    if not resolved_resolver.is_file():
        raise RuntimeError('The current resolver must resolve to a readable regular file.')
    issue = resolver_issue(scope, resolver.read_bytes())
    if issue:
        raise RuntimeError(issue)

    conflicts = [str(p) for p in deployment_paths(target_home, scope) if lexists(p)]
    if conflicts:
        raise RuntimeError('Fresh installation only; existing files must be reviewed manually: ' + ', '.join(conflicts))
    issue = directory_issue(account, target_home)
    if issue:
        raise RuntimeError(issue)
    for directory in (CONFIG, STATE):
        if lexists(directory):
            if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
                raise RuntimeError(f'Existing nonempty or unsafe directory: {directory}')
            if directory.stat().st_uid != 0:
                raise RuntimeError(f'System directory must be owned by root: {directory}')
    for name, lookup in ((SERVICE_USER, pwd.getpwnam), (SERVICE_USER, grp.getgrnam)):
        try:
            lookup(name)
        except KeyError:
            continue
        raise RuntimeError('An xq-proxy account or group already exists; inspect previous installation before proceeding.')
    for unit in UNITS:
        # systemd names a unit it has no file of 'not-found'; no answer is no sign of its absence.
        result = command('systemctl', 'show', unit, '-p', 'LoadState', '--value', check=False)
        state = result.stdout.strip()
        if result.returncode or not state:
            raise RuntimeError(f'Cannot read whether systemd knows {unit} (systemctl show -p LoadState printed '
                               + (repr(state) if state else 'nothing')
                               + (f', exit {result.returncode}: {result.stderr.strip()}' if result.returncode else '')
                               + '); refused before any change.')
        if state != 'not-found':
            raise RuntimeError(f'Existing systemd unit: {unit}')
    if (command('systemctl', 'is-active', '--quiet', 'sing-box.service', check=False).returncode == 0
            or command('systemctl', 'is-enabled', 'sing-box.service', check=False).stdout.strip()
            in ('enabled', 'enabled-runtime', 'linked', 'linked-runtime')):
        raise RuntimeError('The stock sing-box.service is active/enabled. Resolve that separate setup first.')

    nft = listing('the nftables ruleset', 'nft', '-j', 'list', 'ruleset', key='nftables')
    for item in nft:
        table = item.get('table')
        if isinstance(table, dict) and table.get('name') in ('xq_proxy', 'xq_proxy_validation'):
            raise RuntimeError('Existing XQ firewall state; use its original OFF/recovery procedure first.')
    # Same rule as the controller's ON check: it owns conntrack zone 20262, the DNS mark
    # bit 0x02000000 and the core-connection mark bit 0x04000000, which any other ct
    # mark/zone rule may touch.
    for item in nft:
        rule = item.get('rule')
        if isinstance(rule, dict) and tracks_conntrack(rule.get('expr')):
            raise RuntimeError('Another nftables rule uses conntrack mark/zone; the controller refuses to '
                               f'share DNS zone {scope["DNS_ZONE"]}, mark 0x02000000 and core mark 0x04000000 with it.')
    links = listing('the network interfaces', 'ip', '-j', 'link', 'show')
    if any(link.get('ifname') == 'xq-tun' for link in links):
        raise RuntimeError('Existing xq-tun interface; no network changes were made.')
    ipv6 = (SYSCTL / 'ipv6').is_dir()     # a kernel booted with ipv6.disable=1 has no IPv6 rules at all
    for family in ('-4', '-6') if ipv6 else ('-4',):
        issue = reserved_issue(scope, family, listing(f'the {family} policy routing rules',
                                                      'ip', '-N', '-j', family, 'rule', 'show'))
        if issue:
            raise RuntimeError(issue)
        routes = listing(f'the {family} routes', 'ip', '-N', '-j', family, 'route', 'show', 'table', 'all')
        if any(str(route.get('table')) == scope['TABLE'] for route in routes):
            raise RuntimeError(f'Routing table {scope["TABLE"]} is already in use.')
    routes = listing('the main IPv4 routing table', 'ip', '-j', '-4', 'route', 'show', 'table', 'main')
    upstream = default_gateway(routes)
    if upstream is None:
        raise RuntimeError('No physical IPv4 default gateway was found.')
    gateway, interface = upstream
    info = listing(f'the interface {interface}', 'ip', '-j', 'link', 'show', 'dev', interface)
    if not info or 'UP' not in info[0].get('flags', []) or info[0].get('mtu', 0) < 1280:
        raise RuntimeError('The physical default-route interface must be UP with MTU at least 1280.')
    for route in routes:
        destination = route.get('dst', 'default')
        if destination != 'default' and ipaddress.ip_network(destination, strict=False).overlaps(scope['SUBNET']):
            raise RuntimeError('The reserved TUN subnet 172.30.255.0/30 overlaps an existing route.')

    # The controller's ON refuses an occupied DNS zone or DNS entry port before any
    # change. A fresh installation owns neither, so both must be unused now.
    zone = command(scope['CONNTRACK'], '-L', '-f', 'ipv4', '--zone', str(scope['DNS_ZONE']), check=False)
    if zone.returncode:
        raise RuntimeError(f'Cannot list conntrack zone {scope["DNS_ZONE"]}; ctnetlink with zone filtering is '
                           'required: ' + zone.stderr.strip())
    if zone.stdout.strip():
        raise RuntimeError(f'Conntrack zone {scope["DNS_ZONE"]} already has entries; the DNS interception needs it unused.')
    found = listeners(command(*listener_command(dns_port)).stdout)
    if found:
        raise RuntimeError(f'TCP/UDP port {dns_port} is already in use; the controller needs '
                           f'127.0.0.1:{dns_port} for its DNS entry: ' + '; '.join(found))

    # Kernel validation only: --check never installs these deliberately separate tables.
    # ON needs a raw-priority conntrack zone chain, a ct mark set in the mangle-priority
    # output chain and inet output NAT to the DNS entry; the OFF shutdown stage rejects
    # new DNS in the raw-priority chain instead.
    probe_table = f'xq_install_probe_{os.getpid()}'
    for guard_probe in guard_probes(sources['xq-proxyctl'], gateway, interface, probe_table):
        try:
            command('nft', '--check', '-f', '-', data=guard_probe)
        except RuntimeError as exc:
            raise RuntimeError('Kernel/nftables cannot load the controller guard (conntrack zone/mark, '
                               'raw-priority chain, inet output NAT, address interval sets, routing header and '
                               f'IP option matches): {exc}') from None
    # The rules and resident routes ON adds, in a network namespace of their own.
    try:
        command(*routing_probe(scope, ipv6))
    except RuntimeError as exc:
        raise RuntimeError('The kernel cannot hold the controller\'s routing (iif, to, uidrange, ipproto/dport and '
                           'unreachable rules; blackhole and unreachable routes in table '
                           f'{scope["TABLE"]}): {exc}') from None

    original, _ = read_bashrc(account, target_home)
    if re.search(rb'xq_proxy(?:on|off|status)|_xq_proxy|xq-proxyctl|\.config/xq/proxy\.bash', original):
        raise RuntimeError('Existing XQ function or loader found in .bashrc; do not append a second implementation.')
    updated = original + SOURCE_BLOCK.encode()
    command('bash', '-n', data=updated.decode())
    return account, target_home, sources, original, updated, dns_port


def install(account, target_home, sources, original, updated):
    bashrc = target_home / '.bashrc'
    _, found_mode = read_bashrc(account, target_home)
    bash_mode = 0o644 if found_mode is None else found_mode
    backup = backup_directory()
    record = {'user': account.pw_name, 'home': str(target_home),
              'bashrc_existed': found_mode is not None, 'bashrc_mode': bash_mode,
              'created_files': [], 'created_directories': [], 'created_user': False,
              'boot_unit_enabled': False, 'bashrc_updated': False, 'completed': False,
              'source_sha256': {name: hashlib.sha256(data).hexdigest() for name, data in sources.items()}}
    write_file(backup / 'bashrc', original, 0o600)

    def save_record():
        write_file(backup / 'installation.json', (json.dumps(record, indent=2) + '\n').encode(), 0o600)

    def directory(path, mode, uid=0, gid=0, owner_account=None, keep=True):
        if make_directory(path, mode, uid, gid, owner_account, keep=keep):
            record['created_directories'].append(str(path))
            save_record()

    try:
        save_record()
        command('useradd', '--system', '--user-group', '--no-create-home', '--home-dir',
                '/nonexistent', '--shell', '/usr/sbin/nologin', SERVICE_USER)
        record['created_user'] = True
        save_record()
        # An empty root directory found here gets the mode too.
        directory(CONFIG, 0o755, keep=False)
        directory(STATE, 0o700, keep=False)
        for name, destination, mode in (
                ('xq-proxyctl', CONTROLLER, 0o755),
                *((name, UNIT_DIR / name, 0o644) for name in UNITS)):
            write_file(destination, sources[name], mode)
            record['created_files'].append(str(destination))
            save_record()
        command('systemd-analyze', 'verify', *(str(UNIT_DIR / name) for name in UNITS))
        uid, gid = account.pw_uid, account.pw_gid
        directory(target_home / '.config', 0o755, uid, gid, account)
        directory(target_home / '.config/xq', 0o755, uid, gid, account)
        library = target_home / '.config/xq/proxy.bash'
        write_file(library, sources['proxy.bash'], 0o644, uid, gid, account)
        record['created_files'].append(str(library))
        save_record()
        # Refuse to replace a concurrently changed user file.
        if read_bashrc(account, target_home)[0] != original:
            raise RuntimeError('.bashrc changed during installation; no replacement performed.')
        write_file(bashrc, updated, bash_mode, uid, gid, account)
        record['bashrc_updated'] = True
        save_record()
        installed, _ = read_bashrc(account, target_home)
        if installed != updated:
            raise RuntimeError('.bashrc changed right after its replacement; inspect it before using the switch.')
        command('bash', '-n', data=installed.decode())
        command('systemctl', 'daemon-reload')
        # What ON checks before its first change: systemd gives the core the capability for its
        # entry, and runs the controller's prepare and attach as root around it.
        issue = loaded_unit_issue() or loaded_hook_issue()
        if issue:
            raise RuntimeError(f'Unexpected core unit after daemon-reload ({issue}); inspect systemd before using the switch.')
        # Enable only the one-time OFF reset. No --now: installation never changes networking.
        command('systemctl', 'enable', 'xq-proxy-boot.service')
        record['boot_unit_enabled'] = True
        save_record()
        autostart = command('systemctl', 'is-enabled', SERVICE, check=False).stdout.strip()
        if autostart != 'disabled':
            raise RuntimeError(f'Unexpected core autostart state ({autostart or "systemctl is-enabled printed nothing"}); '
                               'inspect systemd before using the switch.')
        # Only now, after the last check: upgrade.py --list reports the installation complete from this.
        record['completed'] = True
        save_record()
        print(f'Installed for {account.pw_name}. Backup and manifest: {backup}')
        print('Current mode: OFF. No TUN was started; DNS, routes and firewall were not changed.')
        print('Open a new Bash terminal, or run: source ~/.bashrc')
        print('Then use xq_proxystatus; run xq_proxyon only when ready to enable WSL-wide routing '
              '(public destinations through the TUN, private ranges direct).')
        print('Recovery entry: sudo /usr/local/sbin/xq-proxyctl off')
        print('Controller log: sudo journalctl -t xq-proxyctl -n 80 --no-pager')
    except Exception:
        with contextlib.suppress(Exception):
            save_record()
        print(f'Installation stopped. No ON command was run. Inspect partial-file manifest: {backup}/installation.json', file=sys.stderr)
        print('The original .bashrc is backed up there. Review partial files before retrying; this is a fresh-install-only helper.', file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='read-only prerequisite and conflict checks; no installation')
    args = parser.parse_args()
    account, target_home, sources, original, updated, dns_port = preflight()
    print(f'Preflight PASS: WSL2 NAT, systemd, TUN, sing-box {VERSION}, conntrack, DNS interception guard, '
          f'routing; privileged DNS entry port {dns_port}; no XQ, DNS port or conntrack mark/zone conflicts.')
    print(f'Machine architecture: {platform.machine()}')
    print(f'Target account: {account.pw_name}; home: {target_home}')
    if args.check:
        print('Read-only check complete. Karing reachability is checked separately in the guide.')
        return
    install(account, target_home, sources, original, updated)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
