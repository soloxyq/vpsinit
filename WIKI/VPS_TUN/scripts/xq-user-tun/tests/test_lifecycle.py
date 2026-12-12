#!/usr/bin/python3 -I
"""Offline lifecycle regressions: the real controller against a fake kernel.

No root, no network, no process. FakeKernel answers only the exact commands
listed in it and fails the test on any other one; its exit codes, output shapes
and error texts were taken from the real tools in a disposable network
namespace. Sockets and subprocess are replaced, and every path the controller
opens is redirected into a temporary directory.

    python3 -I tests/test_lifecycle.py

To see which of these tests an older controller fails, copy this file into that
package's tests/ directory and add --legacy-queries: the three query forms that
only the controller before 2026-11-15 used are then answered as well.
"""
import contextlib
import errno
import hashlib
import io
import json
import os
import pathlib
import socket
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.dont_write_bytecode = True
LEGACY_QUERIES = '--legacy-queries' in sys.argv
if LEGACY_QUERIES:
    sys.argv.remove('--legacy-queries')

BASE = pathlib.Path(__file__).resolve().parents[1]
CODE = compile((BASE / 'xq-user-proxyctl').read_text(), str(BASE / 'xq-user-proxyctl'), 'exec')
OWNER = SimpleNamespace(name='alice', uid=23456, gid=23457)
UPSTREAM = ('203.0.113.25', 1080)
SERVICE = 'xq-user-proxy.service'
TABLE = 'xq_user_proxy'
RTABLE = '20261'
TUN = 'xq-utun'
ZONE = 20261
DNS_MARK = 0x20000000
OWNER_MARK = 0x10000000
FAMILIES = ('-4', '-6')
TOOLS = {'/usr/sbin/ip': 'ip', '/usr/sbin/nft': 'nft',
         '/usr/sbin/conntrack': 'conntrack', '/usr/bin/systemctl': 'systemctl',
         '/usr/local/lib/xq-user-proxy/bin/sing-box': 'core'}
# The address for which the controller asks the kernel where the owner's public traffic goes.
PROBE = '1.1.1.1'
# The only routes and the only rule the controller may ever write.
TUN_ROUTE = ('default', 'dev', TUN, 'metric', '10')
BLACKHOLE = ('blackhole', 'default', 'metric', '32760')
UNREACHABLE = ('unreachable', 'default', 'metric', '32760')
OWNED_ROUTES = {'-4': (TUN_ROUTE, BLACKHOLE), '-6': (UNREACHABLE,)}
OWN_RULE = ('pref', '18410', 'fwmark', '0x40000000/0x40000000', 'lookup', RTABLE)
OWN_RULE_JSON = {'priority': 18410, 'src': 'all', 'fwmark': '0x40000000',
                 'fwmask': '0x40000000', 'table': RTABLE}
# `ip -N` prints these names as numbers (linux/rtnetlink.h).
NUMBERS = {'type': {'blackhole': '6', 'unreachable': '7', 'local': '2', 'broadcast': '3'},
           'table': {'local': '255', 'main': '254', 'default': '253'},
           'protocol': {'kernel': '2', 'static': '4'},
           'scope': {'host': '254', 'link': '253'}}
HOST_ROUTES = {
    '-4': [{'dst': 'default', 'gateway': '203.0.113.1', 'dev': 'eth0', 'protocol': 'static', 'flags': []},
           {'dst': '203.0.113.0/24', 'dev': 'eth0', 'protocol': 'kernel', 'scope': 'link',
            'prefsrc': '203.0.113.77', 'flags': []},
           {'type': 'local', 'dst': '127.0.0.0/8', 'dev': 'lo', 'table': 'local', 'protocol': 'kernel',
            'scope': 'host', 'prefsrc': '127.0.0.1', 'flags': []},
           {'type': 'broadcast', 'dst': '127.255.255.255', 'dev': 'lo', 'table': 'local',
            'protocol': 'kernel', 'scope': 'link', 'prefsrc': '127.0.0.1', 'flags': []},
           {'type': 'local', 'dst': '203.0.113.77', 'dev': 'eth0', 'table': 'local', 'protocol': 'kernel',
            'scope': 'host', 'prefsrc': '203.0.113.77', 'flags': []}],
    '-6': [{'type': 'local', 'dst': '::1', 'dev': 'lo', 'table': 'local', 'protocol': 'kernel',
            'metric': 0, 'flags': [], 'pref': 'medium'}],
}
DELETE_TABLE = f'delete table inet {TABLE}\n'
METAINFO = {'metainfo': {'version': '1.0.9', 'release_name': 'Old Doc Yak #3', 'json_schema_version': 1}}
JOB_FAILED = (f'Job for {SERVICE} failed because the control process exited with error code.\n'
              f'See "systemctl status {SERVICE}" and "journalctl -xeu {SERVICE}" for details.\n')
# systemd 249 once a unit has been started StartLimitBurst= times within StartLimitIntervalSec=.
START_LIMIT_HIT = (f'Job for {SERVICE} failed because start of the service was attempted too often.\n'
                   f'See "systemctl status {SERVICE}" and "journalctl -xeu {SERVICE}" for details.\n'
                   f'To force a start use "systemctl reset-failed {SERVICE}"\n'
                   f'followed by "systemctl start {SERVICE}" again.\n')
# What main() turns into "exit 1"; anything else is a bug in the controller.
REFUSALS = (RuntimeError, OSError, ValueError, KeyError)
LEGACY_PORT = str(1000 + 53)
# The SOCKS5 request for the core's DoH server, and the upstream's success answer (bound to 0.0.0.0:0).
CONNECT = b'\x05\x01\x00\x01' + socket.inet_aton(PROBE) + (443).to_bytes(2, 'big')
CONNECTED = b'\x05\x00\x00\x01' + bytes(6)
CORE_PATH = '/usr/local/lib/xq-user-proxy/bin/sing-box'


def numeric(route):
    return {key: NUMBERS.get(key, {}).get(value, value) if isinstance(value, str) else value
            for key, value in route.items()}


def route_of(shape):
    return {'kind': shape[0] if shape[0] in ('blackhole', 'unreachable') else 'unicast', 'dst': 'default',
            'dev': shape[shape.index('dev') + 1] if 'dev' in shape else None,
            'metric': int(shape[shape.index('metric') + 1])}


def changes_host(argv):
    tool, rest = argv[0], argv[1:]
    return (tool == 'ip' and any(word in rest for word in ('replace', 'add', 'del'))
            or tool == 'nft' and ('delete' in rest or rest == ('-f', '-'))
            or tool == 'conntrack' and '-D' in rest
            or tool == 'systemctl' and rest[0] in ('start', 'stop', 'reset-failed'))


def chains(text):
    """Map each chain of a guard text to its stripped, non-empty lines."""
    result, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('chain ') and line.endswith('{'):
            current = result.setdefault(line.split()[1], [])
        elif line == '}':
            current = None
        elif line and current is not None:
            current.append(line)
    return result


def emptied(text):
    """A guard text as `nft flush table` leaves it: its sets and chains stay, every rule goes."""
    kept, chain = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('chain '):
            chain = True
        elif stripped == '}':
            chain = False
        elif chain and not stripped.startswith('type '):
            continue
        kept.append(line)
    return '\n'.join(kept) + '\n'


# How the rules on record stop being the ones loaded, behind the controller's back.
LOSSES = {
    'table deleted': lambda kernel: setattr(kernel, 'table', None),                                   # nft flush ruleset
    'rules emptied': lambda kernel: kernel.load_table(emptied(kernel.table)),                         # nft flush table
    'a rule changed': lambda kernel: kernel.load_table(kernel.table.replace('counter drop', 'counter accept')),
}
# What on() adds to its reason when it stops with the rules that only block loaded: the state, what that state
# does not cover, and the two ways out.
STOPPED_BLOCKING = (f'。防直连规则停在只阻断、不转发的形态：{OWNER.name} 新发起的公网访问被阻断，不是直连'
                    '（规则缺失期间已经建立的连接、交给共享解析服务的名称查询不在此列）。'
                    '处理好这一项之后请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭')
# How check, status and the unit's hooks begin while the rules on record only block: an on() may still be
# running, or have stopped, failed or been refused.
PENDING = '开启尚未完成（xq_proxyon 正在执行，或上一次中断、失败或被拒绝）：'


class Crash(BaseException):
    """The controller process dies right after a step took effect."""


class Injector:
    """Numbers every step the controller takes and can break exactly one of them.

    A step is a command or a write of the controller's own files. 'fail' makes
    the step fail without effect; 'crash' lets it take effect and then kills
    the controller.
    """

    def __init__(self):
        self.count, self.fired = 0, None
        self._match, self._mode = None, None

    def at(self, offset, mode):
        target = self.count + offset
        self._match, self._mode, self.fired = (lambda index, label: index == target), mode, None

    def when(self, predicate, mode):
        self._match, self._mode, self.fired = (lambda index, label: predicate(label)), mode, None

    def step(self, label):
        index, self.count = self.count, self.count + 1
        if self._match and self.fired is None and self._match(index, label):
            self.fired = label
            return self._mode
        return None


class NoHostAccess:
    """Replaces a host-facing module: any use fails the test instead of escaping."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attribute):
        raise AssertionError(f'offline test attempted {self._name}.{attribute}')


class Box:
    """A private directory standing in for the root of the file system."""

    def __init__(self, root):
        self.root = str(root)

    def inside(self, path):
        path = os.fspath(path)
        if path == self.root or path.startswith(self.root + '/'):
            return path
        if not path.startswith('/'):
            raise AssertionError('controller used a relative path: ' + path)
        return self.root + path


class BoxPath(type(pathlib.Path())):
    """Path as the controller gets it: its writes and unlinks are injectable steps."""
    step = None

    def write_text(self, data, *args, **kwargs):
        mode = BoxPath.step(('write', self.name))
        if mode == 'fail':
            raise OSError(errno.EIO, 'injected failure', str(self))
        result = super().write_text(data, *args, **kwargs)
        if mode == 'crash':
            raise Crash('after writing ' + self.name)
        return result

    def unlink(self, missing_ok=False):
        mode = BoxPath.step(('unlink', self.name))
        if mode == 'fail':
            raise OSError(errno.EIO, 'injected failure', str(self))
        super().unlink(missing_ok=missing_ok)
        if mode == 'crash':
            raise Crash('after removing ' + self.name)


class BoxOS:
    """os as the controller gets it: the functions it needs, every path inside the box."""
    O_RDWR, O_CREAT, O_NOFOLLOW, O_CLOEXEC, X_OK = os.O_RDWR, os.O_CREAT, os.O_NOFOLLOW, os.O_CLOEXEC, os.X_OK
    close, fdopen, fsync = staticmethod(os.close), staticmethod(os.fdopen), staticmethod(os.fsync)

    def __init__(self, box):
        self._inside = box.inside
        self.path = SimpleNamespace(exists=lambda path: os.path.exists(box.inside(path)),
                                    isfile=lambda path: os.path.isfile(box.inside(path)),
                                    lexists=lambda path: os.path.lexists(box.inside(path)))

    def open(self, path, flags, mode=0o777):
        return os.open(self._inside(path), flags, mode)

    def chmod(self, path, mode):
        return os.chmod(self._inside(path), mode)

    def replace(self, source, target):
        return os.replace(self._inside(source), self._inside(target))

    def unlink(self, path):
        return os.unlink(self._inside(path))

    def access(self, path, mode):
        return os.access(self._inside(path), mode)

    def readlink(self, path):
        return os.readlink(self._inside(path))

    def stat(self, path):
        if path == '/proc/self/ns/net':
            return SimpleNamespace(st_dev=4, st_ino=4026531840)
        return os.stat(self._inside(path))

    def __getattr__(self, attribute):
        raise AssertionError(f'offline test: controller used os.{attribute}')


class FakeSockets:
    """socket as the controller gets it: parsing is real, binding is only recorded, the upstream is made up."""
    AF_INET, AF_INET6 = socket.AF_INET, socket.AF_INET6
    SOCK_STREAM, SOCK_DGRAM = socket.SOCK_STREAM, socket.SOCK_DGRAM
    SOL_SOCKET, SO_REUSEADDR = socket.SOL_SOCKET, socket.SO_REUSEADDR
    inet_aton, inet_pton = staticmethod(socket.inet_aton), staticmethod(socket.inet_pton)
    inet_ntop = staticmethod(socket.inet_ntop)

    def __init__(self):
        self.binds, self.bind_error = [], None
        self.options = []                      # (kind, level, option, value) set before a bind
        self.connections = []                  # (address, timeout) of every connection asked for
        self.sent = b''                        # what the upstream has been sent on them
        self.answer = [b'\x05\x00', CONNECTED]  # what it sends back, read by read; an exception is raised
        self.connect_error = None
        self.timeouts = []                     # what the controller set on the connection, in order

    def socket(self, family, kind):
        return FakeSocket(self, family, kind)

    def create_connection(self, address, timeout):
        self.connections.append((address, timeout))
        if self.connect_error:
            raise self.connect_error
        return FakeLink(self)

    def __getattr__(self, attribute):
        raise AssertionError(f'offline test attempted socket.{attribute}')


class FakeTLS:
    """ssl as the controller gets it: records the name of every session asked for; `error` fails the handshake."""

    def __init__(self):
        self.names, self.error = [], None

    def create_default_context(self):
        return self

    def wrap_socket(self, link, server_hostname):
        self.names.append(server_hostname)
        if self.error:
            raise self.error
        # 2026-12-09 (VPS #8): what the upstream sent and the controller left unread would be taken for
        # the server's first TLS record, as a real handshake does, and fail it.
        if any(link.parts):
            raise OSError('[SSL: WRONG_VERSION_NUMBER] wrong version number')     # ssl.SSLError is one
        return link

    def __getattr__(self, attribute):
        raise AssertionError(f'offline test attempted ssl.{attribute}')


class FakeLink:
    """A connection to the upstream."""

    def __init__(self, owner):
        self.owner, self.parts = owner, list(owner.answer)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, seconds):
        self.owner.timeouts.append(seconds)

    def sendall(self, data):
        self.owner.sent += data

    def recv(self, size):
        part = self.parts.pop(0) if self.parts else b''
        if isinstance(part, Exception):
            raise part
        if len(part) > size:
            self.parts.insert(0, part[size:])
        return part[:size]


class FakeSocket:
    def __init__(self, owner, family, kind):
        self.owner, self.family, self.kind = owner, family, kind

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def setsockopt(self, level, option, value):
        self.owner.options.append((self.kind, level, option, value))

    def bind(self, address):
        self.owner.binds.append((self.family, self.kind, address))
        if self.owner.bind_error:
            raise self.owner.bind_error


class FakeKernel:
    """The host as the controller sees it through ip, nft, conntrack and systemctl."""

    def __init__(self, box, injector):
        self.box, self.injector = box, injector
        self.calls, self.writes = [], []       # every command; those that change the host
        self.wording = 'real'                  # 'other': error texts only say "failed"
        self.legacy = LEGACY_QUERIES
        self.table, self.handle = None, 0      # text of inet xq_user_proxy; None = absent
        self.foreign_ruleset = ''              # other tables in `nft list ruleset`
        self.rules = {'-4': [], '-6': []}      # policy rules besides the kernel's three
        self.routes = {'-4': [], '-6': []}     # routes in table 20261
        self.fib = {'-4': False, '-6': False}  # the table exists once it has held a route
        self.links = {'lo', 'eth0'}
        self.addresses = {'lo': [('127.0.0.1', 8)], 'eth0': [('203.0.113.77', 24)]}
        self.core = False                      # unit active; the TUN exists exactly as long
        self.clock = 0.0                       # seconds the controller has paused: the only time that passes
        self.up_delay = 0                      # the core sets its new TUN up this long after the address; None: never
        self.up_at = None                      # the clock reading from which the TUN is up
        self.carrier = True                    # the core holds the TUN's queue; False: UP without LOWER_UP
        self.tun_addresses = [('172.30.254.1', 32)]   # what the core gives its TUN
        self.journal = []                      # why ExecStartPre or ExecStartPost failed, as systemd logs it
        self.flows = []                        # conntrack entries as (mark, zone)
        self.conntrack_error = None            # (exit code, stderr) for every conntrack call
        self.vanishing = 0                     # deletes that meet an entry gone since their dump
        self.delete_refused = False            # every delete fails and removes nothing
        self.denied = set()                    # 'route' / 'rule': netlink answers EPERM
        self.nscd = False
        self.start_error = False               # ExecStartPre or the core itself fails
        self.before = None                     # called with each command before it is answered
        self.prepare = self.attach = None      # the unit's ExecStartPre and ExecStartPost
        self.marker = None                     # the unit's ConditionPathExists
        self.starting = None                   # called between ExecStartPre and the core's own start
        # StartLimitBurst=5 in StartLimitIntervalSec=60. The clock stands still here: every start since
        # the last reset-failed is within the interval. A start skipped by its condition does not count.
        self.start_burst, self.starts = 5, 0
        self.main_extra = []                   # further routes in the host's main table
        self.diverted = None                   # device where a rule ahead of the controller's sends marked packets
        self.diverted_from = {}                # the same for packets with a given source address
        self.unrouted = False                  # the host has no default route
        self.core_complaint = None             # why `sing-box check` does not accept the configuration

    def run(self, args, *, check=True, data=None, timeout=30):
        if args[0] not in TOOLS:
            raise AssertionError('Unexpected program; no process was run: ' + repr(args))
        argv = (TOOLS[args[0]], *args[1:])
        mode = self.injector.step(argv)
        self.calls.append(argv)
        if changes_host(argv):
            self.writes.append(argv)
        if mode == 'fail':
            code, out, err = 1, '', 'injected failure\n'
        else:
            if self.before:
                self.before(argv)
            answer = getattr(self, 'answer_' + argv[0])(argv[1:], data)
            if answer is None:
                raise AssertionError('Unexpected command; no process was run: ' + ' '.join(argv))
            code, out, err = answer
            if mode == 'crash':
                raise Crash('after ' + ' '.join(argv))
        if check and code:
            raise RuntimeError(' '.join(args) + ': ' + err.strip())
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)

    def say(self, text):
        return text if self.wording == 'real' else '操作失败（本地化的消息）\n'

    # ip

    def rule_dump(self, family, as_numbers):
        table = (lambda name: NUMBERS['table'][name]) if as_numbers else (lambda name: name)
        tail = [{'priority': 32767, 'src': 'all', 'table': table('default')}] if family == '-4' else []
        return ([{'priority': 0, 'src': 'all', 'table': table('local')}]
                + [dict(rule) for rule in self.rules[family]]
                + [{'priority': 32766, 'src': 'all', 'table': table('main')}] + tail)

    def route_dump(self, family, as_numbers, own_table_only=False):
        items = []
        for route in self.routes[family]:
            item = {}
            if route['kind'] != 'unicast':
                item['type'] = route['kind']
            item['dst'] = route['dst']
            device = route['dev'] or ('lo' if route['kind'] == 'unreachable' else None)
            if device:
                item['dev'] = device
            if not own_table_only:
                item['table'] = RTABLE
            if route['kind'] == 'unicast':
                item['scope'] = 'link'
            if route['metric'] is not None:
                item['metric'] = route['metric']
            item['flags'] = []
            if family == '-6':
                item['pref'] = 'medium'
            items.append(item)
        if not own_table_only:
            items += HOST_ROUTES[family]
        return [numeric(item) for item in items] if as_numbers else items

    def tun_up(self):
        return TUN in self.links and self.up_at is not None and self.clock >= self.up_at

    def link_flags(self, name):
        """As ip prints them: UP once the link is up, LOWER_UP while it is up with a carrier."""
        if name == TUN:
            if self.tun_up() and not self.carrier:
                return ['NO-CARRIER', 'POINTOPOINT', 'MULTICAST', 'NOARP', 'UP']
            return ['POINTOPOINT', 'MULTICAST', 'NOARP'] + (['UP', 'LOWER_UP'] if self.tun_up() else [])
        return (['LOOPBACK'] if name == 'lo' else ['BROADCAST', 'MULTICAST']) + ['UP', 'LOWER_UP']

    def tun_listing(self):
        """`ip -j -4 address show dev xq-utun` as iproute2 5.15 prints it, before and after the link is up."""
        up = self.tun_up()
        return [{'ifindex': 7, 'ifname': TUN, 'flags': self.link_flags(TUN), 'mtu': 1280,
                 'qdisc': 'fq_codel' if up else 'noop', 'operstate': 'UNKNOWN' if up and self.carrier else 'DOWN',
                 'group': 'default', 'txqlen': 500,
                 'addr_info': [{'family': 'inet', 'local': local, 'prefixlen': length, 'scope': 'global',
                                'label': TUN, 'valid_life_time': 4294967295, 'preferred_life_time': 4294967295}
                               for local, length in self.tun_addresses]}] if self.tun_addresses else []

    def route_write(self, family, action, shape):
        route = route_of(shape)
        if route['dev'] and route['dev'] not in self.links:
            return 1, '', self.say(f'Cannot find device "{route["dev"]}"\n')
        if 'route' in self.denied:
            return 2, '', self.say('RTNETLINK answers: Operation not permitted\n')
        if action == 'replace' and route['dev'] == TUN and not self.tun_up():
            # The kernel tests IFF_UP of the device; a missing carrier would not matter.
            return 2, '', self.say('Error: Device for nexthop is not up.\n')
        table = self.routes[family]
        if action == 'replace':
            table[:] = [r for r in table if (r['dst'], r['metric']) != (route['dst'], route['metric'])] + [route]
            self.fib[family] = True
            return 0, '', ''
        if not self.fib[family]:
            return 2, '', self.say('Error: FIB table does not exist.\n')
        if route not in table:
            return 2, '', self.say('RTNETLINK answers: No such process\n')
        table.remove(route)
        return 0, '', ''

    def rule_write(self, family, action):
        if 'rule' in self.denied:
            return 2, '', self.say('RTNETLINK answers: Operation not permitted\n')
        present = OWN_RULE_JSON in self.rules[family]
        if action == 'add':
            if present:
                return 2, '', self.say('RTNETLINK answers: File exists\n')
            self.rules[family].append(dict(OWN_RULE_JSON))
        else:
            if not present:
                return 2, '', self.say('RTNETLINK answers: No such file or directory\n')
            self.rules[family].remove(OWN_RULE_JSON)
        return 0, '', ''

    def path(self, selectors):
        """`ip route get` for the probe: the owner's first lookup, or that of its marked packet."""
        source = None
        if selectors == ('uid', str(OWNER.uid)):
            if self.unrouted:
                return 2, '', self.say('RTNETLINK answers: Network is unreachable\n')
            return 0, json.dumps([dict(dst=PROBE, gateway='203.0.113.1', dev='eth0', prefsrc='203.0.113.77',
                                       flags=[], uid=OWNER.uid, cache=[])]) + '\n', ''
        if selectors[:1] == ('from',):
            source, selectors = selectors[1], selectors[2:]
        return self.marked_path(source) if selectors == ('mark', '0x40000000') else None

    def marked_path(self, source):
        """Where the kernel sends a packet with the route mark: the first rule whose table has a route for it."""
        def by(device, table=None):
            return 0, json.dumps([dict({'dst': PROBE, 'dev': device}, **({'table': table} if table else {}),
                                       **({'from': source} if source else {}),
                                       flags=[], mark=0x40000000, uid=0, cache=[])]) + '\n', ''
        if self.diverted or source in self.diverted_from:
            return by(self.diverted or self.diverted_from[source], '52')
        if OWN_RULE_JSON in self.rules['-4']:
            for route in sorted(self.routes['-4'], key=lambda route: route['metric']):
                return by(route['dev'], RTABLE) if route['kind'] == 'unicast' else \
                    (2, '', self.say('RTNETLINK answers: Invalid argument\n'))     # a blackhole
        return by('eth0')

    def answer_core(self, a, data):
        if a == ('check', '--disable-color', '-c', self.box.inside('/etc/xq-user-proxy/sing-box.json')):
            return (1, '', f'FATAL[0000] {self.core_complaint}\n') if self.core_complaint else (0, '', '')
        return None

    def answer_ip(self, a, data):
        missing = (1, '', self.say(f'Device "{TUN}" does not exist.\n'))
        if a[:2] == ('-N', '-j') and len(a) > 2 and a[2] in FAMILIES:
            if a[3:] == ('rule', 'show'):
                return 0, json.dumps(self.rule_dump(a[2], True)) + '\n', ''
            if a[3:] == ('route', 'show', 'table', 'all'):
                return 0, json.dumps(self.route_dump(a[2], True)) + '\n', ''
        if a[:1] == ('-j',) and a[1:2] in (('-4',), ('-6',)) and a[2:] == ('route', 'show', 'table', 'all'):
            return 0, json.dumps(self.route_dump(a[1], False)) + '\n', ''
        if a == ('-j', '-4', 'route', 'show', 'table', 'main'):
            return 0, json.dumps(HOST_ROUTES['-4'][:2] + self.main_extra) + '\n', ''
        if a[:5] == ('-j', '-4', 'route', 'get', PROBE):
            return self.path(a[5:])
        if a == ('-j', '-4', 'route', 'get', UPSTREAM[0]):
            return 0, json.dumps([{'dst': UPSTREAM[0], 'gateway': '203.0.113.1', 'dev': 'eth0',
                                   'prefsrc': '203.0.113.77', 'flags': [], 'uid': 0, 'cache': []}]) + '\n', ''
        if a == ('-j', '-4', 'address', 'show'):
            found = dict(self.addresses, **({TUN: self.tun_addresses} if TUN in self.links else {}))
            return 0, json.dumps([{'ifname': name, 'flags': self.link_flags(name), 'addr_info': [
                {'family': 'inet', 'local': local, 'prefixlen': length} for local, length in items]}
                for name, items in found.items() if items]) + '\n', ''
        if a == ('link', 'show', TUN):
            return (0, f'7: {TUN}: <{",".join(self.link_flags(TUN))}> mtu 1280\n', '') if TUN in self.links else missing
        if a == ('-j', '-4', 'address', 'show', 'dev', TUN):
            return (0, json.dumps(self.tun_listing()) + '\n', '') if TUN in self.links else missing
        if (len(a) > 5 and a[0] in FAMILIES and a[1] == 'route' and a[2] in ('replace', 'del')
                and a[-2:] == ('table', RTABLE) and a[3:-2] in OWNED_ROUTES[a[0]]):
            return self.route_write(a[0], a[2], a[3:-2])
        if len(a) == 9 and a[0] in FAMILIES and a[1] == 'rule' and a[2] in ('add', 'del') and a[3:] == OWN_RULE:
            return self.rule_write(a[0], a[2])
        if self.legacy and a[:1] == ('-j',) and a[1:2] in (('-4',), ('-6',)):
            if a[2:] == ('rule', 'show'):
                return 0, json.dumps(self.rule_dump(a[1], False)) + '\n', ''
            if a[2:] == ('route', 'show', 'table', RTABLE):
                if not self.fib[a[1]]:
                    family = 'ipv4' if a[1] == '-4' else 'ipv6'
                    return 2, '[', self.say(f'Error: {family}: FIB table does not exist.\nDump terminated\n')
                return 0, json.dumps(self.route_dump(a[1], False, own_table_only=True)) + '\n', ''
        return None

    # nft

    def load_table(self, text):
        self.table, self.handle = text, self.handle + 1

    def answer_nft(self, a, data):
        absent = (1, '', self.say('Error: No such file or directory\n'
                                  f'list table inet {TABLE}\n                ^^^^^^^^^^^^^\n'))
        if a == ('-j', 'list', 'tables'):
            own = [{'table': {'family': 'inet', 'name': TABLE, 'handle': self.handle}}] if self.table is not None else []
            return 0, json.dumps({'nftables': [METAINFO, *own]}) + '\n', ''
        if a == ('--stateless', 'list', 'table', 'inet', TABLE):
            return (0, self.table, '') if self.table is not None else absent
        if a in (('--check', '-f', '-'), ('-f', '-')):
            text = data or ''
            replacing = text.startswith(DELETE_TABLE)
            body = text[len(DELETE_TABLE):] if replacing else text
            if replacing and self.table is None:
                return 1, '', self.say('/dev/stdin:1:19-31: Error: No such file or directory; '
                                       f'did you mean table ‘{TABLE}’ in family inet?\n')
            if not replacing and self.table is not None:
                raise AssertionError('guard loaded on top of the existing table: its rules would be duplicated')
            if not body.startswith(f'table inet {TABLE} {{') or body.count('{') != body.count('}'):
                return 1, '', self.say('/dev/stdin:1:1-2: Error: syntax error\n')
            if a == ('-f', '-'):
                self.load_table(body)
            return 0, '', ''
        if a == ('delete', 'table', 'inet', TABLE):
            if self.table is None:
                return 1, '', self.say('Error: Could not process rule: No such file or directory\n'
                                       f'delete table inet {TABLE}\n                  ^^^^^^^^^^^^^\n')
            self.table = None
            return 0, '', ''
        if a == ('--stateless', 'list', 'ruleset'):
            return 0, self.foreign_ruleset + (self.table or ''), ''
        if a == ('--stateless', '--json', 'list', 'ruleset'):
            return 0, json.dumps({'nftables': [METAINFO]}) + '\n', ''
        if self.legacy and a == ('list', 'table', 'inet', TABLE):
            return (0, self.table, '') if self.table is not None else absent
        return None

    # conntrack

    def add_flow(self, mark, zone=0):
        self.flows.append((mark, zone))

    def owner_asks(self):
        """One owner query for a resolver on this host.

        It leaves a translation exactly while the loaded rules translate,
        whether a core answers at the entry or the entry refuses it.
        """
        if self.table is not None and 'dnat ip to' in self.table:
            self.add_flow(DNS_MARK | OWNER_MARK, ZONE)

    def flow_text(self, flow):
        mark, zone = flow
        return ('udp      17 28 src=127.0.0.1 dst=127.0.0.53 sport=42294 dport=53 src=127.0.0.1 '
                f'dst=127.0.0.1 sport=40 dport=42294 mark={mark}' + (f' zone={zone}' if zone else '') + ' use=1\n')

    def answer_conntrack(self, a, data):
        binary = self.box.inside('/usr/sbin/conntrack')
        if not os.path.isfile(binary):
            raise FileNotFoundError(errno.ENOENT, 'No such file or directory', '/usr/sbin/conntrack')
        if not os.access(binary, os.X_OK):
            raise PermissionError(errno.EACCES, 'Permission denied', '/usr/sbin/conntrack')
        if self.conntrack_error:
            return self.conntrack_error[0], '', self.say(self.conntrack_error[1])

        def result(code, flows, verb):
            return code, ''.join(map(self.flow_text, flows)), self.say(
                f'conntrack v1.4.8 (conntrack-tools): {len(flows)} flow entries have been {verb}.\n')
        for bit in (DNS_MARK, OWNER_MARK):
            if a == ('-L', '-f', 'ipv4', '--mark', f'{bit:#x}/{bit:#x}'):
                return result(0, [flow for flow in self.flows if flow[0] & bit], 'shown')
        if a == ('-L', '--zone', str(ZONE)):
            return result(0, [flow for flow in self.flows if flow[1] == ZONE], 'shown')
        if a == ('-D', '-f', 'ipv4', '--mark', f'{DNS_MARK:#x}/{DNS_MARK:#x}'):
            deleted = [flow for flow in self.flows if flow[0] & DNS_MARK]
            if self.delete_refused:
                return 1, '', self.say('conntrack v1.4.6 (conntrack-tools): Operation failed: Operation not permitted\n')
            if self.vanishing and len(deleted) > 1:
                # conntrack-tools before 1.4.8: the first entry is deleted, the next one has
                # gone by itself since the dump, and the delete ends there with the rest left.
                self.vanishing -= 1
                for flow in deleted[:2]:
                    self.flows.remove(flow)
                return 1, self.flow_text(deleted[0]), self.say(
                    "conntrack v1.4.6 (conntrack-tools): Operation failed: such conntrack doesn't exist\n")
            self.flows = [flow for flow in self.flows if not flow[0] & DNS_MARK]
            # conntrack-tools exits 1 when nothing matched.
            return result(0 if deleted else 1, deleted, 'deleted')
        return None

    # systemd

    def bring_up(self):
        self.core = True
        self.links.add(TUN)
        # sing-box gives its TUN the address first and sets the link up afterwards.
        self.up_at = None if self.up_delay is None else self.clock + self.up_delay
        for path, value in ((f'/proc/sys/net/ipv4/conf/{TUN}/rp_filter', '0\n'),
                            (f'/proc/sys/net/ipv6/conf/{TUN}/disable_ipv6', '0\n')):
            target = pathlib.Path(self.box.inside(path))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)

    def take_down(self):
        self.core = False
        self.links.discard(TUN)
        # The kernel drops the routes of a device that disappears.
        for family in FAMILIES:
            self.routes[family] = [route for route in self.routes[family] if route['dev'] != TUN]
        for path in (f'/proc/sys/net/ipv4/conf/{TUN}/rp_filter', f'/proc/sys/net/ipv6/conf/{TUN}/disable_ipv6'):
            target = pathlib.Path(self.box.inside(path))
            if target.exists():
                target.unlink()
                target.parent.rmdir()

    def answer_systemctl(self, a, data):
        if a == ('is-active', '--quiet', SERVICE):
            return (0 if self.core else 3), '', ''
        if a == ('is-active', SERVICE):
            return (0, 'active\n', '') if self.core else (3, 'inactive\n', '')
        if a == ('is-active', '--quiet', 'nscd.service'):
            return (0 if self.nscd else 4), '', ''
        if a == ('reset-failed', SERVICE):
            self.starts = 0
            return 0, '', ''
        if a == ('start', SERVICE):
            # A failed ConditionPathExists skips the start and still reports success.
            if self.core or not self.marker.exists():
                return 0, '', ''
            if self.starts >= self.start_burst:
                return 1, '', self.say(START_LIMIT_HIT)
            self.starts += 1
            if self.start_error:
                return 1, '', self.say(JOB_FAILED)
            try:
                self.prepare()              # ExecStartPre=/usr/local/sbin/xq-user-proxyctl prepare
            except (Crash, *REFUSALS) as error:
                self.journal.append(f'ExecStartPre: {error}')
                return 1, '', self.say(JOB_FAILED)
            if self.starting:
                self.starting()
            self.bring_up()                 # the core reads its configuration here
            try:
                self.attach()               # ExecStartPost=/usr/local/sbin/xq-user-proxyctl attach
            except (Crash, *REFUSALS) as error:
                # systemd stops the unit; attach's own reason goes to the journal.
                self.journal.append(f'ExecStartPost: {error}')
                self.take_down()
                return 1, '', self.say(JOB_FAILED)
            return 0, '', ''
        if a == ('stop', SERVICE):
            self.take_down()
            return 0, '', ''
        return None


class Offline(unittest.TestCase):
    """A fresh boot of a host with the package installed and never switched on."""

    def setUp(self):
        self.build()

    def build(self):
        temp = tempfile.TemporaryDirectory(prefix='xq-user-tun-lifecycle-')
        self.addCleanup(temp.cleanup)
        self.box = Box(temp.name)
        for directory in ('/run', '/etc/xq-user-proxy', '/usr/sbin', '/proc/sys/kernel/random',
                          '/proc/sys/net/ipv4', os.path.dirname(CORE_PATH)):
            os.makedirs(self.box.inside(directory))
        self.write(CORE_PATH, 'sing-box 1.12\n', 0o755)       # only its digest is read
        self.write('/proc/sys/kernel/random/boot_id', '6b1f0c9e-0000-4000-8000-000000000001\n')
        self.write('/proc/sys/net/ipv4/ip_unprivileged_port_start', '1024\n')
        self.write('/etc/nsswitch.conf', 'hosts:          files mdns4_minimal [NOTFOUND=return] dns\n')
        self.write('/etc/resolv.conf', 'nameserver 127.0.0.53\noptions edns0 trust-ad\nsearch .\n')
        self.write('/usr/sbin/conntrack', '#!/bin/sh\nexit 99\n', 0o755)   # present; never run
        self.write('/usr/sbin/ip', '#!/bin/sh\nexit 99\n', 0o755)
        self.config = json.loads((BASE / 'sing-box.template.json').read_text())
        self.config['outbounds'][0].update(server=UPSTREAM[0], server_port=UPSTREAM[1])
        self.write('/etc/xq-user-proxy/sing-box.json', json.dumps(self.config, indent=2) + '\n', 0o600)
        self.write('/etc/xq-user-proxy/settings.json', json.dumps(dict(
            schema=1, user=OWNER.name, uid=OWNER.uid, gid=OWNER.gid,
            proxy_ip=UPSTREAM[0], proxy_port=UPSTREAM[1])) + '\n', 0o600)
        self.injector = Injector()
        BoxPath.step = self.injector.step
        self.sockets, self.tls, self.sleeps = FakeSockets(), FakeTLS(), []
        self.kernel = FakeKernel(self.box, self.injector)
        g = self.g = {'__name__': 'offline_controller', '__file__': str(BASE / 'xq-user-proxyctl')}
        exec(CODE, g)
        for name, value in list(g.items()):
            if isinstance(value, pathlib.PurePath):
                g[name] = BoxPath(self.box.inside(value))
        write = g['atomic']

        def atomic(path, content):
            mode = self.injector.step(('write', pathlib.Path(path).name))
            if mode == 'fail':
                raise OSError(errno.ENOSPC, 'injected failure', str(path))
            write(path, content)
            if mode == 'crash':
                raise Crash('after writing ' + pathlib.Path(path).name)

        def trusted(path, *, directory=False):
            # Ownership cannot be root's here; everything else the real check does is kept.
            mode = pathlib.Path(self.box.inside(path)).stat().st_mode
            if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
                raise RuntimeError(f'管理路径类型异常：{path}')

        def account(name):
            if name != OWNER.name:
                raise KeyError(name)
            return SimpleNamespace(pw_uid=OWNER.uid, pw_gid=OWNER.gid)

        def sleep(seconds):
            self.sleeps.append(seconds)
            self.kernel.clock += seconds

        g.update(Path=lambda value: BoxPath(self.box.inside(value)), os=BoxOS(self.box),
                 socket=self.sockets, ssl=self.tls, subprocess=NoHostAccess('subprocess'),
                 time=SimpleNamespace(time=lambda: 1763200000.0, sleep=sleep, monotonic=lambda: self.kernel.clock),
                 pwd=SimpleNamespace(getpwnam=account), trusted=trusted,
                 run=self.kernel.run, atomic=atomic)
        self.kernel.prepare, self.kernel.attach, self.kernel.marker = g['prepare'], g['attach'], g['ENABLED']
        g['load_settings']()

    def write(self, path, text, mode=0o644):
        target = pathlib.Path(self.box.inside(path))
        target.write_text(text)
        target.chmod(mode)

    def call(self, name):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = self.g[name]()
        return result, output.getvalue()

    def attempt(self, name):
        """Run an operation that may be refused, fail or be killed; return what stopped it."""
        try:
            self.call(name)
        except (Crash, *REFUSALS) as error:
            return error
        return None

    def status(self):
        return self.call('status')

    def state_files(self):
        """The controller's own runtime files; the lock is never state."""
        directory = pathlib.Path(self.box.inside('/run/xq-user-proxy'))
        if not directory.is_dir():
            return {}
        return {item.name: item.read_bytes() for item in directory.iterdir() if item.name != 'lock'}

    def phase(self):
        data = self.state_files().get('state.json')
        return json.loads(data)['phase'] if data else None

    def set_phase(self, phase):
        path = pathlib.Path(self.box.inside('/run/xq-user-proxy/state.json'))
        path.write_text(json.dumps(dict(json.loads(path.read_text()), phase=phase)))

    def host(self):
        kernel = self.kernel
        return (kernel.table, repr(kernel.rules), repr(kernel.routes), kernel.core, sorted(kernel.links),
                sorted(kernel.flows), self.state_files())

    def dns_port(self):
        """The private DNS entry as the installed core configuration states it."""
        return next(item['listen_port'] for item in self.config['inbounds'] if item['tag'] == 'uid-dns')

    def healthy_on(self):
        self.call('on')
        self.call('check')
        # One answered DNS query of the owner, and one of its ordinary connections.
        self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
        self.kernel.add_flow(OWNER_MARK)

    def dirt(self):
        """What a completed OFF must not leave behind; None when the host is clean."""
        kernel, left = self.kernel, []
        if kernel.table is not None:
            left.append('guard table')
        if kernel.core:
            left.append('running core')
        for family in FAMILIES:
            if kernel.rules[family]:
                left.append(f'policy rule {family}')
            if kernel.routes[family]:
                left.append(f'routes {family}')
        if any(mark & DNS_MARK for mark, _ in kernel.flows):
            left.append('DNS conntrack mappings')
        if 'enabled' in self.state_files():
            left.append('enabled marker')
        if 'core.json' in self.state_files():
            left.append('record of a core that no longer runs')
        if self.phase() not in (None, 'off'):
            left.append('phase ' + self.phase())
        code, text = self.status()
        if code or '开关：OFF' not in text:
            left.append(f'status exit {code}')
        return '; '.join(left) or None

    def assert_clean(self):
        self.assertIsNone(self.dirt())

    def assert_refused_unchanged(self, name, *words, kind=RuntimeError):
        """The operation must be refused, saying `words`, before changing anything."""
        before, writes = self.host(), len(self.kernel.writes)
        error = self.attempt(name)
        self.assertIsNotNone(error, f'{name} was not refused')
        self.assertEqual(self.kernel.writes[writes:], [], f'{name} changed the host before stopping with: {error}')
        self.assertEqual(self.host(), before, f'{name} changed its state before stopping with: {error}')
        self.assertIsInstance(error, kind)
        for word in words:
            self.assertIn(word, str(error))
        return str(error)

    def assert_refused_blocking(self, *words):
        """on() must load the rules that only block and record them, change nothing else, and then refuse saying `words`."""
        kernel, digest = self.kernel, self.g['firewall_digest']
        before, files, writes = self.host()[1:6], self.state_files(), len(kernel.writes)
        error = self.attempt('on')
        self.assertIsInstance(error, RuntimeError, 'on was not refused')
        for word in words:
            self.assertIn(word, str(error))
        self.assertTrue(str(error).endswith(STOPPED_BLOCKING), str(error))
        self.assertEqual(kernel.table, self.g['firewall'](False), 'the rules that only block are the ones loaded')
        self.assertEqual(kernel.writes[writes:], [('nft', '-f', '-')], 'one load of the rules is the only change to the host')
        self.assertEqual(self.host()[1:6], before, 'policy rules, routes, core, links and conntrack are as they were')
        after = self.state_files()
        was, now = json.loads(files.pop('state.json')), json.loads(after.pop('state.json'))
        self.assertEqual(after, files, 'the switch and the other records are as they were')
        guard = ('guard_active', 'guard_digest', 'guard_source')
        self.assertEqual([now.pop(key) for key in guard], [False, digest(), self.g['guard_source'](digest(), False)])
        self.assertEqual(now, {key: value for key, value in was.items() if key not in guard})
        self.assert_reported_incomplete()
        return str(error)

    def assert_reported_incomplete(self):
        """check and status: the switching on is not complete; the rules on record, which only block, are loaded."""
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        for message in (text, str(caught.exception)):
            for word in (PENDING + '防直连规则与记录一致，停在只阻断、不转发的形态', '请执行 xq_proxyon 继续'):
                self.assertIn(word, message)
            # A core that still runs is not said to be one that will not start.
            self.assertEqual('核心不会启动' in message, not self.kernel.core, message)
        self.assertNotIn('完整', text)

    NAME_SERVICE = ('a hosts line with resolve', 'no nsswitch.conf', 'an nsswitch.conf that cannot be read',
                    'nscd running', 'an nscd socket')
    CONFIGURATION = ('a key outside the scope', 'another upstream than settings.json names', 'no sing-box.json',
                     'a sing-box.json that is not JSON')

    def refuse(self, cause):
        """Give on() a reason to refuse; return what on() then says and how to take the reason away."""
        nsswitch = pathlib.Path(self.box.inside('/etc/nsswitch.conf'))
        config = pathlib.Path(self.box.inside('/etc/xq-user-proxy/sing-box.json'))
        if cause in self.CONFIGURATION:
            good, data = config.read_bytes(), json.loads(config.read_text())
            if cause == 'a key outside the scope':
                config.write_text(json.dumps(dict(data, experimental={}), indent=2) + '\n')
                said = '配置偏离限定的用户 TUN/DNS 范围'
            elif cause == 'another upstream than settings.json names':
                data['outbounds'][0]['server_port'] += 1
                config.write_text(json.dumps(data, indent=2) + '\n')
                said = '上游配置与 settings.json 不一致'
            elif cause == 'no sing-box.json':
                config.unlink()
                said = 'sing-box.json'
            else:
                config.write_text('{ not json')
                said = 'sing-box.json 无法作为 JSON 读取（Expecting property name'
            return said, lambda: config.write_bytes(good)       # the same bytes: a running core still runs them
        good = nsswitch.read_bytes()
        if cause == 'a hosts line with resolve':
            nsswitch.write_bytes(b'hosts: files resolve [!UNAVAIL=return] dns\n')
            return 'hosts 行的 resolve [!UNAVAIL=return]）', lambda: nsswitch.write_bytes(good)
        if cause == 'no nsswitch.conf':
            nsswitch.unlink()
            return 'nsswitch.conf', lambda: nsswitch.write_bytes(good)
        if cause == 'an nsswitch.conf that cannot be read':
            nsswitch.unlink()
            nsswitch.mkdir()                                    # reading it fails, and not with "no such file"
            return 'nsswitch.conf', lambda: (nsswitch.rmdir(), nsswitch.write_bytes(good))
        if cause == 'nscd running':
            self.kernel.nscd = True
            return 'nscd 正在运行', lambda: setattr(self.kernel, 'nscd', False)
        os.makedirs(self.box.inside('/run/nscd'))
        self.write('/run/nscd/socket', '')
        return 'nscd 套接字', pathlib.Path(self.box.inside('/run/nscd/socket')).unlink

    def path_line(self, text, address):
        """The status line that states the path of one default nameserver."""
        lines = [line for line in text.splitlines() if address + ' →' in line]
        self.assertEqual(len(lines), 1, f'status does not state the path of nameserver {address}:\n{text}')
        return lines[0]


class CleanupTests(Offline):
    """A1: cleanup is idempotent and never guesses from error wording."""

    def stop_on_before_any_route(self):
        self.injector.when(lambda step: step == ('nft', '-f', '-'), 'fail')
        self.assertIsInstance(self.attempt('on'), RuntimeError)
        self.assertEqual(self.kernel.fib, {'-4': False, '-6': False})

    def test_off_after_an_on_that_never_created_the_routing_table(self):
        self.stop_on_before_any_route()
        self.assertEqual(self.phase(), 'enabling')
        # A second ON does not paper over the unfinished one; status names the way out.
        self.assert_refused_unchanged('on', 'off')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('xq_proxyoff', text)
        self.call('off')
        self.assert_clean()
        _, text = self.call('off')
        self.assertIn('已关闭', text)
        self.assertEqual([call for call in self.kernel.calls if call[0] == 'ip' and 'del' in call], [],
                         'nothing of ours existed, so nothing may be deleted')
        self.healthy_on()

    def test_cleanup_is_idempotent_for_missing_partial_and_cleaned_objects(self):
        remove, kernel = self.g['remove_routes'], self.kernel
        remove()
        remove()
        self.assertEqual(kernel.writes, [])
        kernel.routes['-4'].append(route_of(BLACKHOLE))        # ON stopped between its two routes
        kernel.fib['-4'] = True
        kernel.rules['-6'].append(dict(OWN_RULE_JSON))         # and one rule of a later attempt
        remove()
        self.assertEqual((kernel.routes, kernel.rules), ({'-4': [], '-6': []}, {'-4': [], '-6': []}))
        self.assertEqual(kernel.writes, [('ip', '-6', 'rule', 'del', *OWN_RULE),
                                         ('ip', '-4', 'route', 'del', *BLACKHOLE, 'table', RTABLE)])
        del kernel.writes[:]
        remove()                                               # the table now exists and is empty
        self.assertEqual(kernel.writes, [])

    def test_routes_and_rules_of_others_are_never_deleted(self):
        kernel = self.kernel
        foreign = [{'kind': 'unicast', 'dst': '198.51.100.0/24', 'dev': 'eth0', 'metric': None},
                   {'kind': 'blackhole', 'dst': 'default', 'dev': None, 'metric': 5}]
        other_rule = {'priority': 18410, 'src': 'all', 'table': NUMBERS['table']['main']}
        kernel.routes['-4'] = foreign + [route_of(BLACKHOLE)]
        kernel.fib['-4'] = True
        kernel.rules['-4'] = [dict(other_rule)]
        self.g['remove_routes']()
        self.assertEqual(kernel.routes['-4'], foreign)
        self.assertEqual(kernel.rules['-4'], [other_rule])

    def test_a_failed_delete_is_an_error_exactly_while_the_object_remains(self):
        remove, kernel = self.g['remove_routes'], self.kernel
        kernel.routes['-4'].append(route_of(BLACKHOLE))
        kernel.fib['-4'] = True
        kernel.rules['-4'].append(dict(OWN_RULE_JSON))
        kernel.denied = {'rule'}
        with self.assertRaisesRegex(RuntimeError, 'Operation not permitted'):
            remove()
        self.assertEqual(kernel.rules['-4'], [OWN_RULE_JSON])
        kernel.denied = {'route'}
        with self.assertRaisesRegex(RuntimeError, 'Operation not permitted'):
            remove()
        self.assertEqual(kernel.routes['-4'], [route_of(BLACKHOLE)])
        kernel.denied = set()
        # The TUN disappears between the lookup and the delete: the kernel has
        # already removed the route, and ip only says it cannot find the device.
        kernel.bring_up()
        kernel.routes['-4'].append(route_of(TUN_ROUTE))
        kernel.before = lambda argv: argv[:4] == ('ip', '-4', 'route', 'del') and TUN in argv and kernel.take_down()
        remove()
        self.assertEqual((kernel.routes['-4'], kernel.rules['-4']), ([], []))

    def test_cleanup_does_not_depend_on_error_wording(self):
        self.kernel.wording = 'other'
        self.stop_on_before_any_route()
        self.call('off')
        self.assert_clean()
        self.healthy_on()
        self.call('off')
        self.assert_clean()
        self.assertEqual(self.kernel.flows, [(OWNER_MARK, 0)], 'only the DNS mappings are deleted')
        self.call('off')                                       # nothing left: no mapping matches
        self.assert_clean()

    def test_off_proves_the_dns_mappings_are_gone_before_dropping_the_guard(self):
        self.healthy_on()
        deleted = []

        def racing(argv):
            # One mapping is still there when the controller looks again after its delete.
            if argv[:2] == ('conntrack', '-L') and deleted == ['once']:
                self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
                deleted.append('re-added')
            if argv[:2] == ('conntrack', '-D'):
                deleted.append('once')
        self.kernel.before = racing
        error = self.attempt('off')
        self.assertIsInstance(error, RuntimeError)
        self.assertIn('conntrack', str(error))
        self.assertIsNotNone(self.kernel.table, 'the guard stays while a mapping remains')
        self.assertEqual(self.status()[0], 1)
        self.kernel.before = None
        self.call('off')
        self.assert_clean()

    def test_deletes_continue_while_mappings_expire_and_accept_an_empty_final_listing(self):
        self.healthy_on()
        # Eight DNS mappings, including the one from healthy_on. Each delete removes one,
        # then stops with exit 1 when the next expires. Even the fourth delete exits 1.
        for _ in range(7):
            self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
        self.kernel.vanishing = 4
        self.call('off')
        self.assertEqual(self.kernel.vanishing, 0, 'the scenario did not happen')
        self.assert_clean()
        self.assertEqual(self.kernel.flows, [(OWNER_MARK, 0)], 'only the DNS mappings are deleted')

    def test_progress_resets_the_count_of_stalled_deletes(self):
        self.healthy_on()
        for _ in range(2):
            self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
        self.kernel.vanishing = 1   # the first delete allowed through leaves one DNS mapping
        refused = iter([True, True, False, True, True, False])

        def intermittent(argv):
            if argv[:2] == ('conntrack', '-D'):
                self.kernel.delete_refused = next(refused)

        self.kernel.before = intermittent
        self.call('off')
        self.assert_clean()

    def test_deletes_that_make_progress_still_have_a_total_limit(self):
        self.healthy_on()
        limit = 50
        for _ in range(2 * limit):
            self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
        self.kernel.vanishing = limit
        with self.assertRaisesRegex(RuntimeError, '仍有 1 条'):
            self.call('off')
        self.assertIsNotNone(self.kernel.table, 'the guard stays while a mapping remains')
        self.call('off')
        self.assert_clean()

    def test_a_delete_that_keeps_failing_is_given_up_with_the_guard_kept(self):
        self.healthy_on()
        self.kernel.delete_refused = True
        calls = len(self.kernel.calls)
        error = self.attempt('off')
        self.assertIsInstance(error, RuntimeError)
        self.assertIn('Operation not permitted', str(error))
        deletes = [call for call in self.kernel.calls[calls:] if call[:2] == ('conntrack', '-D')]
        self.assertEqual(len(deletes), 3)
        self.assertIsNotNone(self.kernel.table, 'the guard stays while a mapping remains')
        self.kernel.delete_refused = False
        self.call('off')
        self.assert_clean()

    def test_one_expiry_counts_as_progress_only_on_the_delete_where_it_happens(self):
        self.healthy_on()
        expiring = (DNS_MARK, ZONE)
        self.kernel.add_flow(*expiring)
        self.kernel.delete_refused = True
        attempts = 0

        def expire_on_first_delete(argv):
            nonlocal attempts
            if argv[:2] == ('conntrack', '-D'):
                attempts += 1
                if attempts == 1:
                    self.kernel.flows.remove(expiring)

        self.kernel.before = expire_on_first_delete
        with self.assertRaisesRegex(RuntimeError, '仍有 1 条'):
            self.call('off')
        self.assertEqual(attempts, 4, 'one mapping expired, then three deletes made no progress')

    def test_more_mappings_after_a_delete_are_no_progress(self):
        self.healthy_on()
        self.kernel.delete_refused = True
        attempts = 0

        def grow_on_first_delete(argv):
            nonlocal attempts
            if argv[:2] == ('conntrack', '-D'):
                attempts += 1
                if attempts == 1:
                    self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
        self.kernel.before = grow_on_first_delete
        with self.assertRaisesRegex(RuntimeError, '仍有 2 条'):
            self.call('off')
        self.assertEqual(attempts, 3, 'a delete that leaves more mappings than it found made no progress')
        self.assertIsNotNone(self.kernel.table, 'the guard stays while a mapping remains')

    def test_owner_queries_do_not_defeat_off(self):
        """As for on(): a resolver that does not pause asks again before every step, or while the rules are replaced.

        Either way off() must stop the translating before it deletes the translations: otherwise it
        fails, or it succeeds and leaves translations behind (both measured on a real kernel).
        """
        for asking in ('before every step', 'while nft runs'):
            with self.subTest(owner_asks=asking):
                self.build()
                self.healthy_on()
                kernel = self.kernel
                kernel.before = lambda argv: (asking == 'before every step' or argv[0] == 'nft') and kernel.owner_asks()
                self.call('off')
                kernel.before = None
                self.assert_clean()

    def test_off_finishes_when_the_guard_is_flushed_while_it_runs(self):
        self.healthy_on()
        kernel = self.kernel
        # nftables.service reloads (nft flush ruleset) while off() stops the core.
        kernel.before = lambda argv: argv[:2] == ('systemctl', 'stop') and setattr(kernel, 'table', None)
        self.call('off')
        kernel.before = None
        self.assert_clean()

    def test_off_stopped_at_its_first_rule_load_records_disabling(self):
        self.healthy_on()
        self.injector.when(lambda step: step == ('nft', '-f', '-'), 'fail')
        self.assertIsInstance(self.attempt('off'), RuntimeError)
        self.assertEqual(self.phase(), 'disabling')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('disabling', text)
        self.call('off')
        self.assert_clean()

    def test_normal_boot_off_is_a_no_op(self):
        _, text = self.call('off')
        self.assertIn('已关闭', text)
        self.assertEqual(self.kernel.writes, [])
        self.assertEqual(self.state_files(), {})

    def test_off_without_ownership_record_deletes_nothing(self):
        self.kernel.load_table(self.g['firewall']())
        self.kernel.rules['-4'].append(dict(OWN_RULE_JSON))
        self.assert_refused_unchanged('off', '归属记录')


class PrerequisiteTests(Offline):
    """A2: a missing tool is refused before the working state is damaged."""

    def break_conntrack(self, how):
        binary = pathlib.Path(self.box.inside('/usr/sbin/conntrack'))
        if how == 'missing':
            binary.unlink()
        elif how == 'not executable':
            binary.chmod(0o644)
        else:
            self.kernel.conntrack_error = (1, 'conntrack v1.4.8 (conntrack-tools): Operation failed: '
                                              'sorry, you must be root or get CAP_NET_ADMIN capability to do this\n')

    def test_off_without_usable_conntrack_leaves_a_working_on_intact(self):
        for how in ('missing', 'not executable', 'cannot list'):
            with self.subTest(conntrack=how):
                self.build()
                self.healthy_on()
                self.break_conntrack(how)
                # 2026-12-09 (VPS #9): installing it is the remedy only where it is missing.
                self.assert_refused_unchanged('off', 'conntrack', '保持原状', 'apt install conntrack' if how != 'cannot list'
                                              else '请先查明 /usr/sbin/conntrack 为什么列不出条目')
                self.assertIn('enabled', self.state_files())
                self.assertEqual(self.phase(), 'on')
                self.assertTrue(self.kernel.core)
                self.assertIn('dnat', self.kernel.table, 'the active guard is still loaded')
                self.write('/usr/sbin/conntrack', '#!/bin/sh\nexit 99\n', 0o755)
                self.kernel.conntrack_error = None
                self.call('check')
                self.call('off')
                self.assert_clean()

    def test_a_conntrack_listing_that_does_not_end_is_named_and_not_taken_for_a_missing_tool(self):
        """2026-12-09 (VPS #9): a listing that times out ends off and the OFF status with the command named,
        exit 1 (README); before, status took it for one it could not make, said "未核验" and returned 0, and
        off told the administrator to install conntrack."""
        self.healthy_on()
        listing = self.g['run']

        def hanging(args, **options):
            if args[:2] == ['/usr/sbin/conntrack', '-L']:
                raise self.g['CommandTimeout'](' '.join(args) + ': 超过 30 秒没有结束')
            return listing(args, **options)
        self.g['run'] = hanging
        said = self.assert_refused_unchanged('off', '/usr/sbin/conntrack -L', '超过 30 秒没有结束')
        self.assertNotIn('apt install', said)
        self.assertEqual(self.phase(), 'on')
        self.g['run'] = listing
        self.call('off')
        self.assert_clean()
        self.g['run'] = hanging
        with self.assertRaises(self.g['CommandTimeout']) as caught:
            self.status()
        self.assertIn('超过 30 秒没有结束', str(caught.exception))
        self.g['run'] = listing
        self.assertEqual(self.status()[0], 0)

    def test_interrupted_off_without_conntrack_is_refused_until_it_is_back(self):
        self.healthy_on()
        self.injector.when(lambda step: step == ('systemctl', 'stop', SERVICE), 'crash')
        self.assertIsInstance(self.attempt('off'), Crash)
        self.break_conntrack('missing')
        self.assert_refused_unchanged('off', 'conntrack', '保持原状')
        self.write('/usr/sbin/conntrack', '#!/bin/sh\nexit 99\n', 0o755)
        self.call('off')
        self.assert_clean()

    def test_nscd_stops_a_fresh_and_a_healing_on_before_any_change(self):
        for nscd in ('unit', 'socket'):
            for kind in ('fresh', 'healing'):
                with self.subTest(nscd=nscd, on=kind):
                    self.build()
                    if kind == 'healing':
                        self.healthy_on()
                        self.kernel.take_down()                # check() fails: on() would start the core again
                    if nscd == 'unit':
                        self.kernel.nscd = True
                    else:
                        os.makedirs(self.box.inside('/run/nscd'))
                        self.write('/run/nscd/socket', '')
                    self.assert_refused_unchanged('on', 'nscd')

    def test_a_name_service_that_turns_bad_while_on_is_reported_and_nothing_is_changed(self):
        """Nothing else is wrong then, and names leave through the shared service: check, status and on() say so."""
        for cause in self.NAME_SERVICE:
            with self.subTest(turned_bad=cause):
                self.build()
                self.healthy_on()
                said, put_right = self.refuse(cause)
                self.assertIn(said, str(self.attempt('check')))
                code, text = self.status()
                self.assertEqual(code, 1, text)
                self.assertIn(said, text)
                self.assertNotIn('完整', text)
                # The rules and the running core stay; on() does not speak of rules that only block.
                self.assertNotIn('只阻断', self.assert_refused_unchanged('on', said, kind=REFUSALS))
                # The unit's hooks do not ask: a core that dies meanwhile is still started again.
                self.kernel.take_down()
                self.assertIn(said, str(self.attempt('check')), 'named before the core that is not running')
                self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 0, self.kernel.journal)
                self.assertTrue(self.kernel.core)
                put_right()
                self.call('check')
                self.assertEqual(self.status()[0], 0)

    def test_a_configuration_that_is_refused_stops_every_on_before_any_change_while_the_rules_are_in_place(self):
        for cause in self.CONFIGURATION:
            for kind in ('fresh', 'healing', 'repeated'):
                with self.subTest(refused_for=cause, on=kind):
                    self.build()
                    if kind != 'fresh':
                        self.healthy_on()
                    if kind == 'healing':
                        self.kernel.take_down()                # check() fails: on() would start the core again
                    said, _ = self.refuse(cause)
                    # The rules on record are loaded, or the switch is off: nothing is direct that was not before.
                    self.assertNotIn('只阻断', self.assert_refused_unchanged('on', said, kind=REFUSALS))

    def test_a_file_that_cannot_be_read_as_json_is_named(self):
        """The error says which of the two files it is. Where the rules were lost, an on() refused for such a
        sing-box.json has put the rules that only block back first."""
        for name, reader in (('settings.json', 'load_settings'), ('sing-box.json', 'check_config')):
            for label, content in (('not JSON', b'{ not json'), ('not UTF-8', b'\xff\xfe{}'),
                                   ('nested too deeply', b'[' * 100000 + b']' * 100000)):
                with self.subTest(file=name, content=label):
                    self.build()
                    said = f'/etc/xq-user-proxy/{name} 无法作为 JSON 读取（'
                    path = pathlib.Path(self.box.inside(f'/etc/xq-user-proxy/{name}'))
                    if name == 'sing-box.json':
                        self.healthy_on()
                        self.kernel.table = None                    # nft flush ruleset
                        path.write_bytes(content)
                        self.assert_refused_blocking(said)
                    path.write_bytes(content)
                    with self.assertRaises(RuntimeError) as caught:
                        self.g[reader]()
                    self.assertIn(said, str(caught.exception))

    def test_where_both_checks_would_refuse_every_on_names_the_configuration(self):
        """A repair gives the reason a fresh on() gives: the configuration is looked at before the name service."""
        for kind in ('fresh', 'healing', 'guard lost'):
            with self.subTest(on=kind):
                self.build()
                if kind != 'fresh':
                    self.healthy_on()
                if kind == 'healing':
                    self.kernel.take_down()
                if kind == 'guard lost':
                    self.kernel.table = None
                self.refuse('a hosts line with resolve')
                said, _ = self.refuse('a key outside the scope')
                error = self.attempt('on')
                self.assertIsInstance(error, RuntimeError)
                self.assertIn(said, str(error))
                self.assertNotIn('NSS', str(error))

    def test_a_refused_retry_of_a_first_on_whose_core_did_not_start_changes_nothing(self):
        """The full rules that first on() loaded are on record and in place: they block the owner, nothing is lost."""
        for cause in ('a hosts line with resolve', 'a key outside the scope'):
            with self.subTest(refused_for=cause):
                self.build()
                self.kernel.start_error = True
                self.assertIsInstance(self.attempt('on'), RuntimeError)
                self.assertEqual(self.phase(), 'enabling')
                self.kernel.start_error = False
                said, undo = self.refuse(cause)
                self.assertNotIn('只阻断', self.assert_refused_unchanged('on', said))
                undo()
                self.call('on')
                self.call('check')

    def test_the_hosts_line_of_nsswitch_decides_whether_lookups_can_be_taken_over(self):
        """The file is read as glibc reads it: every word glibc would load as a module must be an accepted one."""
        def nsswitch(data):
            pathlib.Path(self.box.inside('/etc/nsswitch.conf')).write_bytes(data)

        def break_the_guard(core):
            """Make check() fail, so that the next on() repairs instead of reporting."""
            if core == 'stopped':
                self.kernel.take_down()                    # on() would start the core again
            else:
                self.kernel.table = None                   # nft flush ruleset: on() would keep the running core

        accepted = {
            'glibc default': b'hosts:          files dns\n',
            'with avahi': b'hosts:          files mdns4_minimal [NOTFOUND=return] dns\n',
            'Debian 12 cloud image, June 2024': b'hosts:          files dns myhostname\n',
            'Debian 12 as packaged since': b'passwd:         files systemd\nhosts:          files myhostname dns\n',
            # A line whose first word starts with '#' names no database.
            'old line commented out as a whole': ('# 原来的一行\n#hosts: files resolve [!UNAVAIL=return] dns myhostname\n'
                                                  'hosts: files myhostname dns\n').encode(),
            # glibc needs no colon and takes a tab and the CR before a line feed as blanks. A '#' on the line of
            # another database is that line's business. A last line without a line feed, here the services line,
            # glibc leaves out; the check reads such a line all the same (see 'last line without a line feed').
            'no colon, tabs, CRLF, no final newline': b'hosts\tfiles\tdns\r\nnetworks:\tfiles\r\nservices: db files # hosts: resolve',
            'blanks around the colon': b'  hosts : files dns\n',
            # Every blank of C may stand before the name and, with the colon, after it.
            'vertical tab, form feed and CR around the name': b'\x0b\x0chosts\x0c:\x0b\r files\tdns\n',
        }
        for name, data in accepted.items():
            for core in ('stopped', 'running'):
                with self.subTest(accepted=name, repaired_with_core=core):
                    self.build()
                    nsswitch(data)
                    self.healthy_on()
                    break_the_guard(core)                  # check() fails: on() asks again while it repairs
                    self.call('on')
                    self.call('check')
        refused = {
            # systemd-resolved would ask on the owner's behalf; myhostname next to it is not what is refused.
            'resolve': (b'hosts: files resolve [!UNAVAIL=return] dns myhostname\n', 'hosts 行的 resolve [!UNAVAIL=return]）'),
            'Debian 13 as packaged': (b'hosts:          files myhostname resolve [!UNAVAIL=return] dns\n',
                                      'hosts 行的 resolve [!UNAVAIL=return]）'),
            'mymachines': (b'hosts: files mymachines dns\n', 'hosts 行的 mymachines）'),
            'all names by mdns': (b'hosts: files mdns4 dns\n', 'hosts 行的 mdns4）'),
            'mdns for both address families': (b'hosts: files mdns [NOTFOUND=return] dns\n', 'hosts 行的 mdns）'),
            # Samba's wins and sssd's sss hand the name to winbindd and to sssd.
            'wins': (b'hosts: files dns wins\n', 'hosts 行的 wins）'),
            'sss': (b'hosts: files sss dns\n', 'hosts 行的 sss）'),
            # What is refused is named even where dns is missing as well.
            'resolve and no dns': (b'hosts: files resolve [!UNAVAIL=return] myhostname\n', 'hosts 行的 resolve [!UNAVAIL=return]）'),
            # glibc loads the words after '#' as modules ...
            'resolve after #': (b'hosts: files dns myhostname # resolve [!UNAVAIL=return]\n',
                                'hosts 行的 # resolve [!UNAVAIL=return]）'),
            'a comment after #': (b'hosts: files dns # the default\n', 'hosts 行的 # the default）'),
            # What can be read is shown as it is.
            'a comment in Chinese after #': ('hosts: files dns # 旧的写法\n'.encode(), 'hosts 行的 # 旧的写法）'),
            # ... takes a CR and a form feed inside the line as blanks, not as its end ...
            'resolve after a CR': (b'hosts: files dns myhostname\rresolve\n', 'hosts 行的 resolve）'),
            'resolve after a form feed': (b'hosts: files dns\x0cresolve\n', 'hosts 行的 resolve）'),
            # ... and needs no blank between an action and the next module. Here that is one unknown word.
            'no blank after an action': (b'hosts: files [NOTFOUND=return]resolve dns\n', 'hosts 行的 [NOTFOUND=return]resolve）'),
            'not UTF-8': (b'hosts: files dns r\xe9solve\n', 'hosts 行的 r\\xe9solve）'),
            # A no-break space is no blank to glibc: files and dns are one word here. The refusal shows it.
            'a no-break space between two words': (b'hosts:          files\xc2\xa0dns\n', 'hosts 行的 files\\xa0dns）'),
            # glibc reads a line only up to a NUL. The check reads on: the word with the NUL in it is not accepted.
            'a NUL in the line': (b'hosts: files dns\x00 resolve\n', 'hosts 行的 dns\\x00 resolve）'),
            'no dns': (b'hosts: files myhostname\n', 'hosts 行没有 dns'),
            # dns has to be a word of its own; mdns4_minimal only contains the letters.
            'dns only inside another word': (b'hosts: files mdns4_minimal\n', 'hosts 行没有 dns'),
            'nothing after the name': (b'hosts:\n', 'hosts 行没有 dns'),
            # glibc lets the last line for a database replace the earlier ones: with or without a colon,
            # indented, or the bare name, which leaves the database without any module.
            'two hosts lines': (b'hosts: files dns\nhosts: files dns myhostname\n', '有 2 条 hosts 行'),
            'second one without colon': (b'hosts: files dns myhostname\nhosts files resolve dns\n', '有 2 条 hosts 行'),
            'second one indented': (b'hosts: files dns\n\t hosts: files resolve dns\n', '有 2 条 hosts 行'),
            # Every blank of C counts before and after the name, not only the space and the tab ...
            'second one after a form feed': (b'hosts: files dns\n\x0chosts: files resolve dns\n', '有 2 条 hosts 行'),
            'second one after a CR': (b'hosts: files dns\n\rhosts: files resolve dns\n', '有 2 条 hosts 行'),
            'second one, vertical tab after the name': (b'hosts: files dns\nhosts\x0bfiles resolve dns\n', '有 2 条 hosts 行'),
            'second one, CR after the name': (b'hosts: files dns\nhosts\rfiles resolve dns\n', '有 2 条 hosts 行'),
            # ... and a '#' that comes first in the list does not make the line a comment.
            'second one, # first in its list': (b'hosts: files dns\nhosts: # resolve [!UNAVAIL=return] dns\n', '有 2 条 hosts 行'),
            'second one is the bare name': (b'hosts: files dns\nhosts\n', '有 2 条 hosts 行'),
            # glibc leaves out a last line without a line feed. The check counts it: a line feed added later
            # would put it into force.
            'last line without a line feed': (b'hosts: files dns\nhosts: files resolve dns', '有 2 条 hosts 行'),
            'no hosts line': (b'passwd:         files systemd\n#hosts: files dns\nHOSTS: files dns\n', '没有 hosts 行'),
        }
        for name, (data, said) in refused.items():
            for kind in ('fresh', 'repair with the guard in place and the core stopped',
                         'repair with the guard gone and the core running'):
                with self.subTest(refused=name, on=kind):
                    self.build()
                    if kind != 'fresh':
                        self.healthy_on()
                        break_the_guard(kind.split()[-1])
                    nsswitch(data)
                    if 'gone' in kind:
                        # The owner may be direct. The rules that only block come back before the refusal and stay.
                        self.assert_refused_blocking(said)
                    else:
                        # Nothing is direct: refused before any change, and without a word about rules that only block.
                        self.assertNotIn('只阻断', self.assert_refused_unchanged('on', said))
                    # Asked again it is refused again, and changes nothing in either case.
                    self.assert_refused_unchanged('on', said)

    def test_fresh_on_without_conntrack_changes_nothing(self):
        for how in ('missing', 'not executable', 'cannot list'):
            with self.subTest(conntrack=how):
                self.build()
                self.break_conntrack(how)
                self.assert_refused_unchanged('on', 'conntrack')
                self.assertEqual(self.state_files(), {})


class BeforeTheFirstChangeTests(Offline):
    """What an on() that starts from OFF asks of the upstream and of the core while the owner is still direct."""

    UNUSABLE = {
        'nobody listens': (dict(connect_error=ConnectionRefusedError(errno.ECONNREFUSED, 'Connection refused')),
                           'Connection refused'),
        'no answer to the connection': (dict(connect_error=TimeoutError('timed out')), 'timed out'),
        'no answer to the greeting': (dict(answer=[TimeoutError('timed out')]), 'timed out'),
        'closes at once': (dict(answer=[]), '收到 空'),
        'closes after one byte': (dict(answer=[b'\x05']), '收到 05'),
        'wants a password': (dict(answer=[b'\x05\x02']), '收到 0502'),
        'accepts no method': (dict(answer=[b'\x05\xff']), '收到 05ff'),
        'speaks HTTP': (dict(answer=[b'HTTP/1.1 400 Bad Request\r\n']), '收到 4854'),
    }

    def test_an_upstream_that_does_not_answer_as_needed_stops_a_fresh_on_before_any_change(self):
        for cause, (behaviour, said) in self.UNUSABLE.items():
            with self.subTest(upstream=cause):
                self.build()
                vars(self.sockets).update(behaviour)
                self.assert_refused_unchanged('on', f'{UPSTREAM[0]}:{UPSTREAM[1]}', said, '尚未改动网络（仍是直连）')
                self.assertEqual(self.state_files(), {})
                # With the upstream put right the same on() goes through.
                self.sockets.connect_error, self.sockets.answer = None, [b'\x05\x00', CONNECTED]
                self.call('on')
                self.call('check')

    def test_the_greeting_offers_no_authentication_and_may_be_answered_in_pieces(self):
        self.sockets.answer = [b'\x05', b'\x00', CONNECTED[:3], CONNECTED[3:5], CONNECTED[5:]]
        self.healthy_on()
        self.assertEqual(self.sockets.connections, [(UPSTREAM, 4)])
        self.assertEqual(self.sockets.sent, b'\x05\x01\x00' + CONNECT)

    # An upstream that greets but whose node cannot forward: the core's DNS would fail with the owner blocked.
    NOT_FORWARDING = {
        'general failure': ([b'\x05\x00', b'\x05\x01\x00\x01' + bytes(6)], 'SOCKS5 应答码 1'),
        'host unreachable': ([b'\x05\x00', b'\x05\x04\x00\x01' + bytes(6)], 'SOCKS5 应答码 4'),
        'closes after the greeting': ([b'\x05\x00'], '收到 空'),
        'no answer to the request': ([b'\x05\x00', TimeoutError('timed out')], 'timed out'),
        'a cut answer': ([b'\x05\x00', CONNECTED[:6]], '应答不完整'),
        'a cut name in the answer': ([b'\x05\x00', b'\x05\x00\x00\x03\x09ab'], '应答不完整'),
        # 2026-12-09 (VPS #8): an address type SOCKS5 does not have.
        'an unknown address type': ([b'\x05\x00', b'\x05\x00\x00\x05' + bytes(6)], '收到 05000005'),
    }

    def test_an_upstream_that_does_not_forward_stops_a_fresh_on_before_any_change(self):
        for cause, (answer, said) in self.NOT_FORWARDING.items():
            with self.subTest(upstream=cause):
                self.build()
                self.sockets.answer = answer
                self.assert_refused_unchanged('on', f'{PROBE}:443', said, '节点可能不可用', '尚未改动网络（仍是直连）')
                self.assertEqual(self.state_files(), {})
                self.assertEqual(self.tls.names, [])

    def test_a_tls_session_to_the_cores_dns_server_must_succeed_first(self):
        self.tls.error = OSError('[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed')
        self.assert_refused_unchanged('on', 'cloudflare-dns.com', 'CERTIFICATE_VERIFY_FAILED', '尚未改动网络（仍是直连）')
        self.assertEqual(self.state_files(), {})
        self.tls.error = None
        self.healthy_on()
        self.assertEqual(self.tls.names, ['cloudflare-dns.com', 'cloudflare-dns.com'])

    def test_the_whole_probe_shares_one_deadline(self):
        """2026-12-09 (VPS #9): the 8 seconds hold for the whole probe, before every read of an answer that
        comes in pieces too; time that runs out between two steps is the earlier step's, which used it up."""
        self.healthy_on()
        # Connecting (at most 4), the greeting, its answer, the request, its head, the bound address
        # after it, the TLS session: each asks what is left.
        self.assertEqual(self.sockets.connections, [(UPSTREAM, 4)])
        self.assertEqual(self.sockets.timeouts, [8] * 6)
        for label, clock, said in (
                # The answer to the request comes in two pieces; the deadline passes before the second.
                ('during the answer to the request', [0, 0, 0, 1, 2, 3, 9], f'没有转发到 {PROBE}:443'),
                # The request's answer is all there at 7.9 s: the time is gone before TLS starts.
                ('between the request and TLS', [0, 0, 0, 1, 2, 3, 7.9, 8], f'没有转发到 {PROBE}:443'),
                ('between the greeting and the request', [0, 0, 0, 1, 8], f'上游 SOCKS5 {UPSTREAM[0]}:{UPSTREAM[1]} 握手失败'),
                ('slow greeting', [0, 0, 0, 8.5], f'上游 SOCKS5 {UPSTREAM[0]}:{UPSTREAM[1]} 握手失败')):
            with self.subTest(label):
                self.build()
                self.sockets.answer = [b'\x05\x00', CONNECTED[:4], CONNECTED[4:]]
                ticks = iter(clock)
                self.g['time'].monotonic = lambda: next(ticks)
                self.assert_refused_unchanged('on', said, '8 秒内没有完成', '尚未改动网络（仍是直连）')
                self.assertEqual(self.tls.names, [])

    def test_an_answer_bound_to_a_name_or_an_ipv6_address_is_read_whole(self):
        # Whole, and no more: what is left unread fails the TLS session after it (FakeTLS), what is read
        # beyond it is not there (in one piece, and after the TLS server's first bytes alike).
        for bound in (b'\x03\x09localhost' + bytes(2), b'\x04' + bytes(18), b'\x01' + bytes(6)):
            for pieces in ([b'\x05\x00\x00' + bound], [b'\x05\x00\x00' + bound[:2], bound[2:]]):
                with self.subTest(bound=bound[:1], pieces=len(pieces)):
                    self.build()
                    self.sockets.answer = [b'\x05\x00', *pieces]
                    self.healthy_on()
        with self.subTest('one byte too many is the TLS server\'s'):
            self.build()
            self.sockets.answer = [b'\x05\x00', b'\x05\x00\x00\x01' + bytes(6) + b'\x16']
            self.assert_refused_unchanged('on', 'TLS 握手失败', 'WRONG_VERSION_NUMBER', '尚未改动网络（仍是直连）')

    def test_a_repeated_key_in_either_file_stops_a_fresh_on_before_any_change(self):
        """2026-12-09 (VPS #11): Python keeps the last of two equal keys, sing-box merges them; the two would
        not read the same file. A first `outbounds` that names another upstream is not the controller's to pass."""
        text = json.dumps(self.config, indent=2)
        other = json.dumps([dict(self.config['outbounds'][0], server='198.51.100.9')])
        self.write('/etc/xq-user-proxy/sing-box.json', '{"outbounds": ' + other + ',' + text[1:] + '\n', 0o600)
        self.assert_refused_unchanged('on', '/etc/xq-user-proxy/sing-box.json 无法作为 JSON 读取', "对象中有重复的键 'outbounds'")
        self.assertEqual((self.state_files(), self.sockets.connections), ({}, []))
        self.write('/etc/xq-user-proxy/sing-box.json', text + '\n', 0o600)
        settings = pathlib.Path(self.box.inside('/etc/xq-user-proxy/settings.json'))
        good = settings.read_text()
        settings.write_text(good.rstrip().rstrip('}') + f', "proxy_port": {UPSTREAM[1] + 1}}}\n')
        with self.assertRaises(RuntimeError) as caught:
            self.g['load_settings']()               # what every invocation of the controller reads first
        self.assertIn("/etc/xq-user-proxy/settings.json 无法作为 JSON 读取（对象中有重复的键 'proxy_port'）", str(caught.exception))
        settings.write_text(good)
        self.g['load_settings']()
        self.healthy_on()

    def test_a_configuration_the_core_rejects_stops_a_fresh_on_before_any_change(self):
        self.kernel.core_complaint = 'decode config: outbounds[0].server_prt: json: unknown field "server_prt"'
        self.assert_refused_unchanged('on', '/etc/xq-user-proxy/sing-box.json', 'unknown field', '尚未改动网络（仍是直连）')
        self.assertEqual(self.state_files(), {})
        self.assertEqual(self.sockets.connections, [], 'the core is asked first; nothing was sent to the upstream')

    def test_neither_is_asked_by_an_on_that_finds_the_switch_on(self):
        """The owner may be direct because the rules are gone: they come back whatever the upstream does."""
        def edited():
            self.config['outbounds'][0]['server_port'] = UPSTREAM[1] + 1
            self.write('/etc/xq-user-proxy/sing-box.json', json.dumps(self.config, indent=2) + '\n', 0o600)
            self.write('/etc/xq-user-proxy/settings.json', json.dumps(dict(
                schema=1, user=OWNER.name, uid=OWNER.uid, gid=OWNER.gid,
                proxy_ip=UPSTREAM[0], proxy_port=UPSTREAM[1] + 1)) + '\n', 0o600)
            self.g['load_settings']()
        for cause, change in {'nothing': lambda: None, 'the rules are gone': LOSSES['table deleted'],
                              'the core is stopped': lambda: self.kernel.take_down(), 'another upstream': edited}.items():
            with self.subTest(changed=cause):
                self.build()
                self.healthy_on()
                change(*([self.kernel] if cause == 'the rules are gone' else []))
                asked = list(self.sockets.connections)
                self.sockets.connect_error = ConnectionRefusedError(errno.ECONNREFUSED, 'Connection refused')
                calls = len(self.kernel.calls)
                self.call('on')
                self.call('check')
                self.assertEqual(self.sockets.connections, asked)
                # prepare now checks the trusted binary whenever systemd starts it. An edited
                # upstream is checked by on() and then by the restart path.
                checks = [call for call in self.kernel.calls[calls:] if call[:2] == ('core', 'check')]
                expected = {'nothing': 0, 'the rules are gone': 0, 'the core is stopped': 1,
                            'another upstream': 2}[cause]
                self.assertEqual(len(checks), expected, checks)

    def test_a_host_without_resolv_conf_can_be_switched_on(self):
        """preflight reads a missing file as glibc does, so the note of the host's state must do without it too."""
        for how in ('missing', 'a link to nowhere'):
            with self.subTest(resolv_conf=how):
                self.build()
                resolver = pathlib.Path(self.box.inside('/etc/resolv.conf'))
                resolver.unlink()
                if how != 'missing':
                    resolver.symlink_to('../run/systemd/resolve/stub-resolv.conf')
                self.healthy_on()
                before = json.loads(self.state_files()['before.json'])
                self.assertIsNone(before['resolver_sha256'])
                self.assertEqual(before['resolver_link'],
                                 None if how == 'missing' else '../run/systemd/resolve/stub-resolv.conf')
                self.call('off')
                self.assert_clean()

    def test_on_returns_what_its_closing_status_returns(self):
        """A core that dies between the check and the status it ends with is reported, and not as a success."""
        for switch in ('OFF', 'ON'):
            with self.subTest(switch=switch):
                self.build()
                if switch == 'ON':
                    self.healthy_on()
                status = self.g['status']

                def closing():
                    self.kernel.take_down()
                    return status()
                self.g['status'] = closing
                result, text = self.call('on')
                self.assertEqual(result, 1, text)
                self.assertIn('核心未运行', text)
                self.g['status'] = status
                self.assertEqual(self.call('on')[0], 0)


class PathTests(Offline):
    """Rules and routes that are all in place may still not be what the kernel acts on."""

    def test_a_rule_that_comes_first_is_reported_and_nothing_is_restarted(self):
        self.healthy_on()
        self.kernel.diverted = 'tailscale0'
        writes = len(self.kernel.writes)
        said = str(self.attempt('check'))
        for word in ('tailscale0', TUN, '不是直连', 'ip rule', f'ip route show table {RTABLE}'):
            self.assertIn(word, said)
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('异常：' + said, text)
        self.assertNotIn('完整', text)
        self.assertEqual(self.kernel.writes[writes:], [], 'reporting it changes nothing')
        error = self.attempt('on')                      # nothing it can mend
        self.assertEqual(str(error), said)
        for verb in ('stop', 'start'):
            self.assertNotIn(('systemctl', verb, SERVICE), self.kernel.writes[writes:])
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.kernel.diverted = None
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_a_rule_for_the_address_the_packet_leaves_with_is_found_too(self):
        """As multi-homed hosts have them. The mark alone, without an address, does not match such a rule."""
        self.healthy_on()
        self.kernel.diverted_from = {'203.0.113.77': 'eth1'}
        self.assertIn('eth1', str(self.attempt('check')))
        self.kernel.diverted_from = {'203.0.113.78': 'eth1'}       # an address that the owner's packets do not have
        self.call('check')

    def test_a_host_without_a_default_route_is_reported(self):
        # The owner's connect() fails in its first lookup; its packets never get as far as the mark.
        self.healthy_on()
        self.kernel.unrouted = True
        said = str(self.attempt('check'))
        for word in ('Network is unreachable', PROBE, 'ip rule'):
            self.assertIn(word, said)
        self.assertEqual(self.status()[0], 1)
        self.kernel.unrouted = False
        self.call('check')

    def test_an_answer_without_a_source_address_is_asked_for_by_the_mark(self):
        self.healthy_on()
        path, seen = self.kernel.path, []

        def without(selectors):
            seen.append(selectors)
            code, out, err = path(selectors)
            item, = json.loads(out)
            item.pop('prefsrc', None)
            return code, json.dumps([item]) + '\n', err
        self.kernel.path = without
        self.call('check')
        self.assertEqual(seen, [('uid', str(OWNER.uid)), ('mark', '0x40000000')])

    def test_a_fresh_on_that_a_rule_ahead_defeats_is_not_called_complete(self):
        self.kernel.diverted = 'wg0'
        error = self.attempt('on')
        self.assertIn('wg0', str(error))
        self.assertEqual(self.status()[0], 1)
        self.assertEqual(self.kernel.table, self.g['firewall'](), 'the owner is blocked, not direct')
        self.call('off')
        self.assert_clean()

    def test_a_route_of_others_that_comes_before_the_tun_route_is_reported_in_the_words_of_ip(self):
        # In the table itself, with a smaller metric: every object of the feature is there, and the owner is blocked.
        self.healthy_on()
        foreign = {'kind': 'blackhole', 'dst': 'default', 'dev': None, 'metric': 5}
        self.kernel.routes['-4'].append(foreign)
        said = str(self.attempt('check'))
        self.assertIn('RTNETLINK answers: Invalid argument', said)
        self.assertEqual(self.status()[0], 1)
        self.assertEqual(str(self.attempt('on')), said)
        self.assertIn(foreign, self.kernel.routes['-4'], 'it is not the controller\'s to remove')
        self.kernel.routes['-4'].remove(foreign)
        self.call('check')

    def test_what_is_missing_is_named_before_the_path_it_changes(self):
        for family, route, name in (('-4', TUN_ROUTE, 'TUN 专用默认路由缺失'), ('-4', BLACKHOLE, 'IPv4 黑洞回退缺失')):
            with self.subTest(missing=name):
                self.build()
                self.healthy_on()
                self.kernel.routes[family].remove(route_of(route))
                self.assertEqual(str(self.attempt('check')), name)


class StatusTests(Offline):
    """A3 and A5: status tells a clean OFF from residue, and names a flushed guard."""

    def quick_status(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.g['status'](quick=True)
        return code, output.getvalue()

    def test_status_names_the_controller_that_answers(self):
        digest = hashlib.sha256((BASE / 'xq-user-proxyctl').read_bytes()).hexdigest()[:12]
        for report in (self.status, self.quick_status):
            self.assertIn(f'（sha256 {digest}）', report()[1])

    def test_quick_status_keeps_the_verdict_and_leaves_out_the_description(self):
        for switch in ('off', 'on', 'on, core stopped'):
            with self.subTest(switch=switch):
                self.build()
                if switch != 'off':
                    self.healthy_on()
                if switch == 'on, core stopped':
                    self.kernel.take_down()
                code, text = self.status()
                quick_code, quick = self.quick_status()
                self.assertEqual(quick_code, code, quick)
                self.assertIn('开关：' + ('OFF' if switch == 'off' else 'ON'), quick)
                self.assertNotIn('局域网：', quick)
                if code == 0:
                    self.assertIn('局域网：', text)
                    # Everything up to its last line is what the full report says first.
                    self.assertTrue(text.startswith(quick.rsplit('\n', 2)[0] + '\n'), quick)
                else:
                    self.assertEqual(quick, text, 'a failed check ends both reports at the anomaly')

    def test_normal_boot_is_clean(self):
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertIn('开关：OFF', text)
        with self.assertRaisesRegex(RuntimeError, '未开启'):
            self.call('check')
        self.assertEqual(self.kernel.writes, [])
        self.assertEqual(self.state_files(), {})

    def test_completed_off_is_clean_and_healthy_on_is_zero(self):
        self.healthy_on()
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertIn('开关：ON', text)
        self.call('off')
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertIn('开关：OFF', text)

    def test_status_while_off_says_that_its_closing_lines_describe_on(self):
        """They read "TCP 经代理", which is not what happens while the switch is off."""
        said = f'当前 OFF：{OWNER.name} 的流量和 DNS 走宿主原路径，不经本代理；以下各行说明开启后的行为。'
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertIn(said, text)
        self.assertLess(text.index(said), text.index('局域网：'))
        self.healthy_on()
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertNotIn('当前 OFF', text)

    def test_status_does_not_say_that_mdns4_minimal_asks_no_dns_server(self):
        """For a name like printer.local it first asks the default resolver for the SOA of local, as dns would.

        What can be said of it is which names it takes, and that it hands no public name to a shared service.
        """
        for switch in ('OFF', 'ON'):
            if switch == 'ON':
                self.healthy_on()
            code, text = self.status()
            self.assertEqual(code, 0, text)
            self.assertIn('开关：' + switch, text)
            self.assertIn('NSS 的 mdns4_minimal 只处理本地域名和链路本地反查，不把公网名称交给共享解析服务。', text)
            self.assertNotIn('不属于公网 DNS 查询', text)

    def test_off_with_each_kind_of_residue_is_nonzero_and_off_clears_it(self):
        kinds = {
            'unfinished phase': lambda: self.set_phase('disabling'),
            'running core': lambda: self.kernel.bring_up(),
            'guard table': lambda: self.kernel.load_table(self.g['firewall'](False)),
            'IPv4 policy rule': lambda: self.kernel.rules['-4'].append(dict(OWN_RULE_JSON)),
            'IPv6 policy rule': lambda: self.kernel.rules['-6'].append(dict(OWN_RULE_JSON)),
            'IPv4 blackhole route': lambda: self.kernel.routes['-4'].append(route_of(BLACKHOLE)),
            'IPv6 unreachable route': lambda: self.kernel.routes['-6'].append(route_of(UNREACHABLE)),
            'DNS conntrack mapping': lambda: self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE),
        }
        for kind, leave in kinds.items():
            with self.subTest(residue=kind):
                self.build()
                self.healthy_on()
                self.call('off')
                self.assert_clean()
                leave()
                before, writes = self.host(), len(self.kernel.writes)
                code, text = self.status()
                self.assertEqual(code, 1, f'{kind} reported as a clean OFF:\n{text}')
                self.assertIn('xq_proxyoff', text)
                self.assertNotIn('当前 OFF', text)
                self.assertEqual((self.host(), self.kernel.writes[writes:]), (before, []))
                self.call('off')
                self.assert_clean()

    def test_off_interrupted_after_its_first_step_is_not_reported_clean(self):
        # The reviewed case: marker gone, core still running, guard still loaded.
        self.healthy_on()
        self.injector.when(lambda step: step == ('unlink', 'enabled'), 'crash')
        self.assertIsInstance(self.attempt('off'), Crash)
        self.assertNotIn('enabled', self.state_files())
        self.assertTrue(self.kernel.core and self.kernel.table)
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('开关：OFF', text)
        self.assertIn('xq_proxyoff', text)
        self.call('off')
        self.assert_clean()

    def test_residue_without_ownership_record_is_nonzero_and_not_promised_to_off(self):
        self.kernel.load_table(self.g['firewall'](False))
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('归属记录', text)
        self.assert_refused_unchanged('off', '归属记录')

    def test_missing_conntrack_alone_is_no_residue(self):
        pathlib.Path(self.box.inside('/usr/sbin/conntrack')).unlink()
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertIn('conntrack', text)
        self.assertIn('未核验', text)

    def test_flushed_guard_while_on_is_named_plainly_and_on_rebuilds_it(self):
        self.healthy_on()
        self.kernel.table = None                               # nft flush ruleset
        code, text = self.status()
        self.assertEqual(code, 1, text)
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        for message in (text, str(caught.exception)):
            for word in ('不存在', '直连', 'xq_proxyon'):
                self.assertIn(word, message)
            self.assertNotIn('Error:', message)
            self.assertNotIn('list table', message)
        # A core restarting by itself must not attach routes to a guard that is gone.
        with self.assertRaisesRegex(RuntimeError, '^guard 不完整'):
            self.call('attach')
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertIn('dnat', self.kernel.table)
        self.assertEqual([call for call in self.kernel.calls[calls:] if call[0] == 'systemctl'
                          and call[1] in ('start', 'stop')], [], 'the running core is kept')
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_flushed_guard_with_stopped_core_does_not_claim_the_guard_is_kept(self):
        self.healthy_on()
        self.kernel.table = None
        self.kernel.take_down()
        code, text = self.status()
        self.assertEqual(code, 1)
        self.assertIn('直连', text)
        self.assertNotIn('guard 和黑洞路由保留', text)

    def test_a_stopped_core_is_named_as_stopped(self):
        self.healthy_on()
        self.kernel.take_down()                                # the core died; its TUN and TUN route went with it
        self.kernel.routes['-4'].remove(route_of(BLACKHOLE))    # the rule digest says nothing about this route
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        for message in (str(caught.exception), text):
            self.assertIn('核心未运行', message)
            self.assertIn('已加载的防直连规则与记录一致', message)
            self.assertIn('请执行 xq_proxyon 恢复', message)
            self.assertNotIn('黑洞路由保留', message)

    def test_an_altered_guard_is_not_called_effective(self):
        self.healthy_on()
        self.assertIn('counter drop', self.kernel.table)
        self.kernel.load_table(self.kernel.table.replace('counter drop', 'counter accept'))
        with self.assertRaisesRegex(RuntimeError, '与记录不一致，无法确认'):
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertNotIn('防直连仍然有效', text)
        self.call('on')
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.call('check')

    def test_a_lost_guard_is_named_before_a_configuration_that_would_be_refused(self):
        """The owner may be direct: status and check say that first, whatever else is wrong."""
        for loss, lose in LOSSES.items():
            for core in ('running', 'stopped'):
                for cause in self.CONFIGURATION:
                    with self.subTest(guard=loss, core=core, configuration=cause):
                        self.build()
                        self.healthy_on()
                        if core == 'stopped':
                            self.kernel.take_down()
                        said, _ = self.refuse(cause)
                        # While the rules are in place the configuration is what is reported, before the core: an
                        # on() would be refused for it ...
                        with self.assertRaises(REFUSALS) as caught:
                            self.call('check')
                        code, text = self.status()
                        self.assertEqual(code, 1, text)
                        for message in (str(caught.exception), text):
                            self.assertIn(said, message)
                            self.assertNotIn('核心未运行', message)
                        lose(self.kernel)
                        # ... and once they are not, that comes first.
                        with self.assertRaises(RuntimeError) as caught:
                            self.call('check')
                        code, text = self.status()
                        self.assertEqual(code, 1, text)
                        for message in (str(caught.exception), *(line for line in text.splitlines() if line.startswith('异常'))):
                            self.assertIn('不存在' if loss == 'table deleted' else '与记录不一致，无法确认', message)
                            self.assertIn('直连', message)
                            self.assertNotIn(said, message)

    def test_each_route_of_the_feature_is_required_and_restored_by_on(self):
        # Of another metric, and behind the TUN route's: PathTests has one that comes before it.
        foreign_metric = {'kind': 'blackhole', 'dst': 'default', 'dev': None, 'metric': 40000}
        for label, family, shape, extra in (('IPv4 黑洞回退', '-4', BLACKHOLE, None),
                                             ('IPv4 黑洞回退', '-4', BLACKHOLE, foreign_metric),
                                             ('IPv6 阻断路由', '-6', UNREACHABLE, None),
                                             ('TUN 专用默认路由', '-4', TUN_ROUTE, None)):
            with self.subTest(route=label, with_other_metric=bool(extra)):
                self.build()
                self.healthy_on()
                self.kernel.routes[family].remove(route_of(shape))
                if extra:
                    self.kernel.routes[family].append(dict(extra))
                with self.assertRaisesRegex(RuntimeError, label + '缺失'):
                    self.call('check')
                self.assertEqual(self.status()[0], 1)
                calls = len(self.kernel.calls)
                self.call('on')
                self.assertEqual([c for c in self.kernel.calls[calls:] if c[:2] in (('systemctl', 'start'), ('systemctl', 'stop'))],
                                 [], 'the running core is kept')
                self.call('check')

    def test_status_and_check_never_change_the_host(self):
        def observe():
            before, writes = self.host(), len(self.kernel.writes)
            self.status()
            self.attempt('check')
            self.assertEqual((self.host(), self.kernel.writes[writes:]), (before, []))
        observe()
        self.healthy_on()
        observe()
        self.kernel.table = None
        observe()
        self.kernel.take_down()
        observe()


class LostGuardTests(Offline):
    """An on() that finds its rules gone or changed blocks the owner again before it can refuse, fail or be killed."""

    def restarts(self, since):
        return [call[1] for call in self.kernel.calls[since:] if call[0] == 'systemctl' and call[1] in ('start', 'stop')]

    def lost_and_refused(self, loss='table deleted', core='running', cause='a hosts line with resolve'):
        """ON, the rules lost, and an on() that put the blocking ones back and was refused.

        Returns what that on() said and how to take its reason away.
        """
        self.healthy_on()
        LOSSES[loss](self.kernel)
        if core == 'stopped':
            self.kernel.take_down()
        said, undo = self.refuse(cause)
        self.assert_refused_blocking(said)
        return said, undo

    def test_a_refused_on_leaves_the_owner_blocked_until_the_reason_is_gone(self):
        for loss in LOSSES:
            for core in ('running', 'stopped'):
                for cause in self.NAME_SERVICE + self.CONFIGURATION:
                    with self.subTest(guard=loss, core=core, refused_for=cause):
                        self.build()
                        said, undo = self.lost_and_refused(loss, core, cause)
                        # Asked again it is refused again: the owner stays blocked, and now nothing changes at all.
                        for _ in range(2):
                            self.assert_refused_unchanged('on', said, STOPPED_BLOCKING)
                        # While the rules only block, the unit starts no core and gives none its route. The
                        # switch is on: it does not say that the proxy is switched off.
                        if core == 'stopped':
                            self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1)
                            self.assertFalse(self.kernel.core)
                            self.assertNotIn('已关闭', self.kernel.journal[-1])
                            if cause in self.NAME_SERVICE:
                                self.assertEqual(self.kernel.journal[-1], f'ExecStartPre: {PENDING}拒绝启动核心。请执行 xq_proxyon 继续')
                            else:                              # ExecStartPre looks at the configuration first
                                self.assertIn(said, self.kernel.journal[-1])
                        # ExecStartPost, and the route it adds once the core's TUN is up.
                        for hook in ('attach', 'attach_routes'):
                            with self.assertRaises(REFUSALS) as caught:
                                self.call(hook)
                            if hook == 'attach' or cause in self.NAME_SERVICE:
                                self.assertEqual(str(caught.exception), f'{PENDING}拒绝附加路由。请执行 xq_proxyon 继续')
                            else:                              # attach_routes() looks at the configuration first
                                self.assertIn(said, str(caught.exception))
                        self.assert_reported_incomplete()
                        undo()
                        calls = len(self.kernel.calls)
                        self.call('on')
                        self.assertEqual(self.kernel.table, self.g['firewall']())
                        self.assertEqual(self.restarts(calls), [] if core == 'running' else ['start'])
                        self.call('check')
                        self.assertEqual(self.status()[0], 0)

    def test_off_is_the_other_way_out_of_a_refused_on(self):
        for loss in LOSSES:
            for core in ('running', 'stopped'):
                for cause in self.NAME_SERVICE + self.CONFIGURATION:
                    with self.subTest(guard=loss, core=core, refused_for=cause):
                        self.build()
                        said, undo = self.lost_and_refused(loss, core, cause)
                        self.call('off')
                        self.assert_clean()
                        # From OFF the refusal comes before any change, and leaves the owner on the host's own network.
                        self.assertNotIn('只阻断', self.assert_refused_unchanged('on', said, kind=REFUSALS))
                        self.assert_clean()
                        undo()
                        self.healthy_on()

    def test_rules_lost_again_after_a_refusal_are_put_back_again(self):
        """The rules on record are then the ones that only block. Gone or changed, they are lost no less."""
        for first in LOSSES:
            for again, lose_again in LOSSES.items():
                with self.subTest(lost=first, then=again):
                    self.build()
                    said, undo = self.lost_and_refused(first)
                    lose_again(self.kernel)
                    with self.assertRaises(RuntimeError) as caught:
                        self.call('check')
                    self.assertIn('直连', str(caught.exception))
                    self.assertNotIn('与记录一致', str(caught.exception))
                    self.assert_refused_blocking(said)
                    undo()
                    self.call('on')
                    self.assertEqual(self.kernel.table, self.g['firewall']())
                    self.call('check')
                    self.assertEqual(self.status()[0], 0)

    def test_a_core_that_dies_while_the_rules_only_block_is_started_only_by_the_on_that_completes(self):
        said, undo = self.lost_and_refused()
        self.kernel.take_down()                                # the core dies; Restart=on-failure
        record = self.state_files().get('core.json')
        self.assertIsNotNone(record)
        self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1)
        self.assertFalse(self.kernel.core)
        self.assertEqual(self.kernel.journal[-1], f'ExecStartPre: {PENDING}拒绝启动核心。请执行 xq_proxyon 继续')
        # Refused before it writes: the record still names the entry of the core that made the DNS translations,
        # which the on() that completes reads to decide whether to delete them.
        self.assertEqual(self.state_files().get('core.json'), record)
        self.assert_reported_incomplete()                      # which now says that the core will not start
        self.assert_refused_unchanged('on', said, STOPPED_BLOCKING)
        undo()
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['start'])
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_a_first_on_whose_core_never_started_is_held_off_too_once_its_rules_are_lost(self):
        """The first on() loaded the full rules and its core did not start; systemd keeps trying. The rules are lost
        and a repair is refused: the rules that only block, now on record, keep the core from starting as well."""
        self.kernel.start_error = True
        self.assertIsInstance(self.attempt('on'), RuntimeError)
        self.kernel.start_error = False
        self.assertEqual(self.phase(), 'enabling')
        self.kernel.table = None
        said, undo = self.refuse('a hosts line with resolve')
        self.assert_refused_blocking(said)
        self.assertEqual(self.phase(), 'enabling')
        record = self.state_files().get('core.json')
        self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1)
        self.assertFalse(self.kernel.core)
        self.assertEqual(self.kernel.journal[-1], f'ExecStartPre: {PENDING}拒绝启动核心。请执行 xq_proxyon 继续')
        self.assertEqual(self.state_files().get('core.json'), record, 'the refused start changed the start record')
        undo()
        self.call('on')
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_an_off_that_cannot_finish_after_a_refusal_keeps_a_guard_where_the_rules_were_lost_again(self):
        """off() loads the rules that only block before anything else, also where the state records them already."""
        for loss in LOSSES:
            with self.subTest(lost_again=loss):
                self.build()
                self.lost_and_refused()
                LOSSES[loss](self.kernel)
                self.kernel.delete_refused = True              # the DNS translations cannot be deleted
                error = self.attempt('off')
                self.assertIsInstance(error, RuntimeError)
                self.assertIn('guard 保留', str(error))
                self.assertEqual(self.kernel.table, self.g['firewall'](False), 'the guard stays while a mapping remains')
                self.kernel.delete_refused = False
                self.call('off')
                self.assert_clean()

    def test_what_status_and_the_unit_say_while_a_repair_runs_holds_then(self):
        """Status and the unit's hooks take no lock. While state.json records the rules that only block (from their
        record until that of the full ones), check reports the switching on as not complete, in words true while the
        on() runs, and ExecStartPre refuses before it writes the core's start record: the on() goes on as if no one
        had looked, and a core that runs is not restarted. In the one command between the load of those rules and
        their record, the record still names the full rules: check says that the loaded rules are not the recorded
        ones, and ExecStartPost gives no route."""
        for loss in LOSSES:
            for core in ('running', 'stopped'):
                with self.subTest(guard=loss, core=core):
                    self.build()
                    self.healthy_on()
                    LOSSES[loss](self.kernel)
                    if core == 'stopped':
                        self.kernel.take_down()
                    seen, between = [], []

                    def observe(argv):
                        self.kernel.before = None
                        try:
                            if not json.loads(self.state_files()['state.json'])['guard_active']:
                                record = self.state_files().get('core.json')
                                seen.append((str(self.attempt('check')), str(self.attempt('prepare')),
                                             self.state_files().get('core.json') == record))
                            elif self.kernel.table == self.g['firewall'](False):
                                between.append((str(self.attempt('check')), str(self.attempt('attach'))))
                        finally:
                            self.kernel.before = observe
                    self.kernel.before = observe
                    calls = len(self.kernel.calls)
                    self.call('on')
                    self.kernel.before = None
                    self.assertEqual(self.restarts(calls), [] if core == 'running' else ['start'])
                    self.assertTrue(seen, 'the rules that only block were never on record')
                    for reported, hook, kept in seen:
                        self.assertTrue(reported.startswith(PENDING), reported)
                        self.assertEqual(hook, f'{PENDING}拒绝启动核心。请执行 xq_proxyon 继续')
                        self.assertTrue(kept, 'the refused prepare wrote the start record')
                    self.assertEqual(between, [(f'已加载的防直连规则与记录不一致，无法确认 {OWNER.name} 不会直连。'
                                                '请执行 xq_proxyon 重新加载', 'guard 不完整；拒绝附加路由')])
                    self.call('check')
                    self.assertEqual(self.status()[0], 0)

    def test_a_core_that_runs_without_its_tun_is_not_said_to_be_one_that_will_not_start(self):
        self.lost_and_refused()
        self.kernel.take_down()                                # the interface is gone ...
        self.kernel.core = True                                # ... while the unit still counts as active
        self.assert_reported_incomplete()

    def test_a_load_of_the_full_rules_that_breaks_after_the_checks_passed_is_reported_as_not_complete(self):
        for mode in ('fail', 'crash'):
            with self.subTest(mode=mode):
                self.build()
                self.healthy_on()
                self.kernel.table = None
                loads = []

                def second_load(step):
                    if step == ('nft', '-f', '-'):
                        loads.append(step)
                    return step == ('nft', '-f', '-') and len(loads) == 2
                self.injector.when(second_load, mode)
                error = self.attempt('on')
                self.assertIsNotNone(error)
                full = mode == 'crash'                         # a crash lets the load take effect, unrecorded
                if not full:
                    # The words of nft, and nothing of a reason to be dealt with: no check refused.
                    self.assertIn('nft -f -', str(error))
                    self.assertNotIn('处理好这一项', str(error))
                self.assertEqual(self.kernel.table, self.g['firewall'](full))
                with self.assertRaises(RuntimeError) as caught:
                    self.call('check')
                code, text = self.status()
                self.assertEqual(code, 1, text)
                for message in (text, str(caught.exception)):
                    for word in ('开启尚未完成', '请执行 xq_proxyon 继续'):
                        self.assertIn(word, message)
                    # Rules that are not the ones on record are not described at all.
                    self.assertEqual('只阻断' in message, not full, message)
                    self.assertEqual('与记录不一致，无法确认' in message, full, message)
                self.call('on')
                self.assertEqual(self.kernel.table, self.g['firewall']())
                self.call('check')
                self.assertEqual(self.status()[0], 0)

    def test_an_on_killed_while_it_checks_the_name_service_has_blocked_the_owner_already(self):
        """The check asks systemd about nscd. Whatever stops the controller there finds the rules loaded and recorded."""
        for loss, lose in LOSSES.items():
            with self.subTest(guard=loss):
                self.build()
                self.healthy_on()
                lose(self.kernel)
                self.injector.when(lambda step: step == ('systemctl', 'is-active', '--quiet', 'nscd.service'), 'crash')
                self.assertIsInstance(self.attempt('on'), Crash)
                self.assertEqual(self.kernel.table, self.g['firewall'](False))
                self.assert_reported_incomplete()
                calls = len(self.kernel.calls)
                self.call('on')
                self.assertEqual(self.kernel.table, self.g['firewall']())
                self.assertEqual(self.restarts(calls), [], 'the running core is kept')
                self.call('check')
                self.assertEqual(self.status()[0], 0)

    def test_the_rules_that_only_block_are_loaded_first_and_the_table_is_never_absent_afterwards(self):
        for loss, lose in LOSSES.items():
            for core in ('running', 'stopped', 'not recorded'):
                with self.subTest(guard=loss, core=core):
                    self.build()
                    self.healthy_on()
                    lose(self.kernel)
                    if core == 'stopped':
                        self.kernel.take_down()
                    elif core == 'not recorded':                   # its translations are deleted before a new core starts
                        pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()
                    seen = []

                    def watching(argv):
                        if changes_host(argv) or argv == ('systemctl', 'is-active', '--quiet', 'nscd.service'):
                            seen.append((argv[:2], self.kernel.table))
                    self.kernel.before = watching
                    self.call('on')
                    self.kernel.before = None
                    blocking, full = self.g['firewall'](False), self.g['firewall']()
                    # The first change to the host is a load of the rules, and what it loads only blocks ...
                    self.assertEqual(seen[0][0], ('nft', '-f'))
                    self.assertEqual(seen[1], (('systemctl', 'is-active'), blocking))
                    # ... the full rules follow the check, and from the first load on the table is one of the two.
                    self.assertEqual(seen[2], (('nft', '-f'), blocking))
                    self.assertEqual(seen[3][1], full)
                    self.assertLessEqual({table for _, table in seen[1:]}, {blocking, full})
                    self.assertEqual(self.kernel.table, full)
                    self.call('check')


class ResolverTests(Offline):
    """A4: each default nameserver is classified by the path the rules give it."""

    def resolver(self, text):
        self.write('/etc/resolv.conf', text)

    def test_classification_matrix(self):
        four = 'nameserver ::1\nnameserver 2001:db8::1\nnameserver 2606:4700:4700::1111\nnameserver 9.9.9.9\n'
        cases = [
            # resolv.conf, [(address, kind)], warnings, refused
            ('nameserver 127.0.0.53\n', [('127.0.0.53', 'proxied')], 0, False),
            ('nameserver 8.8.8.8\nnameserver 1.1.1.1\n', [('8.8.8.8', 'tunnel'), ('1.1.1.1', 'tunnel')], 0, False),
            ('nameserver 100.100.100.100\n', [('100.100.100.100', 'tunnel')], 0, False),
            # An address of this host outside the direct ranges is delivered locally: translated.
            ('nameserver 203.0.113.77\nnameserver 203.0.113.78\n',
             [('203.0.113.77', 'proxied'), ('203.0.113.78', 'tunnel')], 0, False),
            ('nameserver 127.0.0.1\nnameserver 127.255.255.254\n',
             [('127.0.0.1', 'proxied'), ('127.255.255.254', 'proxied')], 0, False),
            ('nameserver 192.168.1.1\n', [('192.168.1.1', 'lan')], 1, False),
            ('nameserver 10.255.255.254\n', [('10.255.255.254', 'lan')], 1, False),
            ('nameserver 172.31.0.2\nnameserver 169.254.169.253\n',
             [('172.31.0.2', 'lan'), ('169.254.169.253', 'lan')], 2, False),
            ('nameserver ::1\n', [('::1', 'blocked')], 0, True),
            ('nameserver 2001:4860:4860::8888\n', [('2001:4860:4860::8888', 'blocked')], 0, True),
            ('nameserver fd00::53\n', [('fd00::53', 'lan')], 1, False),
            ('nameserver fe80::1%eth0\n', [('fe80::1%eth0', 'lan')], 1, False),
            ('nameserver ::1\nnameserver 127.0.0.53\n', [('::1', 'blocked'), ('127.0.0.53', 'proxied')], 1, False),
            ('nameserver 1.1.1.1\nnameserver 2606:4700:4700::1111\n',
             [('1.1.1.1', 'tunnel'), ('2606:4700:4700::1111', 'blocked')], 0, False),
            ('options rotate\nnameserver 1.1.1.1\nnameserver 2606:4700:4700::1111\n',
             [('1.1.1.1', 'tunnel'), ('2606:4700:4700::1111', 'blocked')], 1, False),
            # glibc asks only the first three: a usable fourth does not help.
            (four, [('::1', 'blocked'), ('2001:db8::1', 'blocked'), ('2606:4700:4700::1111', 'blocked'),
                    ('9.9.9.9', 'unused')], 0, True),
            ('nameserver 9.9.9.9\n' + four, [('9.9.9.9', 'tunnel'), ('::1', 'blocked'), ('2001:db8::1', 'blocked'),
                                             ('2606:4700:4700::1111', 'unused'), ('9.9.9.9', 'unused')], 0, False),
            # No usable line at all: glibc falls back to 127.0.0.1.
            ('', [('127.0.0.1', 'proxied')], 0, False),
            ('# nameserver ::1\n; nameserver ::1\nsearch example.test\n', [('127.0.0.1', 'proxied')], 0, False),
            (' nameserver ::1\nnameserver\nnameserver not-an-address\nnameserver 1.2.3.4.5\n',
             [('127.0.0.1', 'proxied')], 0, False),
            (None, [('127.0.0.1', 'proxied')], 0, False),
            # glibc parses IPv4 with inet_aton and ignores the rest of the line.
            ('nameserver 127.1\nnameserver\t9.9.9.9 # trailing text\n',
             [('127.0.0.1', 'proxied'), ('9.9.9.9', 'tunnel')], 0, False),
            ('nameserver 0.0.0.0\n', [('0.0.0.0', 'proxied')], 0, False),
            # An IPv4-mapped address is reached with IPv4 packets and meets the IPv4 rules.
            ('nameserver ::ffff:8.8.8.8\nnameserver ::ffff:192.168.1.1\n',
             [('::ffff:8.8.8.8', 'tunnel'), ('::ffff:192.168.1.1', 'lan')], 1, False),
            ('nameserver ::ffff:127.0.0.53\n', [('::ffff:127.0.0.53', 'proxied')], 0, False),
            # glibc reads the whole token as IPv4 and what precedes a '%' as IPv6: the CR of a
            # CRLF file makes an entry invalid, except behind a '%', where a bad scope is ignored.
            ('nameserver ::1\r\nnameserver 192.168.1.1\r\n', [('127.0.0.1', 'proxied')], 0, False),
            ('nameserver ::1\r%lo\nnameserver 192.168.1.1%eth0\r\n', [('127.0.0.1', 'proxied')], 0, False),
            ('nameserver ::1%lo\r\n', [('::1%lo\\r', 'blocked')], 0, True),
            ('nameserver ::1%lo\r\nnameserver 192.168.1.1\r\n', [('::1%lo\\r', 'blocked')], 0, True),
            ('nameserver ::1%lo\x0b\nnameserver 2001:db8::1%\x0c\n',
             [('::1%lo\\x0b', 'blocked'), ('2001:db8::1%\\x0c', 'blocked')], 0, True),
            ('nameserver fe80::1%eth0\r\n', [('fe80::1%eth0\\r', 'lan')], 1, False),
            # glibc handles a line as a C string: a NUL ends it, and is no separator.
            ('nameserver ::1\0junk\n', [('::1', 'blocked')], 0, True),
            ('nameserver 192.168.1.1\0junk\n', [('192.168.1.1', 'lan')], 1, False),
            ('nameserver ::1%lo\0junk\nnameserver 9.9.9.9\0\n',
             [('::1%lo', 'blocked'), ('9.9.9.9', 'tunnel')], 1, False),
            ('nameserver\0 ::1\noptions\0 rotate\nnameserver 9.9.9.9\nnameserver ::1\n',
             [('9.9.9.9', 'tunnel'), ('::1', 'blocked')], 0, False),
            ('nameserver 224.0.0.251\n', [('224.0.0.251', 'lan')], 1, False),
        ]
        for text, expected, warnings, refused in cases:
            with self.subTest(resolver=text):
                if text is None:
                    pathlib.Path(self.box.inside('/etc/resolv.conf')).unlink()
                else:
                    self.resolver(text)
                paths = self.g['resolver_paths']()
                self.assertEqual([(address, kind) for address, kind, _ in paths], expected)
                lines, warned, fault = self.g['resolver_report']()
                self.assertEqual(len(lines), len(expected))
                self.assertEqual(len(warned), warnings, warned)
                self.assertEqual(fault is not None, refused, fault)
                self.assertEqual(self.g['resolver_fault'](), fault)
                for address, kind in expected:
                    if refused and kind == 'blocked':
                        self.assertIn(address, fault)

    def test_classification_uses_the_sets_the_rules_are_generated_from(self):
        rules = self.g['firewall']()
        for network in (*self.g['LAN_V4'], *self.g['LAN_V6']):
            self.assertIn(network, rules)
        self.resolver('nameserver 198.18.0.53\nnameserver fd00::53\n')
        self.assertEqual([kind for _, kind, _ in self.g['resolver_paths']()], ['tunnel', 'lan'])
        self.g.update(LAN_V4=(*self.g['LAN_V4'], '198.18.0.0/15'), LAN_V6=('fe80::/10',))
        self.assertEqual([kind for _, kind, _ in self.g['resolver_paths']()], ['lan', 'blocked'])

    def test_which_addresses_are_this_hosts_is_asked_of_the_host(self):
        self.resolver('nameserver 198.51.100.7\n')
        self.assertEqual(self.g['resolver_paths']()[0][1], 'tunnel')
        self.kernel.addresses['eth1'] = [('198.51.100.7', 32)]
        self.assertEqual(self.g['resolver_paths']()[0][1], 'proxied')
        # The direct ranges win, as in the rules: the host's own LAN address is asked directly.
        self.kernel.addresses['eth1'] = [('192.168.1.1', 24)]
        self.resolver('nameserver 192.168.1.1\n')
        self.assertEqual(self.g['resolver_paths']()[0][1], 'lan')
        # The installer classifies before it has installed iproute2; loopback needs no lookup.
        pathlib.Path(self.box.inside('/usr/sbin/ip')).unlink()
        calls = len(self.kernel.calls)
        self.resolver('nameserver 127.0.0.53\nnameserver 198.51.100.7\n')
        self.assertEqual([kind for _, kind, _ in self.g['resolver_paths']()], ['proxied', 'tunnel'])
        self.assertEqual(self.kernel.calls[calls:], [])

    def test_only_dns_to_this_host_is_translated_and_public_dns_may_enter_the_tun(self):
        port = self.dns_port()
        rules = chains(self.g['firewall']())
        local = 'ip daddr != @lan_v4 fib daddr type local'
        # One translating rule, for the owner's flows to this host only, and its zone chosen the same way.
        self.assertEqual([rule for rule in rules['dns_output'] if 'dnat' in rule], [
            f'{local} ct mark & {OWNER_MARK:#x} != 0 ct direction original meta l4proto {{ tcp, udp }} th dport 53 '
            f'ct mark set ct mark | {DNS_MARK:#x} dnat ip to 127.0.0.1:{port}'])
        self.assertEqual(len(rules['dns_output']), 2)
        self.assertEqual(rules['dns_zone_output'][1],
                         f'meta skuid {OWNER.uid} {local} meta l4proto {{ tcp, udp }} th dport 53 ct zone set {ZONE}')
        self.assertEqual([rule for rule in rules['dns_zone_output'] if 'th dport 53' in rule],
                         [rules['dns_zone_output'][1]], 'DNS to any other address must stay in the default zone')
        for active in (True, False):
            egress = chains(self.g['firewall'](active))['target_output']
            tun = f'meta nfproto ipv4 oifname "{TUN}" counter accept'
            dns = 'meta l4proto { tcp, udp } th dport 53 counter drop'
            loopback = 'oifname "lo" counter accept'
            # Into the TUN first; then no DNS anywhere else, not even to the stub on loopback.
            self.assertEqual(egress[-4:], [tun, dns, loopback, 'counter drop'])
            self.assertEqual([rule for rule in egress if 'accept' in rule and 'oifname' not in rule],
                             ['ip daddr @lan_v4 counter accept', 'ip6 daddr @lan_v6 counter accept'])

    def test_the_tun_may_only_deliver_answers_to_flows_the_owner_started(self):
        for active in (True, False):
            rules = chains(self.g['firewall'](active))
            self.assertEqual(rules['tun_input'], ['type filter hook prerouting priority -150; policy accept;',
                                                  f'iifname "{TUN}" jump from_tun'])
            # A RST for this host is never answered, so letting it in opens nothing; one for
            # another address would be forwarded where the host forwards.
            self.assertEqual(rules['from_tun'], ['ct direction reply counter return',
                                                 'tcp flags & rst == rst fib daddr type local counter return',
                                                 'counter drop'])

    def test_owner_traffic_to_a_public_address_takes_the_tun_whatever_conntrack_calls_it(self):
        """A flow somebody else began makes the owner's packet a reply to the entry.

        A reply is given no uplink exception: owner DNS to a public resolver is
        forced into the TUN by the destination rule, and every other owner
        packet to a public address reaches the TUN by the default route rule and
        the guard, in both directions. Were the reply direction allowed to keep
        the host route, a pre-seeded entry would carry the owner's packet out by
        the uplink. There must be no such rule.
        """
        elsewhere = [f'meta l4proto {{ tcp, udp }} th dport 53 ip daddr != @lan_v4 fib daddr type != local '
                     f'oifname != "{TUN}" counter drop',
                     'meta l4proto { tcp, udp } th dport 53 ip6 daddr != @lan_v6 fib daddr type != local counter drop']
        for active in (True, False):
            rules = chains(self.g['firewall'](active))
            egress = rules['target_output']
            # The two DNS guards first, then LAN; no reply exception anywhere.
            self.assertEqual(egress[:3], elsewhere + ['ip daddr @lan_v4 counter accept'])
            self.assertEqual([rule for rule in egress if 'ct direction reply' in rule], [])
        # DNS to a public resolver is forced into the TUN in either direction; nothing else
        # in the route chain returns for a public destination before the final mark.
        route = chains(self.g['firewall']())['target_route']
        self.assertEqual(route[0], 'meta l4proto { tcp, udp } th dport 53 ip daddr != @lan_v4 fib daddr type != local '
                                   f'meta mark set meta mark | {self.g["ROUTE_BIT"]:#x} return')
        self.assertEqual([rule for rule in route if 'ct direction reply' in rule], [])
        self.assertEqual(route[-1], f'meta mark set meta mark | {self.g["ROUTE_BIT"]:#x}')

    def test_owner_fin_of_a_connection_conntrack_does_not_know_is_reset_locally(self):
        # Its answer could not come back in, and the orphaned socket's retransmissions would be nobody's.
        rule = (f'meta skuid {OWNER.uid} ip daddr != @lan_v4 fib daddr type != local tcp flags & fin == fin '
                'ct state invalid counter reject with tcp reset')
        active = chains(self.g['firewall']())
        self.assertEqual(active['classify_output'][2], rule)
        # Before the nat and route chains: it must also act while the TUN is gone and the reroute fails.
        self.assertIn('priority -110', active['classify_output'][0])
        self.assertEqual([line for lines in active.values() for line in lines if 'reject with tcp reset' in line], [rule])
        self.assertNotIn('classify_output', chains(self.g['firewall'](False)))

    def test_fresh_on_refuses_an_unusable_default_resolver_before_any_change(self):
        self.resolver('nameserver ::1\nnameserver 2001:4860:4860::8888\n')
        message = self.assert_refused_unchanged('on', '::1', '2001:4860:4860::8888', '阻断')
        self.assertIn('未改动', message)
        self.assertEqual(self.state_files(), {})
        self.assertEqual(self.sockets.binds, [])

    def test_lan_default_resolver_is_allowed_shown_as_direct_and_warned_about(self):
        self.resolver('nameserver 192.168.1.1\n')
        self.healthy_on()
        # 2026-12-09 (VPS #9): the quick status leaves out the description, not the warning.
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.g['status'](quick=True)
        self.assertEqual(code, 0, output.getvalue())
        self.assertIn('警告：默认 DNS 192.168.1.1 在直连范围内，查询直接发给该服务器，不经代理', output.getvalue().splitlines())
        self.assertNotIn('局域网：', output.getvalue())
        code, text = self.status()
        self.assertEqual(code, 0, text)
        line = self.path_line(text, '192.168.1.1')
        self.assertIn('直连', line)
        self.assertIn('不经代理', line)
        self.assertIn('警告', text)
        self.assertNotIn('默认系统 DNS 和公网 DNS 查询经代理解析', text)
        # LAN-direct stays policy: nothing in the rules intercepts it.
        rules = chains(self.kernel.table)
        for rule in (rules['dns_output'][1], rules['dns_zone_output'][1]):
            self.assertIn('ip daddr != @lan_v4 fib daddr type local', rule)
        self.assertEqual(rules['target_output'][2], 'ip daddr @lan_v4 counter accept')

    def test_status_shows_the_path_of_every_default_nameserver(self):
        self.resolver('nameserver 127.0.0.53\nnameserver fd00::53\n'
                      'nameserver 2001:4860:4860::8888\nnameserver 9.9.9.9\n')
        for switch in ('OFF', 'ON'):
            if switch == 'ON':
                self.healthy_on()
            code, text = self.status()
            self.assertEqual(code, 0, text)
            self.assertIn('开关：' + switch, text)
            lines = {address: self.path_line(text, address)
                     for address in ('127.0.0.53', 'fd00::53', '2001:4860:4860::8888', '9.9.9.9')}
            self.assertIn(f'127.0.0.1:{self.dns_port()}', lines['127.0.0.53'])
            self.assertIn('DoH', lines['127.0.0.53'])
            self.assertIn('直连', lines['fd00::53'])
            self.assertIn('阻断', lines['2001:4860:4860::8888'])
            self.assertIn('不会被查询', lines['9.9.9.9'])
            self.assertNotIn('默认系统 DNS 和公网 DNS 查询经代理解析', text)

    def test_public_default_resolver_is_shown_entering_the_tun(self):
        self.resolver('nameserver 9.9.9.9\nnameserver 127.0.0.53\n')
        self.healthy_on()
        code, text = self.status()
        self.assertEqual(code, 0, text)
        line = self.path_line(text, '9.9.9.9')
        self.assertIn(TUN, line)
        self.assertIn('DoH', line)
        self.assertNotIn(f'127.0.0.1:{self.dns_port()}', line)
        self.assertNotIn('警告', text)

    def test_resolver_that_becomes_unusable_while_on_is_reported(self):
        self.healthy_on()
        self.resolver('nameserver ::1\n')
        with self.assertRaisesRegex(RuntimeError, '::1'):
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('::1', text)
        self.assertTrue(self.kernel.core and self.kernel.table, 'reporting it changes nothing')


class DnsEndpointTests(Offline):
    """Batch B: only the core can own the private DNS entry and answer from it."""

    def test_private_dns_entry_is_one_privileged_port_everywhere(self):
        port = self.dns_port()
        # Below the usual ip_unprivileged_port_start tweaks (80, 53) and bindresvport's 512-1023.
        self.assertTrue(0 < port < 53, f'private DNS entry {port} is not a safely privileged port')
        self.assertEqual(self.g['DNS_PORT'], port)
        self.g['check_config']()
        for active in (True, False):
            text = self.g['firewall'](active)
            self.assertNotIn(LEGACY_PORT, text)
            rules = chains(text)
            self.assertIn(f'meta skuid {OWNER.uid} ip daddr 127.0.0.1 meta l4proto {{ tcp, udp }} '
                          f'th dport {port} ct zone set {ZONE}', rules['dns_zone_output'])
            self.assertIn(f'ip saddr 127.0.0.1 icmp type destination-unreachable @th,240,16 {port} '
                          f'ct zone set {ZONE}', rules['dns_zone_output'])
            self.assertEqual(rules['private_dns_output'][1],
                             f'ip daddr 127.0.0.1 meta l4proto {{ tcp, udp }} th dport {port} jump private_dns_access')
        self.assertIn(f'dnat ip to 127.0.0.1:{port}', chains(self.g['firewall']())['dns_output'][-1])

    def test_only_the_core_identity_may_answer_from_the_private_dns_port(self):
        port = self.dns_port()
        for active in (True, False):
            zone = chains(self.g['firewall'](active))['dns_zone_output']
            identity = (f'ip saddr 127.0.0.1 meta l4proto {{ tcp, udp }} th sport {port} '
                        f'meta skuid != {self.g.get("CORE_UID", 0)} counter drop')
            replies = f'ip saddr 127.0.0.1 meta l4proto {{ tcp, udp }} th sport {port} ct zone set {ZONE}'
            self.assertIn(identity, zone)
            self.assertLess(zone.index(identity), zone.index(replies),
                            'a forged reply must be dropped before it can enter the DNS zone')
            # No verdict for packets without a socket: the kernel's own RST and
            # ICMP errors keep passing, so a stopped core still fails fast.
            self.assertEqual([rule for rule in zone if 'drop' in rule or 'reject' in rule], [identity])
        # The identity is one constant; the unit runs the core as that user.
        self.g['CORE_UID'] = 997
        self.assertIn('meta skuid != 997 counter drop', self.g['firewall']())

    def test_preflight_proves_the_private_dns_port_can_be_bound(self):
        port = self.dns_port()
        self.healthy_on()
        self.assertEqual(self.sockets.binds, [
            (socket.AF_INET, socket.SOCK_STREAM, ('127.0.0.1', port)),
            (socket.AF_INET, socket.SOCK_DGRAM, ('127.0.0.1', port))])
        # Like the core's listener: closing connections of a core that just stopped are no
        # obstacle (tests/core-check.py shows it on a real kernel). The UDP probe stays strict.
        self.assertEqual(self.sockets.options, [(socket.SOCK_STREAM, socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)])
        self.build()
        self.sockets.bind_error = OSError(errno.EADDRINUSE, 'Address already in use')
        self.assert_refused_unchanged('on', f'127.0.0.1:{port}')

    def threshold(self, value):
        path = pathlib.Path(self.box.inside('/proc/sys/net/ipv4/ip_unprivileged_port_start'))
        if value is None:
            path.unlink()
        else:
            path.write_text(f'{value}\n')

    def test_fresh_on_refuses_when_ordinary_users_could_bind_the_dns_port(self):
        port = self.dns_port()
        for value in (0, port - 1, port):
            with self.subTest(ip_unprivileged_port_start=value):
                self.build()
                self.threshold(value)
                message = self.assert_refused_unchanged('on', 'ip_unprivileged_port_start', '普通用户')
                self.assertIn('未改动', message)
                self.assertEqual(self.state_files(), {})
        # A kernel without the sysctl uses the fixed threshold 1024.
        for value in (port + 1, 1024, None):
            with self.subTest(ip_unprivileged_port_start=value):
                self.build()
                self.threshold(value)
                self.assertIsNone(self.g['endpoint_fault']())
                self.healthy_on()

    def test_lowered_port_threshold_while_on_is_a_fault_and_keeps_the_guard(self):
        self.healthy_on()
        self.threshold(0)
        with self.assertRaisesRegex(RuntimeError, '普通用户'):
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('ip_unprivileged_port_start', text)
        calls = len(self.kernel.calls)
        error = self.attempt('on')                             # the repair path reports it too
        self.assertIsInstance(error, RuntimeError)
        self.assertIn('普通用户', str(error))
        self.assertIn('dnat', self.kernel.table)
        self.assertTrue(self.kernel.core)
        self.assertNotIn(('systemctl', 'stop', SERVICE), self.kernel.calls[calls:])
        self.threshold(1024)
        self.call('on')
        self.assertEqual(self.status()[0], 0)

    def test_a_lowered_port_threshold_is_named_before_a_core_that_is_not_running(self):
        """xq_proxyon, the remedy for a stopped core, would start it with its entry open to any user."""
        self.healthy_on()
        self.threshold(0)
        self.kernel.take_down()
        said = 'ip_unprivileged_port_start 为 0'
        self.assertIn(said, str(self.attempt('check')))
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn(said, text)


class LoadedConfigurationTests(Offline):
    """Item 6: status and check speak of what the running core loaded, and ON reloads what changed."""

    def edit_upstream(self, port):
        self.config['outbounds'][0]['server_port'] = port
        self.write('/etc/xq-user-proxy/sing-box.json', json.dumps(self.config, indent=2) + '\n', 0o600)
        self.write('/etc/xq-user-proxy/settings.json', json.dumps(dict(
            schema=1, user=OWNER.name, uid=OWNER.uid, gid=OWNER.gid,
            proxy_ip=UPSTREAM[0], proxy_port=port)) + '\n', 0o600)
        self.g['load_settings']()               # every invocation of the controller reads them anew

    def record(self):
        data = self.state_files().get('core.json')
        return json.loads(data) if data else None

    def restarts(self, since):
        return [call[1] for call in self.kernel.calls[since:] if call[0] == 'systemctl' and call[1] in ('start', 'stop')]

    def test_start_records_what_the_core_loaded_and_off_removes_the_record(self):
        self.assertIsNone(self.record())
        self.healthy_on()
        record = self.record()
        self.assertEqual((record['loaded'], record['upstream'], record['dns_port']),
                         (True, f'{UPSTREAM[0]}:{UPSTREAM[1]}', self.dns_port()))
        calls = len(self.kernel.calls)
        self.call('on')                                        # healthy and current: nothing to do
        self.assertEqual(self.restarts(calls), [])
        self.assertEqual(self.record(), record)
        self.call('off')
        self.assertIsNone(self.record())
        self.assert_clean()

    def test_edited_upstream_is_not_claimed_and_on_reloads_it(self):
        self.healthy_on()
        old, new = f'{UPSTREAM[0]}:{UPSTREAM[1]}', f'{UPSTREAM[0]}:{UPSTREAM[1] + 1}'
        self.edit_upstream(UPSTREAM[1] + 1)
        before, writes = self.host(), len(self.kernel.writes)
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        for word in (old, '尚未加载', 'xq_proxyon'):
            self.assertIn(word, str(caught.exception))
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn(f'上游：SOCKS5 {old}（运行中的核心实际使用', text)
        self.assertIn(f'磁盘上的配置已改为 SOCKS5 {new}，尚未加载', text)
        self.assertEqual((self.host(), self.kernel.writes[writes:]), (before, []), 'reporting it changes nothing')
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.assertIsNotNone(self.kernel.table, 'the guard stays while the core is restarted')
        self.assertEqual(self.record()['upstream'], new)
        self.call('check')
        code, text = self.status()
        self.assertEqual(code, 0, text)
        self.assertIn(f'上游：SOCKS5 {new}（TCP 和 UDP', text)
        self.assertNotIn('尚未加载', text)
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), [])

    def test_a_replaced_core_binary_is_named_and_on_restarts_the_core(self):
        self.healthy_on()
        self.write(CORE_PATH, 'sing-box 1.13\n', 0o755)
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn(f'{CORE_PATH} 在核心启动之后被替换，运行中的仍是替换前的程序', text)
        self.assertIn('请执行 xq_proxyon 重新加载', text)
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.assertEqual(self.record()['core'], hashlib.sha256(b'sing-box 1.13\n').hexdigest())
        self.assertEqual(self.status()[0], 0)

    def test_a_replaced_core_binary_that_rejects_the_configuration_does_not_stop_the_core(self):
        """2026-12-09 (VPS #7): on() checks the binary on disk before it stops the core that works; a
        refusal leaves that core running, with its TUN and route, and names the binary."""
        self.healthy_on()
        self.write(CORE_PATH, 'sing-box 1.15\n', 0o755)
        self.kernel.core_complaint = 'decode config: inbounds[0].stack: unknown stack "gvisor"'
        calls = len(self.kernel.calls)
        with self.assertRaises(RuntimeError) as caught:
            self.call('on')
        said = str(caught.exception)
        self.assertIn(f'{CORE_PATH} 在核心启动之后被替换，新的程序不接受控制器生成的配置'
                      '（sing-box check：FATAL[0000] decode config: inbounds[0].stack: unknown stack "gvisor"）', said)
        self.assertIn('没有停止正在运行的核心', said)
        self.assertEqual(self.restarts(calls), [])
        self.assertTrue(self.kernel.core)
        self.assertEqual(self.phase(), 'on')
        # Put back what passes the check: the same on() restarts the core onto it.
        self.kernel.core_complaint = None
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.assertEqual(self.status()[0], 0)

    def test_a_core_recorded_by_an_earlier_controller_is_kept_after_an_in_place_update(self):
        """Records written before 2026-12-06 note no binary; replacing the controller alone restarts nothing."""
        self.healthy_on()
        path = pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json'))
        record = json.loads(path.read_text())
        del record['core']
        path.write_text(json.dumps(record))
        self.assertEqual(self.status()[0], 0)
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), [])
        self.write(CORE_PATH, 'sing-box 1.13\n', 0o755)    # unknown for such a record: not claimed either way
        self.assertEqual(self.status()[0], 0)

    def test_guard_is_never_absent_while_on_reloads_the_core(self):
        self.healthy_on()
        self.edit_upstream(UPSTREAM[1] + 1)
        seen = []

        def watching(argv):
            if argv[0] == 'systemctl' and argv[1] in ('stop', 'start'):
                kernel = self.kernel
                seen.append((argv[1], kernel.table is not None and 'counter drop' in kernel.table,
                             route_of(BLACKHOLE) in kernel.routes['-4'], OWN_RULE_JSON in kernel.rules['-4']))
        self.kernel.before = watching
        self.call('on')
        self.assertEqual(seen, [('stop', True, True, True), ('start', True, True, True)])

    def test_core_restarted_by_systemd_is_recorded_with_what_it_then_loaded(self):
        self.healthy_on()
        self.edit_upstream(UPSTREAM[1] + 1)
        self.kernel.take_down()                                # the core crashed
        self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 0)   # Restart=on-failure
        self.assertEqual(self.record()['upstream'], f'{UPSTREAM[0]}:{UPSTREAM[1] + 1}')
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_configuration_edited_while_the_core_starts_is_not_confirmed(self):
        self.kernel.starting = lambda: self.edit_upstream(UPSTREAM[1] + 1)
        seen = []
        self.kernel.before = lambda argv: seen.append(argv) if argv[0] == 'ip' and 'replace' in argv and TUN in argv else None
        error = self.attempt('on')
        self.kernel.before = None
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(seen, [], 'a core whose configuration cannot be vouched for gets no route')
        self.assertFalse(self.kernel.core, 'systemd stops a unit whose ExecStartPost failed')
        self.assertIsNotNone(self.kernel.table, 'the guard stays')
        self.assertFalse((self.record() or {}).get('loaded'))
        self.assertEqual(self.status()[0], 1)
        self.kernel.starting = None
        self.call('on')                                        # the next start loads the edited files
        self.call('check')
        self.assertEqual(self.record()['upstream'], f'{UPSTREAM[0]}:{UPSTREAM[1] + 1}')

    def test_prepare_and_attach_refuse_without_an_enabled_switch(self):
        for verb in ('prepare', 'attach'):
            with self.subTest(verb=verb):
                self.build()
                self.assertIsInstance(self.attempt(verb), REFUSALS)       # never switched on: no state
                self.healthy_on()
                self.call('off')
                with self.assertRaisesRegex(RuntimeError, '已关闭'):
                    self.call(verb)
                self.assertIsNone(self.record())

    def test_restart_with_the_entry_where_it_was_keeps_the_translations_and_needs_no_conntrack(self):
        self.healthy_on()
        self.kernel.add_flow(DNS_MARK | OWNER_MARK, ZONE)
        flows = list(self.kernel.flows)
        self.edit_upstream(UPSTREAM[1] + 1)
        pathlib.Path(self.box.inside('/usr/sbin/conntrack')).unlink()
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.assertEqual(self.kernel.flows, flows)
        self.assertNotIn('conntrack', [call[0] for call in self.kernel.calls[calls:]])

    def test_core_whose_entry_may_have_moved_is_not_stopped_while_conntrack_is_unusable(self):
        self.healthy_on()
        pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()
        pathlib.Path(self.box.inside('/usr/sbin/conntrack')).unlink()
        calls = len(self.kernel.calls)
        with self.assertRaisesRegex(RuntimeError, 'conntrack'):
            self.call('on')
        self.assertEqual(self.restarts(calls), [], 'refused before anything is stopped')
        self.assertTrue(self.kernel.core)
        self.assertIsNotNone(self.kernel.table)

    def test_start_record_that_cannot_be_read_is_a_fault_that_on_repairs(self):
        self.healthy_on()
        pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).write_text('{ not json')
        with self.assertRaisesRegex(RuntimeError, '无法读取'):
            self.call('check')
        self.assertEqual(self.status()[0], 1)
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.call('check')

    def test_core_that_lost_its_tun_is_restarted_by_on(self):
        self.healthy_on()
        kernel = self.kernel
        kernel.take_down()                                     # the interface and its routes are gone...
        kernel.core = True                                     # ...while the unit still counts as active
        kernel.routes['-4'].remove(route_of(BLACKHOLE))
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        for message in (str(caught.exception), text):
            self.assertIn(f'TUN {TUN} 不存在', message)
            self.assertIn('已加载的防直连规则与记录一致', message)
            self.assertIn('请执行 xq_proxyon 恢复', message)
            self.assertNotIn('黑洞路由保留', message)
        calls = len(kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.call('check')

    def test_rules_reloaded_by_the_earlier_controller_are_not_taken_for_current(self):
        """The earlier controller, run once more, loads its table and records that table's digest.

        It knows nothing of guard_source and leaves it as this controller wrote it.
        """
        self.healthy_on()
        state = pathlib.Path(self.box.inside('/run/xq-user-proxy/state.json'))
        self.kernel.load_table(self.kernel.table.replace('fib daddr type local ', ''))
        data = json.loads(state.read_text())
        data['guard_digest'] = self.g['firewall_digest']()
        state.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, '不是当前'):
            self.call('check')
        self.call('on')
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.call('check')

    def test_core_without_a_start_record_is_restarted_by_on(self):
        self.healthy_on()
        pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()
        with self.assertRaisesRegex(RuntimeError, '记录'):
            self.call('check')
        self.assertEqual(self.status()[0], 1)
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.call('check')

    def test_rules_of_another_controller_version_are_replaced_and_a_current_core_is_kept(self):
        self.healthy_on()
        state = pathlib.Path(self.box.inside('/run/xq-user-proxy/state.json'))
        older = self.kernel.table.replace('counter drop\n  }\n  chain private_dns_output', 'drop\n  }\n  chain private_dns_output')
        self.assertNotEqual(older, self.kernel.table)
        self.kernel.load_table(older)                          # loaded by another version, and recorded by it
        data = json.loads(state.read_text())
        data.update(guard_digest=self.g['firewall_digest'](), guard_source='another version')
        state.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, '不是当前'):
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('防直连仍然有效', text)
        calls = len(self.kernel.calls)
        self.call('on')
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.assertEqual(self.restarts(calls), [], 'a core that runs the current configuration is kept')
        self.call('check')

    def test_rules_of_another_controller_version_stay_loaded_when_on_is_refused(self):
        """They are the rules on record and they keep the owner from going out direct: nothing is lost."""
        self.healthy_on()
        state = pathlib.Path(self.box.inside('/run/xq-user-proxy/state.json'))
        self.kernel.load_table(self.kernel.table.replace('counter drop\n  }\n  chain private_dns_output',
                                                         'drop\n  }\n  chain private_dns_output'))
        data = json.loads(state.read_text())
        data.update(guard_digest=self.g['firewall_digest'](), guard_source='another version')
        state.write_text(json.dumps(data))
        for cause in ('a hosts line with resolve', 'a key outside the scope'):
            with self.subTest(refused_for=cause):
                said, undo = self.refuse(cause)
                self.assertNotIn('只阻断', self.assert_refused_unchanged('on', said))
                undo()
        self.call('on')
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.call('check')

    def test_state_left_by_the_controller_before_this_one_is_taken_over_by_on(self):
        """An installation switched on by the previous controller, upgraded in place while ON."""
        self.healthy_on()
        state = pathlib.Path(self.box.inside('/run/xq-user-proxy/state.json'))
        earlier = self.kernel.table.replace('fib daddr type local ', '')        # its rules translated all DNS
        self.kernel.load_table(earlier)
        data = json.loads(state.read_text())
        del data['guard_source']                               # it recorded neither of these
        data['guard_digest'] = self.g['firewall_digest']()
        state.write_text(json.dumps(data))
        pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()
        flows = list(self.kernel.flows)
        self.assertEqual(self.status()[0], 1)
        seen = []
        self.kernel.before = lambda argv: seen.append(self.kernel.table is not None) if changes_host(argv) else None
        calls = len(self.kernel.calls)
        self.call('on')
        self.kernel.before = None
        self.assertTrue(all(seen), 'the upgrade never leaves the owner without a guard')
        self.assertEqual(self.kernel.table, self.g['firewall']())
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        # The translations lead to the earlier core's entry, which the rules no longer send to:
        # they go, between the old core and the new one, and nothing else in conntrack does.
        self.assertTrue([flow for flow in flows if flow[0] & DNS_MARK], 'the scenario needs a translation')
        self.assertEqual(self.kernel.flows, [flow for flow in flows if not flow[0] & DNS_MARK])
        steps = (('systemctl', 'stop'), ('conntrack', '-D'), ('systemctl', 'start'))
        self.assertEqual([call[:2] for call in self.kernel.calls[calls:] if call[:2] in steps], list(steps))
        self.call('check')
        self.assertEqual(self.status()[0], 0)
        self.call('off')
        self.assert_clean()

    def test_on_starts_a_core_whose_start_limit_was_hit(self):
        """systemd refuses every start, manual ones included, until reset-failed (systemd.unit(5), systemctl(1))."""
        def crash_looped():                                    # Restart=on-failure gave up
            self.healthy_on()
            self.kernel.take_down()
            self.kernel.starts = self.kernel.start_burst
            self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1, 'the scenario')

        def restarted_then_edited():                           # up on systemd's last attempt, then edited
            self.healthy_on()
            self.kernel.starts = self.kernel.start_burst
            self.edit_upstream(UPSTREAM[1] + 1)

        def switched_off():                                    # a new ON soon after an OFF
            self.healthy_on()
            self.kernel.starts = self.kernel.start_burst
            self.call('off')
        for prepare in (crash_looped, restarted_then_edited, switched_off):
            with self.subTest(prepare.__name__):
                self.build()
                prepare()
                self.call('on')
                self.call('check')

    def test_attach_waits_for_the_tun_address_and_gives_up_with_the_guard_kept(self):
        looks = []

        def addressed_a_moment_later(argv):                    # the core addresses its new TUN after five looks
            if argv == ('ip', '-j', '-4', 'address', 'show', 'dev', TUN):
                looks.append(argv)
                self.kernel.tun_addresses = [('172.30.254.1', 32)] if len(looks) > 5 else []
        self.kernel.before = addressed_a_moment_later
        self.call('on')
        self.call('check')
        self.assertGreaterEqual(len(self.sleeps), 5, 'attach waits between its looks')
        self.build()
        self.kernel.tun_addresses = []                         # the core never addresses it
        self.assertIsInstance(self.attempt('on'), RuntimeError)
        self.assertFalse(self.kernel.core, 'systemd stops a unit whose ExecStartPost failed')
        self.assertIn('counter drop', self.kernel.table)
        self.assertNotIn(route_of(TUN_ROUTE), self.kernel.routes['-4'])
        self.assertEqual(self.status()[0], 1)

    def test_the_tun_alone_gets_ipv6_off_and_loose_reverse_path_filtering(self):
        self.healthy_on()
        sysctl = lambda path: pathlib.Path(self.box.inside('/proc/sys/net/' + path)).read_text()
        self.assertEqual(sysctl(f'ipv6/conf/{TUN}/disable_ipv6'), '1\n')
        self.assertEqual(sysctl(f'ipv4/conf/{TUN}/rp_filter'), '2\n')

    def test_a_core_restarted_by_systemd_gets_no_route_while_its_surroundings_are_wrong(self):
        def rule_gone():
            self.kernel.rules['-4'] = []

        def tun_in_main():
            self.kernel.main_extra = [{'dst': '198.51.100.0/24', 'dev': TUN, 'scope': 'link', 'flags': []}]

        def switched_off_meanwhile():                          # off() runs while attach looks at the main table
            enabled = pathlib.Path(self.box.inside('/run/xq-user-proxy/enabled'))
            self.kernel.before = lambda argv: argv[-2:] == ('table', 'main') and enabled.unlink()
        for break_it in (rule_gone, tun_in_main, switched_off_meanwhile):
            with self.subTest(break_it.__name__):
                self.build()
                self.healthy_on()
                self.kernel.take_down()                        # the core crashed
                break_it()
                self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1)   # Restart=on-failure
                self.kernel.before = None
                self.assertFalse(self.kernel.core, 'systemd stops a unit whose ExecStartPost failed')
                self.assertNotIn(route_of(TUN_ROUTE), self.kernel.routes['-4'])

    def test_systemd_starts_no_core_with_a_configuration_outside_the_scope(self):
        self.healthy_on()
        self.kernel.take_down()                                # the core crashed ...
        self.config['inbounds'][0]['auto_route'] = True        # ... after its configuration was edited
        self.write('/etc/xq-user-proxy/sing-box.json', json.dumps(self.config, indent=2) + '\n', 0o600)
        seen = []
        self.kernel.starting = lambda: seen.append('the core reads its configuration')
        self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1)   # Restart=on-failure
        self.assertEqual(seen, [], 'ExecStartPre refuses before the core starts')
        self.assertFalse(self.kernel.core)

    def test_translations_toward_an_unknown_or_other_entry_are_deleted_by_on(self):
        for record in (json.dumps({'loaded': True, 'dns_port': int(LEGACY_PORT)}), '{ not json'):
            with self.subTest(record=record):
                self.build()
                self.healthy_on()
                path = pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json'))
                if record.startswith('{ not'):
                    path.write_text(record)
                else:
                    path.write_text(json.dumps(dict(json.loads(path.read_text()), **json.loads(record))))
                self.assertTrue([flow for flow in self.kernel.flows if flow[0] & DNS_MARK], 'the scenario')
                self.call('on')
                self.assertEqual([flow for flow in self.kernel.flows if flow[0] & DNS_MARK], [])
                self.call('check')

    def unrecorded_core(self):
        """ON with a core nobody recorded: its entry may not be the one the rules send to."""
        self.healthy_on()
        pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()

    def test_translating_stops_while_the_translations_of_a_core_that_is_gone_are_deleted(self):
        self.unrecorded_core()
        guarded, seen = [], []

        def watching(argv):
            table = self.kernel.table or ''
            if changes_host(argv):
                guarded.append('counter drop' in table)
            if argv[:2] in (('systemctl', 'stop'), ('conntrack', '-D'), ('systemctl', 'start')):
                seen.append((argv[1], 'dnat ip to' in table))
        self.kernel.before = watching
        self.call('on')
        self.kernel.before = None
        self.assertTrue(all(guarded), 'the guard stays loaded at every step')
        self.assertEqual(seen, [('stop', True), ('-D', False), ('start', True)])
        self.call('check')

    def test_owner_queries_do_not_defeat_an_on_that_replaces_an_unrecorded_core(self):
        """With the core stopped the entry refuses at once; a resolver that does not
        pause asks again before every step the controller takes."""
        self.unrecorded_core()
        self.kernel.before = lambda argv: self.kernel.owner_asks()
        calls = len(self.kernel.calls)
        self.call('on')
        self.kernel.before = None
        self.assertEqual(self.restarts(calls), ['stop', 'start'])
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_owner_queries_do_not_defeat_the_retry_of_a_first_start_that_failed(self):
        self.kernel.start_error = True
        self.assertIsInstance(self.attempt('on'), RuntimeError)
        self.assertIsNone(self.record(), 'the scenario: the core failed before its start was recorded')
        self.kernel.start_error = False
        self.kernel.before = lambda argv: self.kernel.owner_asks()
        self.call('on')
        self.kernel.before = None
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def interrupt_on_during_dns_cleanup(self):
        self.unrecorded_core()
        self.injector.when(lambda step: step[:2] == ('conntrack', '-D'), 'crash')
        self.assertIsInstance(self.attempt('on'), Crash)
        self.assertIn('enabled', self.state_files())
        self.assertIn('counter drop', self.kernel.table)
        self.assertNotIn('dnat ip to', self.kernel.table)

    def test_an_on_interrupted_while_translating_is_stopped_says_so_and_is_resumed(self):
        self.interrupt_on_during_dns_cleanup()
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        for message in (text, str(caught.exception)):
            self.assertIn('开启尚未完成', message)
            self.assertIn('请执行 xq_proxyon 继续', message)
            self.assertNotIn('未开启', message)
            # The rules are the ones on record: say so, and do not warn of direct traffic that cannot happen.
            self.assertIn('与记录一致', message)
            self.assertIn('只阻断', message)
            self.assertNotIn('与记录不一致', message)
        # A core that systemd started by itself now would run without the rules that lead to it.
        self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 1)
        self.assertFalse(self.kernel.core)
        self.call('on')
        self.assertIn('dnat ip to', self.kernel.table)
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_an_on_stopped_after_it_reloaded_the_full_rules_does_not_claim_they_only_block(self):
        """The full rules are loaded again, the state still records the inactive ones."""
        self.unrecorded_core()
        loads = []

        def third_load(step):
            if step == ('nft', '-f', '-'):
                loads.append(step)
                return len(loads) == 3
            return False
        self.injector.when(third_load, 'crash')
        self.assertIsInstance(self.attempt('on'), Crash)
        self.assertIn('dnat ip to', self.kernel.table)
        self.assertIs(json.loads(self.state_files()['state.json'])['guard_active'], False)
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        for message in (text, str(caught.exception)):
            for word in ('开启尚未完成', '与记录不一致', '无法确认', '请执行 xq_proxyon 继续'):
                self.assertIn(word, message)
            self.assertNotIn('只阻断', message)
        self.call('on')
        self.call('check')
        self.assertEqual(self.status()[0], 0)

    def test_rules_altered_after_an_interrupted_on_are_not_described_as_blocking(self):
        alterations = {
            'emptied': lambda: self.kernel.load_table(emptied(self.kernel.table)),       # nft flush table
            'replaced': lambda: self.kernel.load_table(self.g['firewall']().replace('fib daddr type local ', '')),
        }
        for name, alter in alterations.items():
            with self.subTest(alteration=name):
                self.build()
                self.interrupt_on_during_dns_cleanup()
                alter()
                code, text = self.status()
                self.assertEqual(code, 1, text)
                with self.assertRaises(RuntimeError) as caught:
                    self.call('check')
                for message in (text, str(caught.exception)):
                    for word in ('开启尚未完成', '与记录不一致', '无法确认', '请执行 xq_proxyon 继续'):
                        self.assertIn(word, message)
                    self.assertNotIn('只阻断', message)
                self.call('on')
                self.assertEqual(self.kernel.table, self.g['firewall']())
                self.call('check')

    def test_rules_emptied_while_on_are_not_called_kept(self):
        for running in (True, False):
            with self.subTest(core_running=running):
                self.build()
                self.healthy_on()
                if not running:
                    self.kernel.take_down()
                self.kernel.load_table(emptied(self.kernel.table))
                code, text = self.status()
                self.assertEqual(code, 1, text)
                with self.assertRaises(RuntimeError) as caught:
                    self.call('check')
                for message in (text, str(caught.exception)):
                    for word in ('与记录不一致', '无法确认', '不会直连', '请执行 xq_proxyon 重新加载'):
                        self.assertIn(word, message)
                    self.assertNotIn('guard 和黑洞路由保留', message)
                    self.assertNotIn('开启尚未完成', message)
                self.call('on')
                self.assertEqual(self.kernel.table, self.g['firewall']())
                self.call('check')

    def test_a_guard_flushed_after_an_interrupted_on_reports_possible_direct_traffic(self):
        self.interrupt_on_during_dns_cleanup()
        self.kernel.table = None
        with self.assertRaises(RuntimeError) as caught:
            self.call('check')
        code, text = self.status()
        self.assertEqual(code, 1, text)
        for message in (text, str(caught.exception)):
            self.assertIn(f'表 inet {TABLE} 不存在', message)
            self.assertIn('可能正在直连', message)

    def test_an_on_refused_after_an_interrupted_one_puts_back_the_rules_that_only_block_where_they_were_lost(self):
        for loss in (None, *LOSSES):
            with self.subTest(guard=loss or 'in place'):
                self.build()
                self.interrupt_on_during_dns_cleanup()         # the rules that only block are on record and loaded
                if loss:
                    LOSSES[loss](self.kernel)
                said, undo = self.refuse('a hosts line with resolve')
                if loss:
                    self.assert_refused_blocking(said)
                else:
                    # Nothing is lost and nothing is loaded; on() names the state it leaves all the same.
                    self.assert_refused_unchanged('on', said, STOPPED_BLOCKING)
                    self.assert_reported_incomplete()
                undo()
                self.call('on')
                self.assertEqual(self.kernel.table, self.g['firewall']())
                self.call('check')


class TunStartTests(Offline):
    """ExecStartPost gives the TUN its route only once the core has set the TUN up.

    sing-box gives its TUN the address first and sets the link up afterwards,
    and the kernel refuses a route through a device that is not up. Here the
    core sets the link up `up_delay` seconds of the controller's own pauses
    after the address, or never.
    """

    def route_requests(self, since=0):
        return [call for call in self.kernel.calls[since:]
                if call[:4] == ('ip', '-4', 'route', 'replace') and TUN in call]

    def failed_start(self):
        """ON whose core never sets its TUN up: what systemd logged for that start."""
        self.kernel.up_delay = None
        calls = len(self.kernel.calls)
        error = self.attempt('on')
        self.assertIsInstance(error, RuntimeError)
        self.assertIn(f'systemctl start {SERVICE}', str(error))
        self.assertEqual(len(self.kernel.journal), 1, self.kernel.journal)
        self.assertEqual(self.route_requests(calls), [], f'a route the kernel refuses was asked for: {self.kernel.journal}')
        return self.kernel.journal[0]

    def test_the_route_waits_until_the_core_has_set_its_tun_up(self):
        self.kernel.up_delay = 0.35
        up_when_asked = []
        self.kernel.before = lambda argv: (up_when_asked.append(self.kernel.tun_up())
                                           if argv[:4] == ('ip', '-4', 'route', 'replace') and TUN in argv else None)
        error = self.attempt('on')
        self.assertIsNone(error, f'{error}\njournal: {self.kernel.journal}')
        self.assertEqual(up_when_asked, [True])
        self.assertGreaterEqual(self.kernel.clock, 0.35)
        self.call('check')
        self.assertEqual(self.status()[0], 0)
        # The same when systemd restarts a core that died: ExecStartPost on its own.
        self.kernel.take_down()
        self.assertEqual(self.kernel.answer_systemctl(('start', SERVICE), None)[0], 0, self.kernel.journal)
        self.assertEqual(up_when_asked, [True, True])
        self.call('check')

    def test_a_tun_that_never_comes_up_is_given_up_truthfully_and_the_guard_stays(self):
        reason = self.failed_start()
        for word in ('ExecStartPost', '查询 50 次、等待至少 5 秒后', f'TUN {TUN}', '172.30.254.1/32', '未启用', '保留 guard'):
            self.assertIn(word, reason)
        self.assertAlmostEqual(sum(self.sleeps), 5.0, msg='the whole budget is waited for')
        self.assertFalse(self.kernel.core, 'systemd stops a unit whose ExecStartPost failed')
        self.assertIn('dnat ip to', self.kernel.table)
        self.assertIn(route_of(BLACKHOLE), self.kernel.routes['-4'])
        self.assertIn(OWN_RULE_JSON, self.kernel.rules['-4'])
        code, text = self.status()
        self.assertEqual(code, 1, text)
        self.assertIn('核心未运行', text)

    def test_on_reports_the_failed_start_and_a_second_on_recovers(self):
        self.failed_start()
        self.assertEqual(self.phase(), 'enabling')
        self.assertIn('enabled', self.state_files())
        self.kernel.up_delay = 0.35                            # the next start of the core is an ordinary one
        error = self.attempt('on')
        self.assertIsNone(error, f'{error}\njournal: {self.kernel.journal}')
        self.call('check')
        self.assertEqual(self.phase(), 'on')
        self.assertEqual(self.status()[0], 0)

    def test_a_core_that_dies_while_attach_waits_is_reported_as_a_missing_tun(self):
        polls = []

        def dying(argv):
            if argv == ('ip', '-j', '-4', 'address', 'show', 'dev', TUN):
                polls.append(argv)
                if len(polls) == 3:
                    self.kernel.take_down()                    # the TUN goes with the core
        self.kernel.before = dying
        reason = self.failed_start()
        self.assertIn(f'查不到 TUN {TUN}', reason)
        self.assertIn(f'Device "{TUN}" does not exist.', reason)
        self.assertNotIn('未启用', reason)

    def test_an_ip_failure_is_reported_in_its_own_words_not_as_a_missing_tun(self):
        answer, query = self.kernel.answer_ip, ('-j', '-4', 'address', 'show', 'dev', TUN)
        self.kernel.answer_ip = lambda a, data: ((2, '', 'Cannot send dump request: Operation not permitted\n')
                                                 if a == query else answer(a, data))
        reason = self.failed_start()
        self.assertIn('ip 退出码 2：Cannot send dump request: Operation not permitted', reason)
        self.assertNotIn('没有 TUN', reason)
        self.assertIn('查询 50 次、等待至少 5 秒后', reason)

    def test_a_tun_with_another_address_is_reported_with_the_address_it_has(self):
        self.kernel.tun_addresses = [('172.30.254.1', 24)]
        reason = self.failed_start()
        self.assertIn('172.30.254.1/24', reason)
        self.assertIn('不是唯一的 172.30.254.1/32', reason)

    def test_a_tun_that_is_up_with_a_second_address_is_not_given_the_route(self):
        self.kernel.tun_addresses = [('172.30.254.1', 32), ('172.30.254.9', 32)]   # the TUN is up at once
        calls = len(self.kernel.calls)
        self.assertIsInstance(self.attempt('on'), RuntimeError)
        self.assertEqual(self.route_requests(calls), [], self.kernel.journal)
        self.assertEqual(len(self.kernel.journal), 1, self.kernel.journal)
        self.assertIn('172.30.254.1/32、172.30.254.9/32', self.kernel.journal[0])

    def test_a_tun_without_an_ipv4_address_is_not_reported_as_missing(self):
        self.kernel.tun_addresses = []
        reason = self.failed_start()
        self.assertIn('现有：无', reason)
        self.assertNotIn(f'查不到 TUN {TUN}', reason)

    def test_a_tun_that_is_up_without_a_carrier_gets_its_route(self):
        # As ip prints a TUN whose queue nobody holds: NO-CARRIER and UP, no LOWER_UP. The kernel takes the route.
        self.kernel.carrier = False
        error = self.attempt('on')
        self.assertIsNone(error, f'{error}\njournal: {self.kernel.journal}')
        self.assertIn(route_of(TUN_ROUTE), self.kernel.routes['-4'])


class FailureInjectionTests(Offline):
    """Batch A acceptance: whatever step of ON or OFF breaks, repeated OFF ends clean."""

    def survive(self, prepare, operation):
        self.build()
        prepare()
        start = self.injector.count
        self.assertIsNone(self.attempt(operation), 'the undisturbed operation must succeed')
        steps = self.injector.count - start
        self.assertGreater(steps, 10)
        stuck = []
        for offset in range(steps):
            for mode in ('fail', 'crash'):
                self.build()
                prepare()
                self.injector.at(offset, mode)
                self.attempt(operation)
                label = self.injector.fired
                self.assertIsNotNone(label, f'step {offset} of {operation} was never reached')
                problem = self.recover()
                if problem:
                    stuck.append(f'{mode} at step {offset} ({" ".join(label)}): {problem}')
        if stuck:
            self.fail(f'{len(stuck)} of {2 * steps} injected failures in {operation} leave a state '
                      'that repeated OFF does not clean:\n' + '\n'.join(stuck[:12]))
        return steps

    def recover(self):
        """Repeat OFF without further failures; None when it ends clean and ON works again."""
        error = None
        for _ in range(3):
            error = self.attempt('off')
            if error is None:
                break
        if error is not None:
            return f'OFF keeps failing: {error}'
        dirt = self.dirt()
        if dirt:
            return 'OFF returned success but left ' + dirt
        error = self.attempt('on') or self.attempt('check')
        return f'ON after the recovery fails: {error}' if error else None

    def test_failure_at_every_step_of_a_fresh_on(self):
        self.survive(lambda: None, 'on')

    def test_failure_at_every_step_of_an_on_that_repairs_a_stopped_core(self):
        def stopped_core():
            self.healthy_on()
            self.kernel.take_down()
        self.survive(stopped_core, 'on')

    def test_failure_at_every_step_of_an_on_that_rebuilds_a_flushed_ruleset(self):
        def flushed():
            self.healthy_on()
            self.kernel.table = None
            self.kernel.rules['-4'] = []
        self.survive(flushed, 'on')

    def test_failure_at_every_step_of_an_on_that_puts_back_a_lost_guard_and_is_refused(self):
        """Until the rules that only block are loaded the owner may be direct, and no longer.

        Nothing reports success, only a controller that loaded the rules says that they block, and both ways out
        work.
        """
        load = ('nft', '-f', '-')
        for loss in LOSSES:
            for cause in ('a hosts line with resolve', 'a key outside the scope'):
                def refused():
                    self.build()
                    self.healthy_on()
                    LOSSES[loss](self.kernel)
                    return self.refuse(cause)
                said, _ = refused()
                lost, blocking = self.kernel.table, self.g['firewall'](False)
                start = self.injector.count
                self.assertIsInstance(self.attempt('on'), RuntimeError)
                steps = self.injector.count - start
                self.assertGreater(steps, 5)
                for offset in range(steps):
                    for mode in ('fail', 'crash'):
                        for way_out in ('the reason is taken away', 'off'):
                            with self.subTest(guard=loss, refused_for=cause, step=offset, mode=mode, way_out=way_out):
                                _, undo = refused()
                                writes = len(self.kernel.writes)
                                self.injector.at(offset, mode)
                                error = self.attempt('on')
                                label = self.injector.fired
                                self.assertIsNotNone(label, f'step {offset} was never reached')
                                self.assertIsNotNone(error, 'an on() that is refused must not succeed')
                                loaded = load in self.kernel.writes[writes:] and (label, mode) != (load, 'fail')
                                self.assertEqual(self.kernel.table, blocking if loaded else lost, f'after {mode} at {label}')
                                if not loaded:
                                    self.assertNotIn('只阻断', str(error))
                                if (label, mode) == (load, 'fail'):
                                    self.assertIn('nft -f -', str(error), 'a load that failed is reported in the words of nft')
                                self.assertEqual(self.status()[0], 1)
                                # The next on(), refused again, ends with the blocking rules on record. One more changes nothing.
                                self.assertIsInstance(self.attempt('on'), RuntimeError)
                                self.assertEqual(self.kernel.table, blocking)
                                self.assert_reported_incomplete()
                                self.assert_refused_unchanged('on', said, STOPPED_BLOCKING)
                                if way_out == 'the reason is taken away':
                                    undo()
                                    self.call('on')
                                    self.call('check')
                                    self.assertEqual(self.status()[0], 0)
                                self.call('off')
                                self.assert_clean()

    def refused_and_put_right(self, core):
        """ON, the table deleted, an on() refused with the rules that only block loaded, and the reason then taken away."""
        self.healthy_on()
        self.kernel.table = None
        if core == 'stopped':
            self.kernel.take_down()
        _, undo = self.refuse('a hosts line with resolve')
        self.assertIsInstance(self.attempt('on'), RuntimeError)
        self.assertEqual(self.kernel.table, self.g['firewall'](False))
        undo()

    def test_failure_at_every_step_of_an_off_after_a_refused_on(self):
        for core in ('running', 'stopped'):
            with self.subTest(core=core):
                self.survive(lambda: self.refused_and_put_right(core), 'off')

    def test_an_on_broken_at_any_step_of_completing_a_refused_one_is_completed_by_the_next_on(self):
        for core in ('running', 'stopped'):
            with self.subTest(core=core):
                self.completed_by_the_next_on(lambda: self.refused_and_put_right(core))

    def completed_by_the_next_on(self, prepare):
        """Break each step of an on() in turn; the next on() must complete it without an OFF in between."""
        self.build()
        prepare()
        start = self.injector.count
        self.assertIsNone(self.attempt('on'), 'the undisturbed operation must succeed')
        steps = self.injector.count - start
        self.assertGreater(steps, 10)
        stuck, either = [], (self.g['firewall'](False), self.g['firewall']())
        for offset in range(steps):
            for mode in ('fail', 'crash'):
                self.build()
                prepare()
                seen, lost = [], self.kernel.table not in either
                self.kernel.before = lambda argv: seen.append(self.kernel.table is None) if changes_host(argv) else None
                self.injector.at(offset, mode)
                self.attempt('on')
                label = self.injector.fired
                self.assertIsNotNone(label, f'step {offset} was never reached')
                # Whatever broke: once a change to the host was made (the first is a load of the rules), one
                # of the two sets of rules is what the break leaves loaded.
                broken = None if self.kernel.table in either or (lost and not seen) else \
                    'the break left neither set of rules loaded'
                error = broken or self.attempt('on') or self.attempt('check')
                self.kernel.before = None
                if error is None and self.status()[0]:
                    error = 'status is not zero'
                if error is None and self.kernel.table != self.g['firewall']():
                    error = 'the full rules are not the ones loaded'
                # The first change to the host loads the rules; no later one finds the table gone.
                if error is None and any(seen[1:]):
                    error = 'the table was absent again after rules had been loaded'
                if error is not None:
                    stuck.append(f'{mode} at step {offset} ({" ".join(label)}): {error}')
        if stuck:
            self.fail(f'{len(stuck)} of {2 * steps} injected failures leave a state that the next on() does not '
                      'complete:\n' + '\n'.join(stuck[:12]))

    def test_an_on_broken_at_any_step_of_putting_back_a_lost_guard_is_completed_by_the_next_on(self):
        def flushed():
            self.healthy_on()
            self.kernel.table = None
            self.kernel.rules['-4'] = []

        def flushed_and_stopped():
            flushed()
            self.kernel.take_down()

        def flushed_and_not_recorded():
            flushed()
            pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()
        for prepare in (flushed, flushed_and_stopped, flushed_and_not_recorded):
            with self.subTest(prepare.__name__):
                self.completed_by_the_next_on(prepare)

    def test_failure_at_every_step_of_an_on_that_reloads_an_edited_configuration(self):
        def edited():
            self.healthy_on()
            self.config['outbounds'][0]['server_port'] = UPSTREAM[1] + 1
            self.write('/etc/xq-user-proxy/sing-box.json', json.dumps(self.config, indent=2) + '\n', 0o600)
            self.write('/etc/xq-user-proxy/settings.json', json.dumps(dict(
                schema=1, user=OWNER.name, uid=OWNER.uid, gid=OWNER.gid,
                proxy_ip=UPSTREAM[0], proxy_port=UPSTREAM[1] + 1)) + '\n', 0o600)
            self.g['load_settings']()
        self.survive(edited, 'on')

    def test_failure_at_every_step_of_an_on_that_replaces_a_core_without_a_start_record(self):
        def unrecorded():
            self.healthy_on()
            pathlib.Path(self.box.inside('/run/xq-user-proxy/core.json')).unlink()
        self.survive(unrecorded, 'on')

    def test_failure_at_every_step_of_off(self):
        self.survive(self.healthy_on, 'off')

    def test_failure_at_every_step_of_an_off_that_resumes_an_interrupted_off(self):
        def interrupted():
            self.healthy_on()
            self.injector.when(lambda step: step == ('systemctl', 'stop', SERVICE), 'crash')
            self.assertIsInstance(self.attempt('off'), Crash)
        self.survive(interrupted, 'off')


class UnitTextTests(unittest.TestCase):
    def test_the_core_is_restarted_whenever_it_exits_but_not_after_off_and_not_without_end(self):
        lines = (BASE / 'xq-user-proxy.service').read_text().splitlines()
        for setting in ('Restart=always', 'RestartSec=2', 'StartLimitIntervalSec=60', 'StartLimitBurst=5',
                        'ConditionPathExists=/run/xq-user-proxy/enabled',
                        'ExecStartPre=/usr/local/sbin/xq-user-proxyctl prepare',
                        'ExecStartPost=/usr/local/sbin/xq-user-proxyctl attach'):
            self.assertIn(setting, lines)
        self.assertEqual([line for line in lines if line.startswith('Restart=')], ['Restart=always'])
        self.assertNotIn('[Install]', lines, 'a boot never starts the core')


class CommandTimeoutTests(unittest.TestCase):
    def test_a_command_that_does_not_finish_is_an_ordinary_failure(self):
        """A timeout is an ordinary failure: status reports one during its checks as the anomaly, never a traceback."""
        import subprocess
        g = {'__name__': 'offline_controller', '__file__': str(BASE / 'xq-user-proxyctl')}
        exec(CODE, g)

        def hang(args, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs['timeout'])
        g['subprocess'] = SimpleNamespace(run=hang, TimeoutExpired=subprocess.TimeoutExpired)
        with self.assertRaises(RuntimeError) as caught:
            g['run'](['/usr/sbin/nft', 'list', 'tables'], timeout=3)
        self.assertEqual(str(caught.exception), '/usr/sbin/nft list tables: 超过 3 秒没有结束')
        # 2026-12-09 (VPS #9): of its own kind, which the checks for leftovers do not take for a missing tool.
        self.assertIsInstance(caught.exception, g['CommandTimeout'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
