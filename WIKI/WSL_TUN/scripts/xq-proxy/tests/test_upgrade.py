#!/usr/bin/python3 -I
"""Rehearsal of upgrade.py without root, network or the host's files.

    python3 -B tests/test_upgrade.py                                            # offline
    unshare --user --map-root-user --net python3 -I -B tests/test_upgrade.py --netns
    sudo unshare --net python3 -I -B tests/test_upgrade.py --netns

The offline part gives upgrade.py a temporary root (--root) and a simulated
host: kernel objects, systemd's units and the controller's status are answered
from memory, any other command fails the test, and owners are tracked by path
because an ordinary account cannot chown. Each test builds an installation as
install.py left it (the 2026-11-14 or 2026-11-15 layout, with stand-in contents
registered as the released revisions), runs upgrade.py's main() as the command
line would, and compares the whole tree before and after. The stand-in
controllers carry what upgrade.py reads of a new revision for install.py's checks
(its DNS entry port, tool paths, guard and routing), and this directory's
install.py is written into every source directory and its SHA256SUMS, so those
checks run as they would on the host; HostTests give host_issues() a /proc of
their own.

--netns runs only in a fresh network namespace (anything but lo is refused): the
residue probe against the real ip, nft and conntrack, and an --install and a
--rollback whose kernel commands reach those real tools. Whether this namespace
is taken for the host's is checked only in the root form (sudo unshare --net):
an unprivileged user namespace cannot read /proc/1/ns/net, and that test is then
skipped, saying so.
"""
import sys
sys.dont_write_bytecode = True

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import socket
import stat
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
UPGRADE = HERE.parent / 'upgrade.py'
INSTALLER = (HERE.parent / 'install.py').read_bytes()


def load_upgrade():
    spec = importlib.util.spec_from_file_location('xq_upgrade_under_test', UPGRADE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


U = load_upgrade()
PUBLISHED = copy.deepcopy(U.RELEASES)
SERVICE, BOOT = U.SERVICE, U.BOOT
USER_FILE = '/home/chris/.config/xq/proxy.bash'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def done(code=0, stdout='', stderr=''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class Died(BaseException):
    """The upgrade process ended outright (SIGKILL, the machine stopped): nothing of it runs on."""


class Unshown(io.StringIO):
    """A terminal that went away, or a pipe whose reader has gone (| head): from the first line
    containing `after` on, every write fails."""

    def __init__(self, after):
        super().__init__()
        self.after, self.broken = after, False

    def write(self, text):
        if self.broken or self.after in text:
            self.broken = True
            raise BrokenPipeError(32, 'Broken pipe')
        return super().write(text)


# upgrade.py --check --root ROOT --user USER in a process of its own, with a runner injected as the
# offline tests inject theirs: every command is answered, none is executed, and --check writes nothing.
PIPE_CHILD = r'''
import importlib.util, subprocess, sys
upgrade, root, user = sys.argv[1:]
spec = importlib.util.spec_from_file_location('xq_upgrade_in_a_pipe', upgrade)
U = importlib.util.module_from_spec(spec)
spec.loader.exec_module(U)


def runner(args, data=None, timeout=60):
    return subprocess.CompletedProcess(args, 1, '', 'not executed by this test')


sys.exit(U.main(['--check', '--root', root, '--user', user], system=U.System(root, runner=runner)))
'''


# What upgrade.py reads of a revision, through install.py's checks of a fresh installation:
# its DNS entry port, the tools it runs by absolute path, its guard (both forms), its routing
# (some of the 2026-11-28 rules, in their shapes) and the routing priorities it reserves.
INTERFACE = rb"""
DNS_PORT = 40
IP, NFT, SS, SYSTEMCTL = '/usr/sbin/ip', '/usr/sbin/nft', '/usr/bin/ss', '/usr/bin/systemctl'
RUNUSER, PYTHON, CONNTRACK = '/usr/sbin/runuser', '/usr/bin/python3', '/usr/sbin/conntrack'
TABLE = '20260'
BLACKHOLE = ('blackhole', 'default', 'metric', '32760')
UNREACHABLE = ('unreachable', 'default', 'metric', '1024')
RESERVED = {'-4': frozenset({*range(18388, 18396), 18400, 18401, 18402}), '-6': frozenset({*range(18388, 18393), 18402})}


def wanted_rules(s):
    return (('-4', 18388, ('iif', 'lo', 'ipproto', 'udp', 'dport', '53', 'lookup', TABLE)),
            ('-4', 18395, ('iif', 'lo', 'to', '255.255.255.255/32', 'lookup', 'main')),
            ('-4', 18401, ('uidrange', f"{s['uid']}-{s['uid']}", 'lookup', 'main')),
            ('-4', 18402, ('iif', 'lo', 'lookup', TABLE)),
            ('-6', 18389, ('iif', 'lo', 'ipproto', 'tcp', 'dport', '53', 'unreachable')),
            ('-6', 18402, ('iif', 'lo', 'lookup', TABLE)))


def guard_text(s, dns_active=True):
    return ('table inet xq_proxy {\n\tchain output {\n\t\ttype filter hook output priority 0; policy accept;\n'
            '\t\tip daddr %s oifname "%s" meta skuid %d %s\n\t}\n}\n'
            % (s['host'], s['interface'], s['uid'], 'accept' if dns_active else 'reject'))
"""
# Stand-ins for the released files; their hashes replace RELEASES during a test.
CTL_1114 = b'#!/usr/bin/python3\n"""Stand-in for the 2026-11-14 controller."""\nREVISION = "2026-11-14"\n' + INTERFACE
CTL_1115 = b'#!/usr/bin/python3\n"""Stand-in for the 2026-11-15 controller."""\nREVISION = "2026-11-15"\n' + INTERFACE
CTL_NEW = b'#!/usr/bin/python3 -I\n"""Stand-in for the revision being installed."""\nREVISION = "new"\n' + INTERFACE
TOOLS = ('/usr/sbin/ip', '/usr/sbin/nft', '/usr/bin/ss', '/usr/bin/systemctl', '/usr/sbin/runuser', '/usr/bin/python3',
         '/usr/sbin/conntrack')
# What a core unit that is to be installed must have, and the stand-ins as sources have: the
# core's capabilities, and the controller's prepare before the core and attach once it runs, as root.
CAPABILITIES = b'CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE'
PREPARE = b'ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare\n'
ATTACH = b'ExecStartPost=+/usr/local/sbin/xq-proxyctl attach\n'
SERVICE_OLD = (b'[Unit]\nDescription=stand-in core\nConditionPathExists=/var/lib/xq-proxy/enabled\n\n'
               b'[Service]\nAmbientCapabilities=' + CAPABILITIES + b'\nCapabilityBoundingSet=' + CAPABILITIES + b'\n'
               + PREPARE + b'ExecStart=/usr/bin/sing-box run -c /etc/xq-proxy/sing-box.json\n'
               + ATTACH + b'\n[Install]\nWantedBy=multi-user.target\n')
SERVICE_NEW = SERVICE_OLD.replace(b'\n\n[Install]\nWantedBy=multi-user.target\n', b'\n')
# A core unit as the releases before 2026-11-28 had it: no prepare, and (before 2026-11-27) no
# capability for the DNS entry.
SERVICE_UNPREPARED = SERVICE_OLD.replace(PREPARE, b'').replace(b' CAP_NET_BIND_SERVICE', b'')
BOOT_OLD = (b'[Unit]\nDescription=stand-in boot reset\n\n[Service]\nType=oneshot\n'
            b'ExecStart=/usr/local/sbin/xq-proxyctl boot-off\nRemainAfterExit=yes\n\n'
            b'[Install]\nWantedBy=multi-user.target\n')
BOOT_NEW = BOOT_OLD.replace(b'Description=stand-in boot reset', b'Description=stand-in boot reset, revised')
BASH_OLD = b'# stand-in proxy.bash\nxq_proxystatus() { sudo /usr/local/sbin/xq-proxyctl status; }\n'
BASH_NEW = BASH_OLD + b'xq_proxyon() { sudo /usr/local/sbin/xq-proxyctl on; }\n'
LAYOUTS = {
    '2026-11-14': {'xq-proxyctl': CTL_1114, SERVICE: SERVICE_OLD, BOOT: BOOT_OLD, 'proxy.bash': BASH_OLD},
    '2026-11-15': {'xq-proxyctl': CTL_1115, SERVICE: SERVICE_OLD, BOOT: BOOT_OLD, 'proxy.bash': BASH_OLD},
}
STAND_IN_RELEASES = {
    'xq-proxyctl': {sha(CTL_1114): '2026-11-14', sha(CTL_1115): '2026-11-15'},
    SERVICE: {sha(SERVICE_OLD): '2026-11-14、2026-11-15'},
    BOOT: {sha(BOOT_OLD): '2026-11-14、2026-11-15'},
    'proxy.bash': {sha(BASH_OLD): '2026-11-14、2026-11-15'},
}
NEW = {'xq-proxyctl': CTL_NEW, SERVICE: SERVICE_OLD, BOOT: BOOT_OLD, 'proxy.bash': BASH_OLD}
NEW_UNITS = {**NEW, SERVICE: SERVICE_NEW, BOOT: BOOT_NEW}
NEW_ALL = {**NEW_UNITS, 'proxy.bash': BASH_NEW}
USER = SimpleNamespace(pw_name='chris', pw_uid=1000, pw_gid=1000, pw_dir='/home/chris')
CORE_ACCOUNT = SimpleNamespace(pw_name='xq-proxy', pw_uid=999, pw_gid=988, pw_dir='/nonexistent')
OFF_STATUS = '代理状态：已关闭（恢复原网络）\n原代理 IP：172.21.32.1\n代理端口：4066\n'
VERSION = ('sing-box version 1.14.4\n\nEnvironment: go1.26.10 linux/amd64\n'
           'Tags: with_gvisor,with_quic,with_dhcp\nRevision: c005f35300ce76427dc285481ec5695f5b179cd2\n')
RULES = {'-4': [{'priority': 0, 'src': 'all', 'table': 'local'},
                {'priority': 32766, 'src': 'all', 'table': 'main'},
                {'priority': 32767, 'src': 'all', 'table': 'default'}],
         '-6': [{'priority': 0, 'src': 'all', 'table': 'local'},
                {'priority': 32766, 'src': 'all', 'table': 'main'}]}
ON_RULES = {'-4': [{'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'table': 'main'},
                   {'priority': 18401, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': 'main'},
                   {'priority': 18402, 'src': 'all', 'table': '20260'}],
            '-6': [{'priority': 18402, 'src': 'all', 'table': '20260'}]}
# The rules the 2026-11-28 revision adds ahead of 18400, as `ip -j rule show` lists them (iproute2 6.1,
# observed in a user and network namespace of its own): main and the transport by name, the IPv6 DNS
# rules with the action unreachable and no table, and no dstlen for the host-length 255.255.255.255.
ADDED_RULES = {
    '-4': [{'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'udp', 'dport': 53, 'table': '20260'},
           {'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'tcp', 'dport': 53, 'table': '20260'},
           *({'priority': priority, 'src': 'all', 'dst': dst, 'dstlen': length, 'iif': 'lo', 'table': 'main'}
             for priority, dst, length in ((18390, '10.0.0.0', 8), (18391, '172.16.0.0', 12), (18392, '192.168.0.0', 16),
                                           (18393, '169.254.0.0', 16), (18394, '224.0.0.0', 4))),
           {'priority': 18395, 'src': 'all', 'dst': '255.255.255.255', 'iif': 'lo', 'table': 'main'}],
    '-6': [{'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'udp', 'dport': 53, 'action': 'unreachable'},
           {'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'tcp', 'dport': 53, 'action': 'unreachable'},
           *({'priority': priority, 'src': 'all', 'dst': dst, 'dstlen': length, 'iif': 'lo', 'table': 'main'}
             for priority, dst, length in ((18390, 'fc00::', 7), (18391, 'fe80::', 10), (18392, 'ff00::', 8)))],
}
# As `ip -N -j route show table all` prints them on this host: main has no table key, local is 255.
FOREIGN_ROUTES = {
    '-4': [{'dst': 'default', 'gateway': '172.21.32.1', 'dev': 'eth0', 'flags': []},
           {'type': '2', 'dst': '127.0.0.1', 'dev': 'lo', 'table': '255', 'protocol': '2', 'scope': '254',
            'prefsrc': '127.0.0.1', 'flags': []},
           {'dst': 'default', 'dev': 'wg0', 'table': '30000', 'flags': []}],
    '-6': [{'dst': 'fe80::/64', 'dev': 'eth0', 'protocol': '2', 'metric': 256, 'flags': [], 'pref': 'medium'},
           {'type': '2', 'dst': '::1', 'dev': 'lo', 'table': '255', 'protocol': '2', 'metric': 0, 'flags': []}],
}
ON_ROUTES = {'-4': [{'dst': 'default', 'dev': 'xq-tun', 'table': '20260', 'scope': '253', 'flags': []}],
             '-6': [{'type': '7', 'dst': 'default', 'dev': 'lo', 'table': '20260', 'metric': 1024, 'flags': [],
                     'pref': 'medium'}]}
ZONE_ENTRY = ('udp      17 25 src=127.0.0.1 dst=10.255.255.254 sport=40000 dport=53 src=127.0.0.1 '
              'dst=127.0.0.1 sport=1053 dport=40000 mark=33554432 zone=20262 use=1')
# An answer of the old core after its mapping expired: the 2026-11-14 guard put it in the zone, unmarked.
LATE_ANSWER = ('udp      17 29 src=127.0.0.1 dst=127.0.0.1 sport=1053 dport=40000 [UNREPLIED] src=127.0.0.1 '
               'dst=127.0.0.1 sport=40000 dport=1053 mark=0 zone=20262 use=1')
# The last packets of a translated TCP query whose mapping OFF has deleted, which conntrack picks up
# again: the guard's block-only form puts what goes to port 53 in the zone without the DNS mark.
BLOCK_ONLY = ('tcp      6 299 ESTABLISHED src=172.21.38.15 dst=10.255.255.254 sport=45012 dport=53 [UNREPLIED] '
              'src=10.255.255.254 dst=172.21.38.15 sport=53 dport=45012 mark=0 zone=20262 use=1')
# Another program's use of the zone: no mark of this feature, no DNS entry, not TCP or UDP to port 53.
FOREIGN = ('udp      17 29 src=192.168.7.5 dst=162.159.200.1 sport=40123 dport=123 [UNREPLIED] src=162.159.200.1 '
           'dst=192.168.7.5 sport=123 dport=40123 mark=0 zone=20262 use=1')
# One table for both judges of zone 20262, upgrade.py's zone_kind() and the controller's own_flow().
# A connection there is this feature's when it carries the DNS mark or the core mark, when either of
# its tuples has a DNS entry (127.0.0.1:40, or 127.0.0.1:1053 before the entry moved) as its source
# or destination, or when its original tuple is TCP or UDP to port 53. Anything else is foreign.
ZONE_SAMPLES = (
    # The DNS mark: a mapping, whatever else the connection is.
    (ZONE_ENTRY, 'mapping'),
    ('tcp      6 431999 ESTABLISHED src=127.0.0.1 dst=10.255.255.254 sport=41000 dport=53 src=127.0.0.1 '
     'dst=127.0.0.1 sport=40 dport=41000 [ASSURED] mark=33554432 zone=20262 use=1', 'mapping'),
    (ZONE_ENTRY.replace('mark=33554432', 'mark=0x6000000'), 'mapping'),
    (FOREIGN.replace('mark=0', 'mark=33554432'), 'mapping'),
    # The core mark alone.
    ('udp      17 29 src=172.21.38.15 dst=172.21.32.1 sport=5000 dport=6000 [UNREPLIED] src=172.21.32.1 '
     'dst=172.21.38.15 sport=6000 dport=5000 mark=67108864 zone=20262 use=1', 'leftover'),
    # A DNS entry without a mark: in either tuple, as the source or as the destination.
    (LATE_ANSWER, 'leftover'),
    (LATE_ANSWER.replace('1053', '40'), 'leftover'),
    ('udp      17 29 src=127.0.0.1 dst=127.0.0.1 sport=40001 dport=40 [UNREPLIED] src=127.0.0.1 dst=127.0.0.1 '
     'sport=40 dport=40001 mark=0 zone=20262 use=1', 'leftover'),
    ('udp      17 29 src=172.21.38.15 dst=10.0.0.9 sport=41234 dport=5300 [UNREPLIED] src=127.0.0.1 '
     'dst=172.21.38.15 sport=40 dport=41234 mark=0 zone=20262 use=1', 'leftover'),
    ('udp      17 29 src=10.0.0.9 dst=172.21.38.15 sport=5300 dport=41234 [UNREPLIED] src=172.21.38.15 '
     'dst=127.0.0.1 sport=41234 dport=1053 mark=0 zone=20262 use=1', 'leftover'),
    # TCP or UDP to port 53 without a mark: what the block-only form leaves.
    (BLOCK_ONLY, 'leftover'),
    ('udp      17 29 src=172.21.38.15 dst=10.255.255.254 sport=41234 dport=53 [UNREPLIED] src=10.255.255.254 '
     'dst=172.21.38.15 sport=53 dport=41234 mark=0 zone=20262 use=1', 'leftover'),
    # Someone else's.
    (FOREIGN, 'foreign'),
    (FOREIGN.replace('mark=0', 'mark=1'), 'foreign'),
    # the port of an entry at another address; the address of the entry at another port
    ('udp      17 29 src=192.168.7.5 dst=9.9.9.9 sport=1053 dport=123 [UNREPLIED] src=9.9.9.9 dst=192.168.7.5 '
     'sport=123 dport=1053 mark=0 zone=20262 use=1', 'foreign'),
    ('udp      17 29 src=127.0.0.1 dst=127.0.0.1 sport=40000 dport=4000 [UNREPLIED] src=127.0.0.1 dst=127.0.0.1 '
     'sport=4000 dport=40000 mark=0 zone=20262 use=1', 'foreign'),
    # port 53 in the reply tuple only; to port 53, but neither TCP nor UDP
    ('udp      17 29 src=10.0.0.9 dst=172.21.38.15 sport=53 dport=41234 [UNREPLIED] src=172.21.38.15 dst=10.0.0.9 '
     'sport=41234 dport=53 mark=0 zone=20262 use=1', 'foreign'),
    ('sctp     132 9 CLOSED src=172.21.38.15 dst=10.0.0.9 sport=41234 dport=53 src=10.0.0.9 dst=172.21.38.15 '
     'sport=53 dport=41234 mark=0 zone=20262 use=1', 'foreign'),
    ('icmp     1 29 src=10.0.0.1 dst=10.0.0.2 type=8 code=0 id=7 src=10.0.0.2 dst=10.0.0.1 type=0 code=0 id=7 '
     'mark=0 zone=20262 use=1', 'foreign'),
    ('udp 17 29 src=127.0.0.1 dst=127.0.0.1 sport=5 dport=6 src=127.0.0.1 dst=127.0.0.1 sport=6 dport=5 '
     'mark=oops zone=20262', 'foreign'),
)
# The main process of the core's unit while it runs (systemctl show -p MainPID).
CORE_PID = 4242
STATE = {'phase': 'off', 'uid': 999, 'host': '172.21.32.1', 'interface': 'eth0', 'port': 4066,
         'dns_zone': 20262, 'dns_mark': 0x02000000, 'dns_active': False}
UNIT_SHOW = '--property=' + ','.join(U.UNIT_PROPERTIES)
MAIN_ROUTES = [{'dst': 'default', 'gateway': '172.21.32.1', 'dev': 'eth0', 'flags': []},
               {'dst': '172.21.32.0/20', 'dev': 'eth0', 'protocol': 'kernel', 'scope': 'link',
                'prefsrc': '172.21.38.15', 'flags': []}]
LISTENERS = ['ss', '-H', '-l', '-n', '-t', '-u', '-p', 'sport', '=', ':40']
PROBE = ['unshare', '--net', '--', '/bin/sh', '-c']
# The core unit as systemd has it loaded, as --install reads it once the files are in place: what the
# new controller's ON reads of it before its first change.
LOADED_SHOW = ['systemctl', 'show', SERVICE,
               '--property=AmbientCapabilities,CapabilityBoundingSet,NeedDaemonReload,ExecStartPreEx,ExecStartPostEx']
# The bounding set of a unit that does not narrow it, as systemctl show prints it (systemd 255).
EVERY_CAPABILITY = ('cap_chown cap_dac_override cap_dac_read_search cap_fowner cap_fsetid cap_kill cap_setgid '
                    'cap_setuid cap_setpcap cap_linux_immutable cap_net_bind_service cap_net_broadcast cap_net_admin '
                    'cap_net_raw cap_ipc_lock cap_ipc_owner cap_sys_module cap_sys_rawio cap_sys_chroot cap_sys_ptrace '
                    'cap_sys_pacct cap_sys_admin cap_sys_boot cap_sys_nice cap_sys_resource cap_sys_time '
                    'cap_sys_tty_config cap_mknod cap_lease cap_audit_write cap_audit_control cap_setfcap '
                    'cap_mac_override cap_mac_admin cap_syslog cap_wake_alarm cap_block_suspend cap_audit_read '
                    'cap_perfmon cap_bpf cap_checkpoint_restore')
# The prefixes of a command, and the flags systemctl show names them by, in its order.
EXEC_FLAGS = (('-', 'ignore-failure'), ('+', 'privileged'), ('!', 'no-setuid'), (':', 'no-env-expand'))


def loaded_show(text):
    """The lines systemctl show prints of LOADED_SHOW, NeedDaemonReload aside, for a core unit with this
    text, as systemd 255 does: one per command of each Exec*Ex property (none without a command; an
    empty assignment empties the list), the capability names in lower case, and every capability in
    the bounding set of a unit that does not narrow it."""
    lines = []
    for key in ('ExecStartPre', 'ExecStartPost'):
        for command in re.findall(rf'^{key}=(.*)$', text, re.M):
            if not command.strip():
                lines = [line for line in lines if not line.startswith(f'{key}Ex=')]
                continue
            prefix = re.match(r'[-+!:@]*', command).group()
            argv = command[len(prefix):].strip()
            flags = ' '.join(name for mark, name in EXEC_FLAGS if mark in prefix)
            lines.append(f'{key}Ex={{ path={argv.split()[0]} ; argv[]={argv} ; flags={flags} ; start_time=[n/a] ; '
                         'stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }')
    for key, unset in (('CapabilityBoundingSet', EVERY_CAPABILITY), ('AmbientCapabilities', '')):
        values = re.findall(rf'^{key}=(.*)$', text, re.M)
        lines.append(f'{key}=' + (values[-1].strip().lower() if values else unset))
    return lines


def read_only(args):
    """The commands --check may issue: listings, versions, a syntax check, and the kernel probes of
    the new revision (nft --check, and its routing in a throwaway network namespace)."""
    return (args in (['bash', '-n'], [str(U.CORE), 'version'], ['nft', '-j', 'list', 'tables'],
                     ['ip', '-j', 'link', 'show'], [U.CONNTRACK, '-L', '-f', 'ipv4', '--zone', str(U.DNS_ZONE)],
                     ['ip', '-j', '-4', 'route', 'show', 'table', 'main'], ['nft', '--check', '-f', '-'], LISTENERS)
            or (len(args) == 6 and args[:5] == PROBE)
            or (len(args) == 5 and args[:2] == ['ip', '-j'] and args[3:] == ['rule', 'show'])
            or (len(args) == 8 and args[:3] == ['ip', '-N', '-j'] and args[4:] == ['route', 'show', 'table', 'all'])
            or (len(args) == 4 and args[:2] == ['systemctl', 'show'] and args[3] == UNIT_SHOW))


class Host:
    """The kernel, systemd and the controller as upgrade.py finds them, kept in memory."""

    def __init__(self, box, layout):
        self.box = box
        self.guard = False
        self.rules = copy.deepcopy(RULES)
        self.routes = {'-4': [], '-6': []}          # routes of table 20260, as ip -N -j lists them
        self.families = ('-4', '-6')
        self.links = ['lo', 'eth0']
        self.zone = []
        self.active = {SERVICE: ('inactive', 'dead'), BOOT: ('active', 'exited')}
        self.main_pid = {SERVICE: 0, BOOT: 0}
        self.enabled = {SERVICE: 'disabled', BOOT: 'enabled'}
        self.load = {SERVICE: 'loaded', BOOT: 'loaded'}
        self.fragment = {unit: str(U.UNIT_DIR / unit) for unit in U.UNITS}
        self.dropins = {SERVICE: '', BOOT: ''}
        self.loaded = {unit: LAYOUTS[layout][unit] for unit in U.UNITS}   # what systemd read last
        self.stamps = {unit: self.stamp(unit) for unit in U.UNITS}        # and each file's inode and mtime then
        self.version = VERSION
        self.identity = []
        self.calls = []
        self.fail = {}
        self.hooks = {}
        self.status = lambda: (0, OFF_STATUS)
        self.reloads = 0
        self.verified = []
        self.main_routes = copy.deepcopy(MAIN_ROUTES)
        self.listeners = ''
        self.guards = []                # what nft --check was given
        self.probes = []                # the routing probes, each in a throwaway namespace

    def switch_on(self):
        """The state the controller leaves while ON."""
        for path in (U.ENABLED, U.RUN_MARKER):
            self.box.put(path, b'on\n', 0o644)
        self.guard = True
        for family, rules in ON_RULES.items():
            self.rules[family][1:1] = copy.deepcopy(rules)
        self.routes = copy.deepcopy(ON_ROUTES)
        self.links.append('xq-tun')
        self.zone = [ZONE_ENTRY]
        self.active[SERVICE] = ('active', 'running')
        self.main_pid[SERVICE] = CORE_PID

    def switch_off(self):
        """The state a complete OFF leaves: the core stopped, nothing of ON left, the entry free."""
        for path in (U.ENABLED, U.RUN_MARKER):
            self.box.path(path).unlink(missing_ok=True)
        self.guard = False
        self.rules = copy.deepcopy(RULES)
        self.routes = {'-4': [], '-6': []}
        self.links = ['lo', 'eth0']
        self.zone = []
        self.active[SERVICE] = ('inactive', 'dead')
        self.main_pid[SERVICE] = 0
        self.listeners = ''

    def stamp(self, unit):
        """A unit file's inode and mtime, or None without the file. systemd 255 sets NeedDaemonReload once
        the file's mtime is newer than when it read it, or the file is gone, never by its bytes
        (unit_need_daemon_reload()): a file written again with the same content counts. The first file
        renamed over the one read has another inode, whatever the clock's resolution."""
        try:
            info = self.box.path(U.UNIT_DIR / unit).stat()
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_mtime_ns

    def stale(self, unit):
        return self.stamp(unit) != self.stamps.get(unit)

    def read_units(self):
        """What a daemon-reload does: each unit file read again, and its inode and mtime noted."""
        self.loaded = {unit: self.box.path(U.UNIT_DIR / unit).read_bytes() for unit in U.UNITS}
        self.stamps = {unit: self.stamp(unit) for unit in U.UNITS}

    def answer(self, args, data):
        self.calls.append(args)
        key = tuple(args)
        if key in self.hooks:
            self.hooks[key]()
        failure = self.fail.get(key, self.fail.get(key[:1]))
        if isinstance(failure, list) and failure:     # a list fails once per item, then works again
            return failure.pop(0)
        if isinstance(failure, subprocess.CompletedProcess):
            return failure
        if args == ['bash', '-n']:
            return done()
        if args == [str(U.CORE), 'version']:
            return done(0, self.version)
        if args == ['nft', '-j', 'list', 'tables']:
            tables = [{'metainfo': {'version': '1.0.9', 'release_name': 'Old Doc Yak #3', 'json_schema_version': 1}},
                      {'table': {'family': 'inet', 'name': 'someone_else', 'handle': 1}}]
            if self.guard:
                tables.append({'table': {'family': 'inet', 'name': 'xq_proxy', 'handle': 5}})
            return done(0, json.dumps({'nftables': tables}))
        if len(args) == 5 and args[:2] == ['ip', '-j'] and args[3:] == ['rule', 'show']:
            return done(0, json.dumps(self.rules[args[2]]))
        if len(args) == 8 and args[:3] == ['ip', '-N', '-j'] and args[4:] == ['route', 'show', 'table', 'all']:
            assert args[3] in self.families, f'{args[3]} is not a family of this kernel'
            return done(0, json.dumps(FOREIGN_ROUTES[args[3]] + self.routes[args[3]]))
        if args == ['ip', '-j', 'link', 'show']:
            return done(0, json.dumps([{'ifindex': index, 'ifname': name}
                                       for index, name in enumerate(self.links, 1)]))
        if args == [U.CONNTRACK, '-L', '-f', 'ipv4', '--zone', str(U.DNS_ZONE)]:
            return done(0, ''.join(line + '\n' for line in self.zone),
                        f'conntrack v1.4.8 (conntrack-tools): {len(self.zone)} flow entries have been shown.\n')
        if len(args) == 4 and args[:2] == ['systemctl', 'show'] and args[3] == UNIT_SHOW:
            unit = args[2]
            values = {'LoadState': self.load[unit], 'ActiveState': self.active[unit][0],
                      'SubState': self.active[unit][1], 'UnitFileState': self.enabled[unit],
                      'FragmentPath': self.fragment[unit], 'DropInPaths': self.dropins[unit],
                      'NeedDaemonReload': 'yes' if self.stale(unit) else 'no', 'MainPID': str(self.main_pid[unit])}
            return done(0, ''.join(f'{name}={value}\n' for name, value in values.items()))
        if args == LOADED_SHOW:
            lines = (loaded_show(self.loaded[SERVICE].decode())
                     + [f'NeedDaemonReload={"yes" if self.stale(SERVICE) else "no"}'])
            return done(0, ''.join(line + '\n' for line in lines))
        if args == ['systemctl', 'daemon-reload']:
            self.reloads += 1
            self.read_units()
            return done()
        if args[:2] == ['systemd-analyze', 'verify']:
            self.verified.append(args[2:])
            return done()
        if args == [str(U.CONTROLLER), 'status']:
            code, text = self.status()
            return done(code, text)
        if args == ['ip', '-j', '-4', 'route', 'show', 'table', 'main']:
            return done(0, json.dumps(self.main_routes))
        if args == ['nft', '--check', '-f', '-']:
            self.guards.append(data)
            return done()
        if args == LISTENERS:
            return done(0, self.listeners)
        if len(args) == 6 and args[:5] == PROBE:
            self.probes.append(args[5])
            return done()
        raise AssertionError(f'upgrade.py issued an unexpected command: {args}')


class FakeSystem(U.System):
    """upgrade.System with the simulated host behind it; owners are kept by logical path."""

    def __init__(self, box):
        super().__init__(box.root, source=box.source)
        self.box, self.host = box, box.host
        self.accounts = {'chris': USER, 'xq-proxy': CORE_ACCOUNT}
        self.owners = {}
        self.chowns = []
        self.events = []

    def run(self, args, *, data=None, timeout=60):
        return self.host.answer([str(item) for item in args], data)

    def account(self, name):
        return self.accounts[name]

    def root_ids(self):
        return 0, 0

    def owner(self, info, where):
        where = str(where)
        if where in self.owners:
            return self.owners[where]
        if where == USER.pw_dir or where.startswith(USER.pw_dir + '/'):
            return USER.pw_uid, USER.pw_gid
        return 0, 0

    def chown(self, fd, uid, gid, where):
        self.owners[str(where)] = (uid, gid)
        self.chowns.append((str(where), uid, gid))

    def host_issues(self):
        return list(self.host.identity)

    def families(self):
        return self.host.families

    def event(self, message, priority=None):
        self.events.append(message)


class Box:
    """One installation below a temporary root, the directory it is upgraded from, and the host."""

    DIRECTORIES = {'/': 0o755, '/usr': 0o755, '/usr/local': 0o755, '/usr/local/sbin': 0o755, '/usr/bin': 0o755,
                   '/usr/sbin': 0o755, '/etc': 0o755, '/etc/systemd': 0o755, '/etc/systemd/system': 0o755,
                   '/var': 0o755, '/var/lib': 0o755, '/var/lib/xq-proxy': 0o700, '/var/backups': 0o755,
                   '/run': 0o755, '/proc': 0o755, '/proc/sys': 0o755, '/proc/sys/net': 0o755,
                   '/proc/sys/net/ipv4': 0o755, '/home': 0o755, '/home/chris': 0o750, '/home/chris/.config': 0o755,
                   '/home/chris/.config/xq': 0o755}

    def __init__(self, test, layout='2026-11-14', sources=NEW, state=STATE):
        self.tmp = Path(tempfile.mkdtemp(prefix='xq-upgrade-test-'))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / 'root'
        for logical, mode in self.DIRECTORIES.items():
            self.path(logical).mkdir(exist_ok=True)
            self.path(logical).chmod(mode)
        files = LAYOUTS[layout]
        self.put(U.CONTROLLER, files['xq-proxyctl'], 0o755)
        self.put(U.UNIT_DIR / SERVICE, files[SERVICE], 0o644)
        self.put(U.UNIT_DIR / BOOT, files[BOOT], 0o644)
        self.put(USER_FILE, files['proxy.bash'], 0o644)
        self.put(U.CORE, b'#!/bin/false\n', 0o755)
        for tool in TOOLS:
            self.put(tool, b'#!/bin/false\n', 0o755)
        self.put('/proc/sys/net/ipv4/ip_unprivileged_port_start', b'1024\n', 0o644)
        self.put(U.RESOLV, b'nameserver 10.255.255.254\n', 0o644)
        if state is not None:
            self.put(U.STATEFILE, (json.dumps(state, indent=2) + '\n').encode(), 0o600)
        self.source = self.tmp / 'repo/WSL_TUN/scripts/xq-proxy'
        self.source.mkdir(parents=True)
        self.write_sources(sources)
        self.host = Host(self, layout)
        self.system = FakeSystem(self)

    def path(self, logical):
        return self.root.joinpath(*Path(logical).parts[1:])

    def put(self, logical, data, mode):
        path = self.path(logical)
        path.write_bytes(data)
        path.chmod(mode)

    def write_sources(self, sources, sums=True):
        sources = {**sources, U.INSTALLER: INSTALLER}       # install.py of this directory: its checks are run
        for name, data in sources.items():
            (self.source / name).write_bytes(data)
        if sums:
            listed = ''.join(f'{sha(data)}  scripts/xq-proxy/{name}\n' for name, data in sources.items())
            (self.source.parent.parent / 'SHA256SUMS').write_text(
                f'{sha(b"guide")}  WSL-从零复现指南.md\n' + listed)

    def main(self, *argv, user='chris'):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = U.main([*argv, '--root', str(self.root), '--user', user], system=self.system)
        return code, out.getvalue()

    def backups(self):
        return sorted(self.path(U.BACKUPS).iterdir())

    def manifest(self, backup):
        return json.loads((backup / U.MANIFEST).read_text())

    def owner(self, logical):
        return self.system.owner(None, logical)

    def installed(self, logical):
        """(bytes, mode, uid, gid) of an installed file."""
        path = self.path(logical)
        return path.read_bytes(), stat.S_IMODE(path.stat().st_mode), *self.owner(logical)

    def snapshot(self):
        """Every path below the root with its type, mode, inode and content, and every logical owner."""
        found = {}
        for directory, names, files in os.walk(self.root):
            for name in names + files:
                path = Path(directory) / name
                info = path.lstat()
                content = (sha(path.read_bytes()) if stat.S_ISREG(info.st_mode) else
                           os.readlink(path) if stat.S_ISLNK(info.st_mode) else None)
                found['/' + str(path.relative_to(self.root))] = (
                    stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_ino, content)
        return found, dict(self.system.owners)


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(U, 'RELEASES', STAND_IN_RELEASES))

    def box(self, **options):
        return Box(self, **options)

    def assert_unchanged(self, box, before, code, out, expected_code=1):
        self.assertEqual(code, expected_code, out)
        self.assertEqual(box.snapshot(), before, out)
        self.assertEqual(box.system.chowns, [])
        self.assertTrue(all(read_only(args) for args in box.host.calls),
                        [args for args in box.host.calls if not read_only(args)])
        self.assertIn('未改动任何东西', out)

    def install(self, box):
        code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        return out


class ReleaseAndSourceTests(Rehearsal):
    def test_release_table_names_every_published_revision(self):
        """Published revisions stay listed: a later release only adds the hashes it introduces and appends
        its date to the label of each file it ships unchanged."""
        known = {
            'xq-proxyctl': {'6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708': '2026-11-14',
                            '73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3': '2026-11-15',
                            '13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e': '2026-11-27',
                            'a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78': '2026-11-28',
                            '6b45c3c2b2e197204f036e877d95eeda73bff03b51b4c0b38b5481a201bbc4be': '2026-12-04',
                            'a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882': '2026-12-05',
                            '072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a': '2026-12-09 修订 C',
                            '51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712': '2026-12-09 修订 D',
                            'b326a0d8d087cba04af7036d57c6803bf348769b5a6889ce0c610928c29d968f': '2026-12-10 修订 E',
                            '2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d': '2026-12-10 修订 F',
                            '704305c42dcc35f472382e48a1581ebf8c4a578fd12e1f1722e30e4d187fd4f7': '2026-12-11 修订 G'},
            SERVICE: {'c1d5352ada541ee0eccfbe8381181e83c451b5f3cf44c3788ceb0573ce412a37': '2026-11-14、2026-11-15',
                      'bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0': '2026-11-27',
                      '0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6': '2026-11-28',
                      'a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb': '2026-12-04、2026-12-05、2026-12-09 修订 C',
                      'db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab':
                      '2026-12-09 修订 D、2026-12-10 修订 E、2026-12-10 修订 F、2026-12-11 修订 G'},
            BOOT: {'5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4':
                   '2026-11-14、2026-11-15、2026-11-27、2026-11-28、2026-12-04、2026-12-05、2026-12-09 修订 C、'
                   '2026-12-09 修订 D、2026-12-10 修订 E、2026-12-10 修订 F、2026-12-11 修订 G'},
            'proxy.bash': {'7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799':
                           '2026-11-14、2026-11-15、2026-11-27',
                           'b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c': '2026-11-28',
                           'd20218c94525aa320e822678f245ca1b3263cbcaff07caff9b8c870e3a191305': '2026-12-04',
                           '1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0':
                           '2026-12-05、2026-12-09 修订 C、2026-12-09 修订 D、2026-12-10 修订 E、2026-12-10 修订 F、2026-12-11 修订 G'},
        }
        self.assertEqual(sorted(PUBLISHED), sorted(U.NAMES))
        for name, revisions in known.items():
            self.assertEqual({key: PUBLISHED[name].get(key) for key in revisions}, revisions, name)
        for name, revisions in PUBLISHED.items():
            for key, label in revisions.items():
                self.assertRegex(key, r'^[0-9a-f]{64}$', name)
                # A date; a second release of the same day names its revision (2026-12-09 修订 C, 修订 D).
                self.assertRegex(label, r'^\d{4}-\d{2}-\d{2}( 修订 [A-Z])?(、\d{4}-\d{2}-\d{2}( 修订 [A-Z])?)*$', name)

    def test_every_published_revision_is_registered(self):
        """A file that WSL_TUN/SHA256SUMS publishes may end up installed: the next upgrade must recognise it.

        When a release updates SHA256SUMS, add the new hashes to RELEASES in upgrade.py with the release date.
        """
        listed = {}
        for line in (U.SOURCE.parent.parent / 'SHA256SUMS').read_text().splitlines():
            match = re.fullmatch(r'([0-9a-f]{64}) [ *](.+)', line.strip())
            if match:
                listed[match.group(2)] = match.group(1)
        published = {name: listed.get(f'scripts/xq-proxy/{name}') for name in U.NAMES}
        self.assertTrue(all(published.values()), published)
        self.assertEqual({name: digest for name, digest in published.items() if digest not in PUBLISHED[name]}, {},
                         'SHA256SUMS publishes these revisions, but RELEASES in upgrade.py does not list them')

    def test_this_directory_passes_the_source_checks(self):
        def runner(args, data=None, timeout=60):
            self.assertEqual(args, ['bash', '-n'])
            return subprocess.run(['/bin/bash', '-n'], input=data, capture_output=True, text=True, timeout=30)
        sources = U.read_sources(U.System(runner=runner), U.SOURCE)
        self.assertEqual(sorted(sources), sorted(U.NAMES))
        self.assertEqual(sources['xq-proxyctl'], (U.SOURCE / 'xq-proxyctl').read_bytes())
        self.assertEqual(U.read_installer(U.SOURCE), INSTALLER)

    def test_this_directorys_revision_gives_the_checks_what_they_read(self):
        """DEPLOY-4: the precondition checks run on the controller of this directory as install.py runs them."""
        box = self.box(sources={name: (U.SOURCE / name).read_bytes() for name in U.NAMES})
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        installer = U.installer_scope(U.SOURCE, INSTALLER)
        scope = installer['controller_scope']((U.SOURCE / 'xq-proxyctl').read_bytes())
        probes = installer['guard_probes']((U.SOURCE / 'xq-proxyctl').read_bytes(), '172.21.32.1', 'eth0',
                                           f'xq_upgrade_probe_{os.getpid()}')
        self.assertEqual(box.host.guards, probes, 'both forms of the new guard, under a table of their own')
        self.assertEqual(len(probes), 2)
        self.assertEqual(box.host.probes, [installer['routing_probe'](scope, True)[5]])
        self.assertIn(installer['listener_command'](scope['DNS_PORT']), box.host.calls)

    def test_unreviewed_code_is_never_executed(self):
        """Code that SHA256SUMS does not list is not run, as root, for its checks."""
        for name in ('xq-proxyctl', U.INSTALLER):
            with self.subTest(name):
                box = self.box()
                marker = box.tmp / 'executed'
                path = box.source / name
                path.write_bytes(path.read_bytes() + f'\nopen({str(marker)!r}, "w").close()\n'.encode())
                code, out = box.main('--check')
                self.assertEqual(code, 1, out)
                self.assertIn('源文件与', out)
                self.assertFalse(marker.exists(), f'{name} was executed')
                self.assertEqual((box.host.guards, box.host.probes), ([], []))

    def test_sources_must_match_sha256sums(self):
        box = self.box()
        (box.source / 'xq-proxyctl').write_bytes(CTL_NEW + b'# edited after review\n')
        before = box.snapshot()
        code, out = box.main('--install')
        self.assert_unchanged(box, before, code, out)
        self.assertIn('源文件与', out)
        self.assertIn('sha256sum -c SHA256SUMS', out)
        (box.source.parent.parent / 'SHA256SUMS').unlink()
        code, out = box.main('--check')
        self.assert_unchanged(box, before, code, out)
        self.assertIn('无法读取', out)

    def test_broken_sources_are_refused(self):
        cases = {
            'controller syntax': {'xq-proxyctl': b'def broken(:\n'},
            'boot unit restarts': {BOOT: BOOT_OLD.replace(b'RemainAfterExit=yes', b'Restart=on-failure')},
            'boot unit conditional': {BOOT: BOOT_OLD.replace(b'[Service]', b'ConditionPathExists=/x\n[Service]')},
            'boot unit not boot-off': {BOOT: BOOT_OLD.replace(b'boot-off', b'off')},
        }
        for label, change in cases.items():
            with self.subTest(label):
                box = self.box(sources={**NEW, **change})
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
        box = self.box()
        box.host.fail[('bash', '-n')] = done(2, '', 'bash: line 3: syntax error near unexpected token')
        before = box.snapshot()
        code, out = box.main('--install')
        self.assert_unchanged(box, before, code, out)
        self.assertIn('bash -n', out)

    def test_a_core_unit_that_does_not_run_prepare_and_attach_as_root_is_refused(self):
        """The new controller attaches routes only to a core start its prepare recorded: the source unit runs
        prepare before the core and attach once it runs, as root (+), neither allowed to fail, each once."""
        prepare = '源 xq-proxy.service 不是以 root 执行 prepare 和 attach 的版本（ExecStartPre= 应只设一次，为 ' \
                  '+/usr/local/sbin/xq-proxyctl prepare）'
        attach = '源 xq-proxy.service 不是以 root 执行 prepare 和 attach 的版本（ExecStartPost= 应只设一次，为 ' \
                 '+/usr/local/sbin/xq-proxyctl attach）'
        cases = {
            'the unit of 2026-11-27, without prepare': (SERVICE_OLD.replace(PREPARE, b''), prepare),
            'prepare as the core\'s user': (SERVICE_OLD.replace(PREPARE, PREPARE.replace(b'=+', b'=')), prepare),
            'prepare allowed to fail': (SERVICE_OLD.replace(PREPARE, PREPARE.replace(b'=+', b'=-+')), prepare),
            'prepare emptied again': (SERVICE_OLD.replace(PREPARE, PREPARE + b'ExecStartPre=\n'), prepare),
            'attach twice': (SERVICE_OLD.replace(ATTACH, ATTACH * 2), attach),
            'attach of another controller': (SERVICE_OLD.replace(ATTACH, ATTACH.replace(b'/local', b'')), attach),
        }
        for label, (unit, said) in cases.items():
            with self.subTest(label):
                box = self.box(sources={**NEW, SERVICE: unit})
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(said, out)
                self.assertEqual((box.host.guards, box.host.probes), ([], []), 'nothing of the revision was run')

    def test_the_installers_checks_of_a_core_unit_are_run_on_the_new_one(self):
        """C3: revision_issues() runs install.py's own checks of an archived core unit on the new revision's:
        the capability the core needs for the entry, and the controller's prepare and attach as root."""
        box = self.box(sources=NEW_UNITS)
        plan = U.examine(box.system, box.source, 'chris')
        self.assertEqual(plan.revision, [])
        entry = '新版本的 xq-proxy.service 不让代理核心绑定 DNS 入口 127.0.0.1:40（xq-proxy.service {}），新版控制器会拒绝开启'
        hooks = ('新版本的 xq-proxy.service 没有以 root 执行新版控制器的 prepare 和 attach（xq-proxy.service must set '
                 '{0}= exactly once, to +/usr/local/sbin/xq-proxyctl {1}），新版控制器会拒绝开启')
        bounding = b'CapabilityBoundingSet=' + CAPABILITIES + b'\n'
        for label, unit, said in (
                ('the unit before 2026-11-27', SERVICE_NEW.replace(b' CAP_NET_BIND_SERVICE', b''),
                 entry.format('AmbientCapabilities= lacks CAP_NET_BIND_SERVICE')),
                ('a bounding set without it', SERVICE_NEW.replace(bounding, b'CapabilityBoundingSet=CAP_NET_ADMIN\n'),
                 entry.format('CapabilityBoundingSet= lacks CAP_NET_RAW CAP_NET_BIND_SERVICE')),
                ('an inverted bounding set', SERVICE_NEW.replace(bounding, b'CapabilityBoundingSet=~CAP_SYS_ADMIN\n'),
                 entry.format('must set CapabilityBoundingSet= exactly once, as a plain list')),
                ('no prepare', SERVICE_NEW.replace(PREPARE, b''), hooks.format('ExecStartPre', 'prepare')),
                ('attach allowed to fail', SERVICE_NEW.replace(ATTACH, ATTACH.replace(b'=+', b'=-+')),
                 hooks.format('ExecStartPost', 'attach'))):
            with self.subTest(label):
                plan.sources[SERVICE] = unit
                self.assertIn(said, U.revision_issues(box.system, plan))
        cases = {
            'the unit before 2026-11-27': SERVICE_NEW.replace(b' CAP_NET_BIND_SERVICE', b''),
            'a bounding set without it': SERVICE_NEW.replace(bounding, b'CapabilityBoundingSet=CAP_NET_ADMIN\n'),
        }
        for label, unit in cases.items():                   # as --install meets it: nothing is replaced
            with self.subTest(f'--install, {label}'):
                box = self.box(sources={**NEW_UNITS, SERVICE: unit})
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn('新版本的 xq-proxy.service 不让代理核心绑定 DNS 入口 127.0.0.1:40', out)


class CheckTests(Rehearsal):
    def test_check_plans_the_upgrade_from_each_layout_and_changes_nothing(self):
        for layout in LAYOUTS:
            with self.subTest(layout):
                box = self.box(layout=layout)
                before = box.snapshot()
                code, out = box.main('--check')
                self.assert_unchanged(box, before, code, out, expected_code=0)
                self.assertIn(f'替换  /usr/local/sbin/xq-proxyctl：{layout} 发布版', out)
                self.assertIn('不变  /etc/systemd/system/xq-proxy.service', out)
                self.assertIn(f'不变  {USER_FILE}', out)
                self.assertIn('不需要 daemon-reload', out)
                self.assertIn('干净的 OFF', out)
                self.assertIn('--install', out)
                self.assertEqual(box.host.reloads, 0)
                self.assertEqual(box.system.events, [])

    def test_check_refuses_while_on_and_says_how_to_get_to_off(self):
        box = self.box()
        box.host.switch_on()
        box.system.events.clear()
        before = box.snapshot()
        code, out = box.main('--check')
        self.assert_unchanged(box, before, code, out)
        for expected in ('代理当前为 ON', '开关为 ON：存在 /var/lib/xq-proxy/enabled', '开关为 ON：存在 /run/xq-proxy-enabled',
                         '代理核心 xq-proxy.service 为 active（running）', '内核中仍有防直连规则表 inet xq_proxy',
                         '仍有 IPv4 策略路由规则 18400、18401、18402', '仍有 IPv6 策略路由规则 18402',
                         '路由表 20260 仍有 IPv4 路由：default dev xq-tun', '路由表 20260 仍有 IPv6 路由：unreachable default',
                         'TUN 接口 xq-tun 仍存在', 'conntrack zone 20262 仍有 1 条', 'xq_proxyoff', 'xq_proxystatus',
                         '--install'):
            self.assertIn(expected, out)
        self.assertNotIn("记录的阶段", out)

    def test_each_residue_alone_refuses_without_any_change(self):
        def marker(path):
            return lambda box: box.put(path, b'on\n', 0o644)

        def phase(value):
            return lambda box: box.put(U.STATEFILE, json.dumps({**STATE, 'phase': value}).encode(), 0o600)

        def setter(**changes):
            def apply(box):
                for name, value in changes.items():
                    if name == 'rule':
                        family, rule = value
                        box.host.rules[family].append(rule)
                    elif name == 'route':
                        box.host.routes[value[0]] = value[1]
                    elif name == 'fail':
                        box.host.fail[value[0]] = value[1]
                    else:
                        setattr(box.host, name, value)
            return apply

        cases = {
            'enabled marker': (marker(U.ENABLED), '存在 /var/lib/xq-proxy/enabled'),
            'run marker': (marker(U.RUN_MARKER), '存在 /run/xq-proxy-enabled'),
            'guard table': (setter(guard=True), '防直连规则表 inet xq_proxy'),
            'rule 18400': (setter(rule=('-4', ON_RULES['-4'][0])), 'IPv4 策略路由规则 18400'),
            'rule 18401': (setter(rule=('-4', ON_RULES['-4'][1])), 'IPv4 策略路由规则 18401'),
            'IPv6 rule 18402': (setter(rule=('-6', ON_RULES['-6'][0])), 'IPv6 策略路由规则 18402'),
            # The rules of the 2026-11-28 revision, at priorities no earlier one uses: this feature's by their shape.
            'IPv4 DNS rule 18388': (setter(rule=('-4', ADDED_RULES['-4'][0])), '仍有 IPv4 策略路由规则 18388'),
            'IPv4 broadcast rule 18395': (setter(rule=('-4', ADDED_RULES['-4'][-1])), '仍有 IPv4 策略路由规则 18395'),
            'IPv6 DNS rule 18389': (setter(rule=('-6', ADDED_RULES['-6'][1])), '仍有 IPv6 策略路由规则 18389'),
            'IPv6 multicast rule 18392': (setter(rule=('-6', ADDED_RULES['-6'][-1])), '仍有 IPv6 策略路由规则 18392'),
            'rule 18402 from lo': (setter(rule=('-4', {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'})),
                                   '仍有 IPv4 策略路由规则 18402'),
            'IPv4 route': (setter(route=('-4', ON_ROUTES['-4'])), '路由表 20260 仍有 IPv4 路由：default dev xq-tun'),
            'IPv4 blackhole': (setter(route=('-4', [{'type': '6', 'dst': 'default', 'table': '20260', 'metric': 4278198272,
                                                     'flags': []}])),
                               '路由表 20260 仍有 IPv4 路由：blackhole default metric 4278198272'),
            'IPv6 route': (setter(route=('-6', ON_ROUTES['-6'])),
                           '路由表 20260 仍有 IPv6 路由：unreachable default dev lo metric 1024'),
            'TUN link': (setter(links=['lo', 'eth0', 'xq-tun']), 'TUN 接口 xq-tun 仍存在'),
            'DNS mapping': (setter(zone=[ZONE_ENTRY, ZONE_ENTRY]), 'conntrack zone 20262 仍有 2 条'),
            'core active': (setter(active={SERVICE: ('active', 'running'), BOOT: ('active', 'exited')}), 'active（running）'),
            'core restarting': (setter(active={SERVICE: ('activating', 'auto-restart'), BOOT: ('active', 'exited')}),
                                'activating（auto-restart）'),
            'core stopping': (setter(active={SERVICE: ('deactivating', 'stop-sigterm'), BOOT: ('active', 'exited')}),
                              'deactivating'),
            'boot reset running': (setter(active={SERVICE: ('inactive', 'dead'), BOOT: ('activating', 'start')}),
                                   '启动复位 xq-proxy-boot.service 正在执行'),
            'legacy resolver header': (lambda box: box.put(U.RESOLV, b'# Managed by xq-proxy while ON; OFF restores '
                                                           b'the original.\nnameserver 172.30.255.2\n', 0o644),
                                       '旧版控制器写入的 TUN DNS'),
            'legacy resolver address': (lambda box: box.put(U.RESOLV, b'nameserver 172.30.255.2\n', 0o644),
                                        '旧版控制器写入的 TUN DNS'),
            'OFF did not finish': (phase('disabling'), "记录的阶段是 'disabling'"),
            'ON did not finish': (phase('active'), "记录的阶段是 'active'"),
            'state unreadable': (lambda box: box.put(U.STATEFILE, b'{"phase": ', 0o600), '不是有效的 JSON'),
            'nft unreadable': (setter(fail=(('nft', '-j', 'list', 'tables'),
                                            done(1, '', 'Operation not permitted (you must be root)'))),
                               '无法列出 nft 表'),
            'rules unreadable': (setter(fail=(('ip', '-j', '-6', 'rule', 'show'),
                                              done(2, '', 'RTNETLINK answers: Address family not supported'))),
                                 '无法读取 IPv6 策略路由规则'),
            'routes unreadable': (setter(fail=(('ip', '-N', '-j', '-4', 'route', 'show', 'table', 'all'),
                                               done(1, '', 'RTNETLINK answers: Operation not permitted'))),
                                  '无法读取 IPv4 路由'),
            'routes unparsable': (setter(fail=(('ip', '-N', '-j', '-6', 'route', 'show', 'table', 'all'),
                                               done(0, '[{"dst": "default"', ''))),
                                  '无法解析 IPv6 路由'),
            'conntrack unreadable': (setter(fail=((U.CONNTRACK, '-L', '-f', 'ipv4', '--zone', '20262'),
                                                  done(1, '', 'conntrack v1.4.8 (conntrack-tools): Operation failed'))),
                                     '无法列出 conntrack zone 20262'),
        }
        for label, (apply, expected) in cases.items():
            with self.subTest(label):
                box = self.box()
                apply(box)
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(expected, out)
                self.assertNotIn('已被其他规则占用', out)          # this feature's own, never someone else's
                self.assertEqual(box.backups(), [])

    def test_someone_elses_rule_where_only_the_new_revision_has_rules_stands_in_the_way_of_that_revision(self):
        """A rule at 18388-18395 (IPv6: 18388-18392) that is not this feature's: no earlier revision used
        those priorities, so it is no residue, and no OFF removes it. The new revision's ON would refuse
        over it: installing that revision is refused, and nothing else is."""
        taken = '已被其他规则占用；新版本开启会拒绝'
        v4 = f'{taken}（新版本的 IPv4 规则使用 18388–18395、18400–18402，xq-proxyctl off 不删除不属于本功能的规则）。'
        v6 = f'{taken}（新版本的 IPv6 规则使用 18388–18392、18402，xq-proxyctl off 不删除不属于本功能的规则）。'
        lan = ADDED_RULES['-4'][2]
        cases = {
            'a private range for every input device': ('-4', {k: v for k, v in lan.items() if k != 'iif'},
                                                       'IPv4 策略路由优先级 18390 ' + v4 + '请先把这些规则移到其他优先级'
                                                       '（ip -4 rule show 列出它们）'),
            'another range from lo': ('-4', {**ADDED_RULES['-4'][4], 'dst': '192.168.1.0', 'dstlen': 24},
                                      'IPv4 策略路由优先级 18392 ' + v4),
            'DNS over TLS from lo': ('-4', {**ADDED_RULES['-4'][1], 'dport': 853}, 'IPv4 策略路由优先级 18389 ' + v4),
            'two of them': ('-4', [{**lan, 'table': '100'}, {'priority': 18394, 'src': 'all', 'fwmark': '0x1',
                                                              'table': '100'}],
                            'IPv4 策略路由优先级 18390、18394 ' + v4),
            'IPv6 DNS into a table': ('-6', {**ADDED_RULES['-6'][0], 'table': '20260'}, 'IPv6 策略路由优先级 18388 ' + v6),
            'an IPv6 mark rule': ('-6', {'priority': 18391, 'src': 'all', 'fwmark': '0x1', 'table': '100'},
                                  'IPv6 策略路由优先级 18391 ' + v6 + '请先把这些规则移到其他优先级（ip -6 rule show 列出它们）'),
        }
        for label, (family, rules, said) in cases.items():
            with self.subTest(label):
                box = self.box()
                box.host.rules[family].extend(rules if isinstance(rules, list) else [rules])
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(said, out)
                self.assertIn('开关与残留：干净的 OFF', out)
                self.assertNotIn('xq-proxyctl off 清理', out)
                self.assertEqual(box.backups(), [])
        # 18393-18395 are no priority of the new revision for IPv6; with nothing to install, nothing is needed.
        box = self.box()
        box.host.rules['-6'].append({'priority': 18393, 'src': 'all', 'fwmark': '0x1', 'table': '100'})
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        box = self.box(sources=LAYOUTS['2026-11-14'])
        box.host.rules['-4'].append({'priority': 18390, 'src': 'all', 'fwmark': '0x1', 'table': '100'})
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('已是本目录的版本', out)

    def test_an_ipv6_rule_at_18400_or_18401_is_someone_elses(self):
        """No revision has added an IPv6 rule at 18400 or 18401, and the new one reserves neither: a rule there is
        no residue and in the way of neither --install nor --rollback, as one at a priority no revision uses.
        At 18400-18402 of IPv4 and 18402 of IPv6 any rule stays residue."""
        foreign = {'src': 'all', 'fwmark': '0x1', 'table': '100'}
        for priority in (18400, 18401):
            with self.subTest(priority=priority):
                box = self.box()
                box.host.rules['-6'].append({'priority': priority, **foreign})
                out = self.install(box)
                self.assertIn('开关与残留：干净的 OFF', out)
                self.assertNotIn('IPv6 策略路由', out)
                (backup,) = box.backups()
                code, out = box.main('--rollback', f'/var/backups/{backup.name}')
                self.assertEqual(code, 0, out)
                self.assertIn('回滚完成：代理保持 OFF', out)
        for family, priority in (('-4', 18400), ('-4', 18401), ('-4', 18402), ('-6', 18402)):
            with self.subTest(family=family, priority=priority):
                box = self.box()
                box.host.rules[family].append({'priority': priority, **foreign})
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(f'仍有 {"IPv4" if family == "-4" else "IPv6"} 策略路由规则 {priority}', out)

    def test_the_clean_off_names_every_priority_it_was_read_for(self):
        code, out = self.box().main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('开关与残留：干净的 OFF（没有 ON 标记、防直连规则表、策略路由 18400–18402（IPv6 为 18402）的规则和本功能在 '
                      '18388–18395 的规则、路由表 20260 的路由、xq-tun 和 conntrack zone 20262 中的连接）', out)

    def test_routes_of_other_tables_are_not_residue(self):
        box = self.box()
        box.host.routes = {'-4': [], '-6': []}
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('干净的 OFF', out)
        self.assertIn(['ip', '-N', '-j', '-4', 'route', 'show', 'table', 'all'], box.host.calls)

    def test_kernel_without_ipv6_is_checked_for_ipv4_only(self):
        box = self.box()
        box.host.families = ('-4',)
        code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        self.assertFalse([args for args in box.host.calls if '-6' in args], box.host.calls)

    def test_failed_core_and_foreign_objects_are_not_residue(self):
        box = self.box()
        box.host.active[SERVICE] = ('failed', 'failed')
        box.host.rules['-4'].append({'priority': 18500, 'src': 'all', 'table': '30000'})
        box.host.links.append('dummy0')
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)

    def test_unknown_contents_are_refused_as_local_modifications(self):
        for logical, name in ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE),
                              (U.UNIT_DIR / BOOT, BOOT), (USER_FILE, 'proxy.bash')):
            with self.subTest(name):
                box = self.box()
                path = box.path(logical)
                path.write_bytes(path.read_bytes() + b'# local change\n')
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(f'{logical}（sha256 ', out)
                self.assertIn('视为本地修改', out)
                self.assertIn(f'diff -u {logical} {box.source / name}', out)

    def test_untrusted_or_unexpected_installations_are_refused(self):
        def symlinked_controller(box):
            box.path(U.CONTROLLER).unlink()
            box.path(U.CONTROLLER).symlink_to(box.source / 'xq-proxyctl')

        def symlinked_config(box):
            real = box.path('/home/chris/real-xq')
            box.path('/home/chris/.config/xq').rename(real)
            box.path('/home/chris/.config/xq').symlink_to(real)

        def missing(logical):
            return lambda box: box.path(logical).unlink()

        def owned(logical, ids):
            return lambda box: box.system.owners.__setitem__(str(logical), ids)

        def unit(attribute, value):
            return lambda box: getattr(box.host, attribute).__setitem__(*value)

        cases = {
            'controller is a symlink': (symlinked_controller, '是符号链接'),
            'controller missing': (missing(U.CONTROLLER), '没有找到已安装的 /usr/local/sbin/xq-proxyctl'),
            'unit group-writable': (lambda box: box.path(U.UNIT_DIR / SERVICE).chmod(0o664), '可被 root 以外的用户写入'),
            'unit directory not root': (owned('/etc/systemd/system', (1000, 1000)), '/etc/systemd/system 不属于 root'),
            'controller not root': (owned(U.CONTROLLER, (1000, 1000)), '/usr/local/sbin/xq-proxyctl 不属于 root'),
            'proxy.bash owned by root': (owned(USER_FILE, (0, 0)), f'{USER_FILE} 不属于 chris'),
            'proxy.bash writable by a group': (lambda box: (box.path(USER_FILE).chmod(0o664),
                                                            box.system.owners.__setitem__(USER_FILE, (1000, 27))),
                                               '可被其他用户写入'),
            'config directory is a symlink': (symlinked_config, '是符号链接或不是目录'),
            'drop-in present': (unit('dropins', (SERVICE, '/etc/systemd/system/xq-proxy.service.d/x.conf')), 'drop-in'),
            'unit loaded elsewhere': (unit('fragment', (BOOT, '/run/systemd/system/xq-proxy-boot.service')), '来自'),
            'unit masked': (unit('load', (SERVICE, 'masked')), 'LoadState=masked'),
            'boot reset disabled': (unit('enabled', (BOOT, 'disabled')), '没有启用'),
            'core enabled': (unit('enabled', (SERVICE, 'enabled')), '被设为自动启动'),
            'core user missing': (lambda box: box.system.accounts.pop('xq-proxy'), '专用账号 xq-proxy 不存在'),
            'core missing': (missing(U.CORE), '缺少 /usr/bin/sing-box'),
            'core version': (lambda box: setattr(box.host, 'version', 'sing-box version 1.13.0\nTags: with_gvisor\n'),
                             '1.13.0'),
            'core without gvisor': (lambda box: setattr(box.host, 'version', 'sing-box version 1.14.4\nTags: with_quic\n'),
                                    'with_gvisor'),
            'not the host namespace': (lambda box: box.host.identity.append('当前不在宿主（PID 1）的网络命名空间中'),
                                       '网络命名空间'),
            # T6: every directory on the way is checked, not only the files, / itself among them.
            'root directory world-writable': (lambda box: box.path('/').chmod(0o777),
                                              '  - / 可被 root 以外的用户写入（权限 0777）；拒绝'),
            'root directory not root': (owned('/', (1000, 1000)), '  - / 不属于 root；拒绝'),
            'controller directory group-writable': (lambda box: box.path('/usr/local/sbin').chmod(0o775),
                                                    '/usr/local/sbin 可被 root 以外的用户写入（权限 0775）；拒绝'),
            'unit directory world-writable': (lambda box: box.path('/etc/systemd').chmod(0o757),
                                              '/etc/systemd 可被 root 以外的用户写入（权限 0757）；拒绝'),
            'backups world-writable': (lambda box: box.path(U.BACKUPS).chmod(0o777),
                                       '/var/backups 不能用来存放备份：/var/backups 可被 root 以外的用户写入（权限 0777）；拒绝'),
            'backups not root': (owned(U.BACKUPS, (1000, 1000)), '/var/backups 不能用来存放备份：/var/backups 不属于 root'),
            'home of another account': (owned('/home/chris', (1001, 1001)), '/home/chris 不属于 chris；拒绝'),
            'config directory of another account': (owned('/home/chris/.config', (1001, 1001)),
                                                    '/home/chris/.config 不属于 chris；拒绝'),
            'config directory world-writable': (lambda box: box.path('/home/chris/.config').chmod(0o777),
                                                '/home/chris/.config 可被其他用户写入（权限 0777）；拒绝'),
            'config directory writable by another group': (
                lambda box: (box.path('/home/chris/.config/xq').chmod(0o775),
                             box.system.owners.__setitem__('/home/chris/.config/xq', (1000, 27))),
                '/home/chris/.config/xq 可被其他用户写入（权限 0775）；拒绝'),
        }
        for label, (apply, expected) in cases.items():
            with self.subTest(label):
                box = self.box()
                apply(box)
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(expected, out)
                self.assertEqual(box.backups(), [])

    def test_the_new_revisions_needs_are_checked_before_any_change(self):
        """DEPLOY-4: what install.py checks of a fresh installation is checked of the new revision."""
        def put(logical, data):
            return lambda box: box.put(logical, data, 0o644)

        def fail(key, result):
            return lambda box: box.host.fail.__setitem__(key, result)

        cases = {
            'entry port threshold lowered': (put('/proc/sys/net/ipv4/ip_unprivileged_port_start', b'0\n'),
                                             'net.ipv4.ip_unprivileged_port_start 为 0：任何用户都能绑定新版本的 DNS 入口 '
                                             '127.0.0.1:40，新版控制器会拒绝开启'),
            'entry port threshold at the port': (put('/proc/sys/net/ipv4/ip_unprivileged_port_start', b'40\n'),
                                                 'net.ipv4.ip_unprivileged_port_start 为 40'),
            'entry port threshold unreadable': (put('/proc/sys/net/ipv4/ip_unprivileged_port_start', b'x\n'),
                                                '无法读取 net.ipv4.ip_unprivileged_port_start'),
            'entry port in use': (lambda box: setattr(box.host, 'listeners', 'udp UNCONN 0 0 127.0.0.1:40 0.0.0.0:* '
                                                       'users:(("dnsmasq",pid=7,fd=4))\n'),
                                  'TCP/UDP 端口 40 已被占用，新版控制器的 DNS 入口 127.0.0.1:40 需要它：udp UNCONN 0 0 '
                                  '127.0.0.1:40 0.0.0.0:* users:(("dnsmasq",pid=7,fd=4))'),
            'listeners unreadable': (fail(tuple(LISTENERS), done(1, '', 'Cannot open netlink socket')),
                                     '无法列出端口 40 上的监听：Cannot open netlink socket'),
            'conntrack missing': (lambda box: box.path('/usr/sbin/conntrack').unlink(),
                                  '新版控制器按绝对路径运行的工具缺失：/usr/sbin/conntrack (package conntrack)'),
            'tool not executable': (lambda box: box.path('/usr/bin/ss').chmod(0o644),
                                    '新版控制器按绝对路径运行的工具缺失：/usr/bin/ss'),
            'guard rejected': (fail(('nft', '--check', '-f', '-'), done(1, '', 'Error: Could not process rule: '
                                                                         'No such file or directory')),
                               '内核或 nftables 不能载入新版控制器的防直连规则（nft --check：Error: Could not process rule'),
            'routing rejected': (fail(('unshare',), done(2, '', 'RTNETLINK answers: Operation not supported')),
                                 '内核不能容纳新版控制器的策略路由和路由表 20260 的常驻路由（在临时网络命名空间中试加：'
                                 'RTNETLINK answers: Operation not supported）'),
            'no default gateway': (lambda box: setattr(box.host, 'main_routes', MAIN_ROUTES[1:]),
                                   '找不到物理网卡的 IPv4 默认网关'),
            'controller without its entry': (lambda box: box.write_sources({**NEW, 'xq-proxyctl': CTL_NEW.replace(
                                                 b'DNS_PORT = 40\n', b'')}),
                                             '无法从新版控制器读出它对本机的要求（KeyError'),
        }
        for label, (apply, expected) in cases.items():
            with self.subTest(label):
                box = self.box()
                apply(box)
                before = box.snapshot()
                code, out = box.main('--install')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(expected, out)
                self.assertEqual(box.backups(), [])

    def test_the_entry_held_by_this_features_own_core_is_checked_after_off(self):
        """An installation that already uses entry 40, ON, and a later revision to install: the core
        listening there is no conflict, and whether the port is free is checked after OFF. A listener
        that is not the core unit's main process alone stays a conflict, ON or not."""
        later = CTL_NEW + b'# a later revision\n'
        releases = {**STAND_IN_RELEASES, 'xq-proxyctl': {**STAND_IN_RELEASES['xq-proxyctl'], sha(CTL_NEW): '2026-11-28'}}
        core_udp = f'udp UNCONN 0 0 127.0.0.1:40 0.0.0.0:* users:(("sing-box",pid={CORE_PID},fd=9))'
        core_tcp = f'tcp LISTEN 0 4096 127.0.0.1:40 0.0.0.0:* users:(("sing-box",pid={CORE_PID},fd=10))'
        other = 'udp UNCONN 0 0 0.0.0.0:40 0.0.0.0:* users:(("dnsmasq",pid=7,fd=4))'
        named = f'udp UNCONN 0 0 0.0.0.0:40 0.0.0.0:* users:(("pid={CORE_PID}",pid=7,fd=4))'   # a name says anything
        shared = (f'udp UNCONN 0 0 127.0.0.1:40 0.0.0.0:* users:(("sing-box",pid={CORE_PID},fd=9),'
                  '("helper",pid=8,fd=9))')
        unseen = 'udp UNCONN 0 0 127.0.0.1:40 0.0.0.0:*'                      # no process is seen to hold it
        deferred = (f'TCP/UDP 端口 40 现由本功能的代理核心监听（{SERVICE} 的主进程，PID {CORE_PID}）：'
                    'ON 时由本功能核心占用，OFF 后再检查新版本的 DNS 入口是否空闲')
        taken = 'TCP/UDP 端口 40 已被占用，新版控制器的 DNS 入口 127.0.0.1:40 需要它：'
        cases = {
            'the core alone': ([core_udp, core_tcp], deferred, [taken]),
            'the core and another program': ([core_udp, other], taken + other, [deferred, core_udp]),
            'a name that names the core': ([named], taken + named, [deferred]),
            'a socket the core shares': ([shared], taken + shared, [deferred]),
            'a socket no process holds': ([unseen], taken + unseen, [deferred]),
        }
        for label, (lines, said, unsaid) in cases.items():
            with self.subTest(label):
                box = self.box(sources=NEW_ALL)
                self.install(box)                                       # entry 40 is installed
                box.write_sources({**NEW_ALL, 'xq-proxyctl': later})
                box.host.switch_on()
                box.host.listeners = ''.join(line + '\n' for line in lines)
                box.host.calls.clear()
                box.system.chowns.clear()
                before = box.snapshot()
                with mock.patch.object(U, 'RELEASES', releases):
                    code, out = box.main('--check')
                self.assert_unchanged(box, before, code, out)
                self.assertIn('代理当前为 ON', out)
                self.assertIn(said, out)
                for text in unsaid:
                    self.assertNotIn(text, out)
        box.host.switch_off()                                           # the core is gone, and so is its socket
        with mock.patch.object(U, 'RELEASES', releases):
            code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('检查通过', out)
        box.host.listeners = other + '\n'                               # OFF, and the port is taken
        with mock.patch.object(U, 'RELEASES', releases):
            code, out = box.main('--check')
        self.assertEqual(code, 1, out)
        self.assertIn(taken + other, out)

    def test_the_kernel_probes_are_the_new_controllers_own(self):
        box = self.box()
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        installer = U.installer_scope(U.SOURCE, INSTALLER)
        self.assertEqual(box.host.guards, installer['guard_probes'](CTL_NEW, '172.21.32.1', 'eth0',
                                                                    f'xq_upgrade_probe_{os.getpid()}'))
        self.assertTrue(all(text.startswith(f'table inet xq_upgrade_probe_{os.getpid()} {{\n') for text in box.host.guards))
        (probe,) = box.host.probes
        self.assertEqual(probe.splitlines(), [
            'set -e', '/usr/sbin/ip -4 route add blackhole default metric 32760 table 20260',
            '/usr/sbin/ip -6 route add unreachable default metric 1024 table 20260',
            '/usr/sbin/ip -4 rule add pref 18388 iif lo ipproto udp dport 53 lookup 20260',
            '/usr/sbin/ip -4 rule add pref 18395 iif lo to 255.255.255.255/32 lookup main',
            '/usr/sbin/ip -4 rule add pref 18401 uidrange 0-0 lookup main',
            '/usr/sbin/ip -4 rule add pref 18402 iif lo lookup 20260',
            '/usr/sbin/ip -6 rule add pref 18389 iif lo ipproto tcp dport 53 unreachable',
            '/usr/sbin/ip -6 rule add pref 18402 iif lo lookup 20260'])
        box = self.box()
        box.host.families = ('-4',)
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertFalse([line for line in box.host.probes[0].splitlines() if ' -6 ' in line])
        box = self.box(sources=LAYOUTS['2026-11-14'])          # nothing to install: nothing to probe
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertEqual((box.host.guards, box.host.probes), ([], []))

    def test_zone_connections_are_told_apart(self):
        """DEPLOY-2, X11: DNS mappings, this feature's other connections, and another program's."""
        for line, kind in ZONE_SAMPLES:
            with self.subTest(line):
                self.assertEqual(U.zone_kind(line), kind)

    def test_the_controller_judges_the_zone_as_zone_kind_does(self):
        """X11: this directory's controller, loaded as install.py's controller_scope() loads it for the
        upgrade's checks, holds the same connections of the zone for its own (own_flow(): what its ON
        accepts and its OFF deletes) as zone_kind() does, on the same table, with the same constants."""
        installer = U.installer_scope(U.SOURCE, INSTALLER)
        controller = installer['controller_scope']((U.SOURCE / 'xq-proxyctl').read_bytes())
        self.assertEqual((controller['DNS_ZONE'], controller['DNS_MARK'], controller['CORE_MARK']),
                         (U.DNS_ZONE, U.DNS_MARK, U.CORE_MARK))
        self.assertEqual({(controller['DNS_LISTEN'], str(port))
                          for port in (controller['DNS_PORT'], controller['LEGACY_DNS_PORT'])}, U.DNS_ENTRIES)
        self.assertEqual({kind for _, kind in ZONE_SAMPLES}, {'mapping', 'leftover', 'foreign'})
        for line, kind in ZONE_SAMPLES:
            with self.subTest(line):
                self.assertEqual(U.zone_kind(line), kind)
                self.assertEqual(controller['own_flow'](line), kind != 'foreign',
                                 f'the controller holds it for {"someone else" if kind != "foreign" else "its own"}')

    def test_the_rules_and_the_core_unit_are_judged_as_the_new_controller_judges_them(self):
        """upgrade.py reads the kernel and systemd without either controller. What it holds for this feature's
        rules at the priorities only the 2026-11-28 revision uses, and what it requires of the loaded core unit,
        are what this directory's controller adds, owns and requires: the same priorities, ranges and
        transports, the same shapes as ip lists them (with -N or without), the same properties and commands."""
        installer = U.installer_scope(U.SOURCE, INSTALLER)
        controller = installer['controller_scope']((U.SOURCE / 'xq-proxyctl').read_bytes())
        self.assertEqual(U.PRIORITIES, controller['PRIORITIES'])
        self.assertEqual(U.DNS_RULES, {priority: tuple(names)
                                       for priority, names in controller['DNS_RULE_PROTOCOLS'].items()})
        for family, ranges in (('-4', controller['LAN_V4']), ('-6', controller['LAN_V6'])):
            self.assertEqual(U.LAN_RULES[family], dict(zip(controller['LAN_PRIORITIES'][family], ranges)))
            self.assertEqual(set(controller['RESERVED'][family]) - set(U.PRIORITIES), {*U.DNS_RULES, *U.LAN_RULES[family]})
            self.assertEqual(set(controller['RESERVED'][family]) & set(U.PRIORITIES), set(U.FAMILY_PRIORITIES[family]))
        added = {(family, priority) for family, priority, _ in controller['wanted_rules']({'uid': 999})
                 if priority not in U.PRIORITIES}
        self.assertEqual({(family, rule['priority']) for family, rules in ADDED_RULES.items() for rule in rules}, added)
        numeric = {'main': '254', 'udp': 'ipproto-17', 'tcp': 'ipproto-6', 'unreachable': '7'}
        for family, rules in ADDED_RULES.items():
            for rule in rules:
                with self.subTest(family=family, priority=rule['priority']):
                    listed = {key: numeric.get(value, value) if isinstance(value, str) else value
                              for key, value in rule.items()}
                    others = [dict(rule, iif='eth0'), {key: value for key, value in rule.items() if key != 'iif'},
                              dict(rule, fwmark='0x1'), dict(rule, src='10.0.0.1', srclen=32),
                              dict(rule, dst='192.0.2.0', dstlen=24) if 'dst' in rule else dict(rule, dport=853)]
                    for shape, own in [(rule, True), (listed, True), *((other, False) for other in others)]:
                        self.assertEqual(U.own_rule(shape, family), own, shape)
                        self.assertEqual(controller['owned_rule'](shape, {'uid': 999}, family), own, shape)
        # The loaded core unit: the properties and commands the controller's unit_fault() reads.
        self.assertEqual(U.LOADED_PROPERTIES, ('AmbientCapabilities', 'CapabilityBoundingSet', 'NeedDaemonReload',
                                               *(shown for shown, _, _ in controller['UNIT_HOOKS'])))
        self.assertEqual(list(U.CORE_HOOKS), [(written, action) for _, written, action in controller['UNIT_HOOKS']])
        self.assertEqual(str(U.CONTROLLER), controller['INSTALLED'])
        command = ('{{ path={} ; argv[]={} ; flags={} ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; '
                   'status=0/0 }}')
        for action in ('prepare', 'attach'):
            for path, argv, flags in ((U.CONTROLLER, f'{U.CONTROLLER} {action}', 'privileged'),
                                      (U.CONTROLLER, f'{U.CONTROLLER} {action}', ''),
                                      (U.CONTROLLER, f'{U.CONTROLLER} {action}', 'ignore-failure privileged'),
                                      (U.CONTROLLER, f'{U.CONTROLLER} {action}', 'privileged no-env-expand'),
                                      (U.CONTROLLER, f'{U.CONTROLLER} {action} now', 'privileged'),
                                      ('/usr/sbin/xq-proxyctl', f'/usr/sbin/xq-proxyctl {action}', 'privileged')):
                value = command.format(path, argv, flags)
                with self.subTest(value=value):
                    self.assertEqual(U.privileged_hook(value, action), controller['privileged_hook'](value, action))
        shipped = loaded_show((U.SOURCE / SERVICE).read_text()) + ['NeedDaemonReload=no']
        system = SimpleNamespace(run=lambda args, **options: done(0, ''.join(line + '\n' for line in shipped)))
        self.assertEqual(U.loaded_core_issues(system), [])

    def test_each_kind_of_zone_connection_gets_its_own_remedy(self):
        """DEPLOY-2: only what the installed controller's OFF removes is sent to OFF."""
        off = 'OFF 状态仍有本功能的残留：先执行 sudo /usr/local/sbin/xq-proxyctl off 清理'
        expire = '已安装的控制器的 OFF 删不掉：2026-11-14、2026-11-15 版的 OFF 只删带 DNS 标记的映射'
        delete = f'不想等，也可以立即删除：sudo {U.CONNTRACK} -D -f ipv4 --zone 20262'
        foreign = f'不属于本功能的连接，任何版本的 xq-proxyctl off 都不会删'
        cases = {
            'mappings': ([ZONE_ENTRY], ['conntrack zone 20262 仍有 1 条本功能的 DNS 映射', off], [expire, foreign]),
            'leftovers': ([LATE_ANSWER, LATE_ANSWER], ['conntrack zone 20262 仍有 2 条本功能留下、但没有 DNS 标记的连接',
                                                        expire, '自行过期', delete], [off, foreign]),
            'block-only leftovers': ([BLOCK_ONLY], ['conntrack zone 20262 仍有 1 条本功能留下、但没有 DNS 标记的连接'
                                                    '（涉及 DNS 入口 127.0.0.1:40 或 127.0.0.1:1053、带核心连接标记 '
                                                    '0x04000000，或是发往 53 端口的 TCP/UDP）', expire, delete],
                                     [off, foreign]),
            'foreign': ([FOREIGN], ['conntrack zone 20262 有 1 条不属于本功能的连接', foreign,
                                    f'sudo {U.CONNTRACK} -L -f ipv4 --zone 20262'], [off, expire, delete]),
            'leftovers beside foreign': ([LATE_ANSWER, FOREIGN], [expire, foreign], [off, delete]),
            'mappings beside leftovers': ([ZONE_ENTRY, LATE_ANSWER], [off, expire, delete], [foreign]),
        }
        for label, (zone, said, unsaid) in cases.items():
            with self.subTest(label):
                box = self.box()                    # the 2026-11-14 controller is installed
                box.host.zone = zone
                before = box.snapshot()
                code, out = box.main('--check')
                self.assert_unchanged(box, before, code, out)
                for text in said:
                    self.assertIn(text, out)
                for text in unsaid:
                    self.assertNotIn(text, out)
                self.assertIn(f'sudo python3 -I {U.SCRIPT} --check', out)

    def test_off_is_advised_for_leftovers_only_where_the_installed_controller_removes_them(self):
        """DEPLOY-2: a release after 2026-11-15 removes them; a local modification is not relied on."""
        off = 'OFF 状态仍有本功能的残留：先执行 sudo /usr/local/sbin/xq-proxyctl off 清理'
        expire = '已安装的控制器的 OFF 删不掉'
        later = CTL_1115.replace(b'"2026-11-15"', b'"2026-12-01"')
        releases = {**STAND_IN_RELEASES, 'xq-proxyctl': {**STAND_IN_RELEASES['xq-proxyctl'], sha(later): '2026-12-01'}}
        for label, installed, said, unsaid in (('local modification', CTL_1115 + b'# edited here\n', expire, off),
                                               ('later release', later, off, expire)):
            with self.subTest(label):
                box = self.box(sources=NEW_ALL)
                box.put(U.CONTROLLER, installed, 0o755)
                box.host.zone = [LATE_ANSWER]
                before = box.snapshot()
                with mock.patch.object(U, 'RELEASES', releases):
                    code, out = box.main('--check')
                self.assert_unchanged(box, before, code, out)
                self.assertIn('conntrack zone 20262 仍有 1 条本功能留下、但没有 DNS 标记的连接', out)
                self.assertIn(said, out)
                self.assertNotIn(unsaid, out)

    def test_special_mode_bits_are_refused_before_any_change(self):
        """DEPLOY-1: --check refuses what --rollback could not put back."""
        for logical, mode in ((U.CONTROLLER, 0o4755), (U.UNIT_DIR / BOOT, 0o1644), (USER_FILE, 0o2644)):
            with self.subTest(str(logical)):
                box = self.box()
                box.path(logical).chmod(mode)
                before = box.snapshot()
                code, out = box.main('--check')
                self.assert_unchanged(box, before, code, out)
                self.assertIn(f'{logical} 有 setuid、setgid 或 sticky 位（权限 {mode:04o}）', out)

    def test_directories_of_root_and_of_the_account_alone_are_trusted(self):
        """T6: only the account's own group may write in its home; a setgid root directory is fine."""
        box = self.box()
        box.path('/home/chris/.config').chmod(0o2775)                 # group chris (the account's own)
        box.path('/usr/local/sbin').chmod(0o2755)
        box.system.owners['/usr/local/sbin'] = (0, 50)
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)

    def test_missing_backup_directory_is_found_before_any_change(self):
        box = self.box()
        box.path(U.BACKUPS).rmdir()
        before = box.snapshot()
        code, out = box.main('--install')
        self.assert_unchanged(box, before, code, out)
        self.assertIn('缺少 /var/backups，无法备份要替换的文件', out)
        box = self.box(sources=LAYOUTS['2026-11-14'])             # nothing to replace: no backup needed
        box.path(U.BACKUPS).rmdir()
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('已是本目录的版本', out)

    def test_unknown_account_is_refused(self):
        box = self.box()
        before = box.snapshot()
        code, out = box.main('--check', user='nobody-here')
        self.assert_unchanged(box, before, code, out)
        self.assertIn('账号 nobody-here 不存在', out)


class InstallTests(Rehearsal):
    def test_install_from_each_layout_replaces_only_what_changed(self):
        for layout in LAYOUTS:
            with self.subTest(layout):
                box = self.box(layout=layout)
                before, _ = box.snapshot()
                out = self.install(box)
                self.assertEqual(box.installed(U.CONTROLLER), (CTL_NEW, 0o755, 0, 0))
                after, _ = box.snapshot()
                for logical in (U.UNIT_DIR / SERVICE, U.UNIT_DIR / BOOT, USER_FILE, U.STATEFILE):
                    self.assertEqual(after[str(logical)], before[str(logical)], logical)
                self.assertNotEqual(after[str(U.CONTROLLER)][2], before[str(U.CONTROLLER)][2], 'a new inode')
                self.assertEqual(box.host.reloads, 0)
                self.assertEqual(box.host.verified, [])
                self.assertEqual([args for args in box.host.calls if not read_only(args)],
                                 [LOADED_SHOW, [str(U.CONTROLLER), 'status']])
                (backup,) = box.backups()
                self.assertRegex(backup.name, r'^xq-proxy-before-upgrade-\d{8}T\d{6}Z-[0-9a-f]{8}$')
                self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o700)
                self.assertEqual(box.owner(U.BACKUPS / backup.name), (0, 0))
                manifest = box.manifest(backup)
                self.assertEqual(manifest['result'], 'installed')
                self.assertEqual(manifest['user'], {'name': 'chris', 'uid': 1000, 'gid': 1000, 'home': '/home/chris'})
                self.assertEqual(manifest['files'], [{
                    'name': 'xq-proxyctl', 'path': '/usr/local/sbin/xq-proxyctl', 'copy': 'xq-proxyctl',
                    'sha256': sha(LAYOUTS[layout]['xq-proxyctl']), 'mode': '0755', 'uid': 0, 'gid': 0,
                    'release': layout,
                    'installed': {'sha256': sha(CTL_NEW), 'mode': '0755', 'uid': 0, 'gid': 0}}])
                self.assertEqual(manifest['state']['sha256'], sha(box.path(U.STATEFILE).read_bytes()))
                self.assertFalse(manifest['state']['restore'])
                self.assertEqual(manifest['units_changed'], [])
                for name, data in (('xq-proxyctl', LAYOUTS[layout]['xq-proxyctl']),
                                   ('state.json', box.path(U.STATEFILE).read_bytes())):
                    self.assertEqual((backup / name).read_bytes(), data)
                    self.assertEqual(stat.S_IMODE((backup / name).stat().st_mode), 0o600)
                    self.assertEqual(box.owner(U.BACKUPS / backup.name / name), (0, 0))
                self.assertEqual(sorted(item.name for item in backup.iterdir()),
                                 ['manifest.json', 'state.json', 'upgrade.log', 'xq-proxyctl'])
                self.assertIn('升级完成：代理保持 OFF', (backup / 'upgrade.log').read_text())
                for expected in ('xq_proxyon', 'xq_proxystatus', 'MainPID', 'xq_proxyoff', 'wsl --terminate',
                                 'boot-off completed', f'--rollback /var/backups/{backup.name}', '  | 代理状态：已关闭',
                                 # DEPLOY-6: only the new controller's boot-off names its own sha256.
                                 'sudo journalctl -b -t xq-proxyctl --no-pager',
                                 f'“boot-off completed: … controller {sha(CTL_NEW)[:12]}”'):
                    self.assertIn(expected, out)
                self.assertEqual(len(box.system.events), 1)
                self.assertIn('upgrade installed: xq-proxyctl', box.system.events[0])

    def test_changed_units_are_verified_and_reloaded_once(self):
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        out = self.install(box)
        self.assertEqual(box.installed(U.UNIT_DIR / SERVICE), (SERVICE_NEW, 0o644, 0, 0))
        self.assertEqual(box.installed(U.UNIT_DIR / BOOT), (BOOT_NEW, 0o644, 0, 0))
        self.assertEqual(box.host.verified, [[str(U.UNIT_DIR / SERVICE), str(U.UNIT_DIR / BOOT)]])
        self.assertEqual(box.host.reloads, 1)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_NEW, BOOT: BOOT_NEW})
        changing = [args for args in box.host.calls if not read_only(args)]
        # The core unit is judged as systemd holds it after the reload, before the new controller runs.
        self.assertEqual(changing, [['systemd-analyze', 'verify', str(U.UNIT_DIR / SERVICE), str(U.UNIT_DIR / BOOT)],
                                    ['systemctl', 'daemon-reload'], LOADED_SHOW, [str(U.CONTROLLER), 'status']])
        (backup,) = box.backups()
        self.assertEqual(box.manifest(backup)['units_changed'], [SERVICE, BOOT])
        self.assertIn('有变化，替换后核对并执行 systemctl daemon-reload', out)

    def test_stale_systemd_copy_is_reloaded_without_a_backup(self):
        box = self.box(sources=LAYOUTS['2026-11-14'])
        box.host.loaded[SERVICE] = b'an older copy\n'
        box.host.stamps[SERVICE] = (0, 0)                      # read from an older file: another inode and mtime
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('NeedDaemonReload=yes', out)
        out = self.install(box)
        self.assertEqual(box.host.reloads, 1)
        self.assertEqual(box.backups(), [])
        self.assertIn('升级完成', out)

    def test_replacement_is_atomic_and_flushed(self):
        box = self.box(sources=NEW_ALL)
        events = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            info = os.fstat(fd)
            events.append(('fsync', 'dir' if stat.S_ISDIR(info.st_mode) else 'file', info.st_ino))
            return real_fsync(fd)

        def replace(source, target, *, src_dir_fd=None, dst_dir_fd=None):
            events.append(('replace', source, target, os.fstat(src_dir_fd).st_ino, os.fstat(dst_dir_fd).st_ino))
            return real_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        with mock.patch.object(U.os, 'fsync', fsync), mock.patch.object(U.os, 'replace', replace):
            self.install(box)
        for logical in (U.CONTROLLER, U.UNIT_DIR / SERVICE, U.UNIT_DIR / BOOT, Path(USER_FILE)):
            directory = box.path(logical.parent).stat().st_ino
            (at,) = [index for index, item in enumerate(events) if item[0] == 'replace' and item[2] == logical.name
                     and item[3] == directory]
            self.assertTrue(events[at][1].startswith(f'.{logical.name}.upgrade-'), events[at])
            self.assertEqual(events[at][4], directory, 'renamed within the same directory')
            self.assertEqual(events[at - 1][:2], ('fsync', 'file'))
            self.assertEqual(events[at - 1][2], box.path(logical).stat().st_ino, 'the new file was flushed')
            self.assertEqual(events[at + 1], ('fsync', 'dir', directory))
            self.assertEqual([name for name in os.listdir(box.path(logical.parent)) if '.upgrade-' in name], [])

    def test_failure_after_a_replacement_restores_the_backup(self):
        def broken_status(box):
            box.host.status = lambda: ((1, '代理状态：OFF，但存在残留配置\n')
                                       if box.path(U.CONTROLLER).read_bytes() == CTL_NEW else (0, OFF_STATUS))

        def concurrent_on(box):
            def status():
                box.host.guard = True
                return 0, OFF_STATUS
            box.host.status = status

        def fail(args, result):
            return lambda box: box.host.fail.__setitem__(tuple(args), result)

        cases = {
            'new status fails': (broken_status, '新版控制器的 status 退出码为 1'),
            'guard appears meanwhile': (concurrent_on, '升级后不再是干净的 OFF'),
            'unit verification fails': (fail(['systemd-analyze', 'verify', str(U.UNIT_DIR / SERVICE),
                                              str(U.UNIT_DIR / BOOT)], done(1, '', 'Unknown key name')),
                                        'systemd-analyze verify 没有通过'),
            'daemon-reload fails once': (fail(['systemctl', 'daemon-reload'], [done(1, '', 'Access denied')]),
                                         'systemctl daemon-reload 失败'),
        }
        for label, (apply, expected) in cases.items():
            with self.subTest(label):
                box = self.box(layout='2026-11-15', sources=NEW_ALL)
                before = box.snapshot()[0]
                apply(box)
                code, out = box.main('--install')
                self.assertEqual(code, 1, out)
                self.assertIn(expected, out)
                self.assertIn('按备份恢复升级前的文件', out)
                for logical, name in ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE),
                                      (U.UNIT_DIR / BOOT, BOOT), (USER_FILE, 'proxy.bash')):
                    owner = (1000, 1000) if name == 'proxy.bash' else (0, 0)
                    mode = 0o755 if name == 'xq-proxyctl' else 0o644
                    self.assertEqual(box.installed(logical), (LAYOUTS['2026-11-15'][name], mode, *owner), logical)
                self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD}, 'systemd has the old units')
                (backup,) = box.backups()
                self.assertEqual(box.manifest(backup)['result'], 'restored')
                self.assertIn(f'备份保留在 /var/backups/{backup.name}', out)
                self.assertEqual(box.host.calls.count([str(U.CONTROLLER), 'status']),
                                 2 if label in ('new status fails', 'guard appears meanwhile') else 1)
                self.assertIn('upgrade failed and was restored', box.system.events[-1])
                after = box.snapshot()[0]
                for logical in (U.STATEFILE, U.CORE, U.RESOLV):
                    self.assertEqual(after[str(logical)], before[str(logical)])

    def test_a_reload_that_keeps_failing_is_reported_and_finished_by_rollback(self):
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')] * 2
        code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        self.assertEqual(box.installed(U.UNIT_DIR / SERVICE)[0], SERVICE_OLD)
        self.assertIn('文件已恢复，但 systemctl daemon-reload 失败', out)
        (backup,) = box.backups()
        self.assertIn(f'排除原因后执行 sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}（补做 daemon-reload', out)
        self.assertEqual(box.manifest(backup)['result'], 'restore-failed')
        self.assertEqual(box.host.reloads, 0)
        box.host.loaded[SERVICE] = SERVICE_NEW                 # what the failed reload may have left loaded
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertIn('在内存中的副本与磁盘不同', out)
        self.assertEqual(box.host.reloads, 1)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        self.assertEqual(box.manifest(backup)['result'], 'rolled-back')
        self.assertIn('restore-failed', [item['result'] for item in box.manifest(backup)['history']])

    def test_failure_writing_a_later_file_restores_the_earlier_ones(self):
        for failure in (OSError(28, 'No space left on device'), KeyboardInterrupt()):
            with self.subTest(type(failure).__name__):
                box = self.box(layout='2026-11-14', sources=NEW_ALL)
                real = U.write_file

                def write_file(system, logical, data, *rest, **options):
                    if str(logical) == USER_FILE and data == BASH_NEW:
                        raise failure
                    return real(system, logical, data, *rest, **options)

                with mock.patch.object(U, 'write_file', write_file):
                    code, out = box.main('--install')
                self.assertEqual(code, 1, out)
                self.assertEqual(box.installed(U.CONTROLLER), (CTL_1114, 0o755, 0, 0))
                self.assertEqual(box.installed(U.UNIT_DIR / SERVICE)[0], SERVICE_OLD)
                self.assertEqual(box.installed(U.UNIT_DIR / BOOT)[0], BOOT_OLD)
                self.assertEqual(box.installed(USER_FILE), (BASH_OLD, 0o644, 1000, 1000))
                self.assertEqual(box.host.reloads, 1, 'the units were written, so systemd reads them again')
                self.assertEqual(box.manifest(box.backups()[0])['result'], 'restored')

    def test_a_change_between_check_and_install_stops_before_any_replacement(self):
        box = self.box()
        real = U.back_up

        def back_up(system, plan, backup):
            manifest = real(system, plan, backup)
            box.host.guard = True
            return manifest

        before = box.snapshot()[0]
        with mock.patch.object(U, 'back_up', back_up):
            code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        self.assertIn('检查之后状态有变化', out)
        self.assertIn('还没有替换任何文件', out)
        after = box.snapshot()[0]
        self.assertEqual({path: value for path, value in after.items() if not path.startswith('/var/backups/')},
                         before)
        self.assertEqual(box.manifest(box.backups()[0])['result'], 'not-installed')
        self.assertNotIn([str(U.CONTROLLER), 'status'], box.host.calls)

    def test_a_failure_right_after_a_rename_puts_that_file_back(self):
        """T4: the directory flush after the controller's rename fails; the new controller is already in place."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        real_fsync = os.fsync
        armed = [True]

        def fsync(fd):
            if (armed[0] and stat.S_ISDIR(os.fstat(fd).st_mode)
                    and box.path(U.CONTROLLER).read_bytes() == CTL_NEW):
                armed[0] = False
                raise OSError(5, 'Input/output error')
            return real_fsync(fd)

        with mock.patch.object(U.os, 'fsync', fsync):
            code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        self.assertFalse(armed[0], 'the failure was injected')
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_1114, 0o755, 0, 0), 'the old controller is back')
        self.assertNotIn('还没有替换任何文件', out)
        self.assertIn('已恢复 /usr/local/sbin/xq-proxyctl', out)
        self.assertEqual(box.manifest(box.backups()[0])['result'], 'restored')

    def test_a_file_changed_after_the_plan_is_not_overwritten(self):
        """T4: a local edit between the plan and its replacement stops the upgrade, first file or later one."""
        def edit(box, logical):
            path = box.path(logical)
            path.write_bytes(path.read_bytes() + b'# edited meanwhile\n')

        real_back_up, real_write = U.back_up, U.write_file
        earlier = [U.CONTROLLER, U.UNIT_DIR / SERVICE, U.UNIT_DIR / BOOT]
        for logical, replaced in ((U.CONTROLLER, []), (USER_FILE, earlier)):
            with self.subTest(str(logical)):
                box = self.box(layout='2026-11-14', sources=NEW_ALL)

                def back_up(system, plan, backup):                   # the first file: edited once backed up
                    manifest = real_back_up(system, plan, backup)
                    if not replaced:
                        edit(box, logical)
                    return manifest

                def write_file(system, target, data, *rest, **options):  # a later one: while the boot unit is written
                    if replaced and Path(target) == U.UNIT_DIR / BOOT and data == BOOT_NEW:
                        edit(box, logical)
                    return real_write(system, target, data, *rest, **options)

                with mock.patch.object(U, 'back_up', back_up), mock.patch.object(U, 'write_file', write_file):
                    code, out = box.main('--install')
                self.assertEqual(code, 1, out)
                self.assertIn(f'{logical} 在检查之后被改动；停止升级', out)
                self.assertTrue(box.path(logical).read_bytes().endswith(b'# edited meanwhile\n'), 'the edit is kept')
                for other in replaced:
                    self.assertEqual(box.installed(other)[0], LAYOUTS['2026-11-14'][Path(other).name], other)
                (backup,) = box.backups()
                self.assertEqual(box.manifest(backup)['result'], 'restored' if replaced else 'not-installed')

    def test_what_is_read_back_after_the_replacement_must_be_what_was_written(self):
        """T5: verify() re-reads each installed file: its bytes and its owner."""
        def corrupt(system, logical, data, *rest, **options):
            if data == CTL_NEW:
                data = CTL_NEW + b'# not what was meant\n'
            return real(system, logical, data, *rest, **options)

        def misowned(system, logical, data, mode, uid, gid, account=None):
            if data == CTL_NEW:
                uid = 1000
            return real(system, logical, data, mode, uid, gid, account)

        real = U.write_file
        for label, replacement in (('content', corrupt), ('owner', misowned)):
            with self.subTest(label):
                box = self.box(layout='2026-11-14', sources=NEW)
                with mock.patch.object(U, 'write_file', replacement):
                    code, out = box.main('--install')
                self.assertEqual(code, 1, out)
                self.assertIn('/usr/local/sbin/xq-proxyctl 替换后的内容、权限或属主与预期不符', out)
                self.assertEqual(box.installed(U.CONTROLLER), (CTL_1114, 0o755, 0, 0))
                self.assertEqual(box.manifest(box.backups()[0])['result'], 'restored')
                self.assertEqual(box.host.calls.count([str(U.CONTROLLER), 'status']), 1,
                                 'the status of the controller put back, never of the file that was not ours')

    def test_systemd_still_holding_the_old_units_after_the_reload_fails_the_upgrade(self):
        """T5: daemon-reload returned 0 but systemd still reports NeedDaemonReload=yes. The restore's own
        daemon-reload loads nothing either, so the restore is not complete (2026-12-09, revision C: before it,
        the record said restored and nothing stood in the way of the next upgrade): restore-failed, until a
        --rollback of the backup has reloaded and checked; then the upgrade goes on (修好后能继续升级)."""
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        box.host.fail[('systemctl', 'daemon-reload')] = done(0)          # says it did, loads nothing
        code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        self.assertIn('daemon-reload 之后单元状态异常：xq-proxy.service 仍需 daemon-reload；xq-proxy-boot.service 仍需 '
                      'daemon-reload', out)
        self.assertEqual(box.installed(U.UNIT_DIR / SERVICE)[0], SERVICE_OLD)
        self.assertEqual(box.installed(U.UNIT_DIR / BOOT)[0], BOOT_OLD)
        (backup,) = box.backups()
        self.assertEqual(box.manifest(backup)['result'], 'restore-failed')
        self.assertIn('恢复后的核对没有通过：', out)
        self.assertIn('  - xq-proxy.service 仍需 daemon-reload（NeedDaemonReload=yes）', out)
        self.assertIn(f'排除原因后执行：sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}', out)
        self.assertNotIn('已恢复本次替换前的文件', out)
        for action in ('--check', '--install'):
            code, out = box.main(action)
            self.assertEqual(code, 1, out)
            self.assertIn(f'--rollback /var/backups/{backup.name}', out)
        self.assertEqual(len(box.backups()), 1)
        del box.host.fail[('systemctl', 'daemon-reload')]                # the fault is gone
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertIn('rolled-back（原为 restore-failed）', out)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        out = self.install(box)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_NEW, BOOT: BOOT_NEW})

    def test_the_core_unit_is_judged_as_systemd_holds_it_after_the_reload(self):
        """C3: the unit systemd held before the upgrade (a release before 2026-11-28: no prepare, no capability
        for the entry) would fail what the new controller's ON checks; what counts is the unit it holds once
        the new one is reloaded, read through the command runner after daemon-reload."""
        releases = {**STAND_IN_RELEASES, SERVICE: {**STAND_IN_RELEASES[SERVICE], sha(SERVICE_UNPREPARED): '2026-11-27'}}
        self.enterContext(mock.patch.object(U, 'RELEASES', releases))
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        box.put(U.UNIT_DIR / SERVICE, SERVICE_UNPREPARED, 0o644)
        box.host.read_units()                                   # systemd has read it as it is now
        self.assertEqual(U.loaded_core_issues(box.system),
                         ['AmbientCapabilities 缺少 CAP_NET_BIND_SERVICE', 'CapabilityBoundingSet 缺少 CAP_NET_BIND_SERVICE',
                          '没有以特权（+）执行的 ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare'])
        box.host.calls.clear()
        out = self.install(box)
        self.assertIn('替换  /etc/systemd/system/xq-proxy.service：2026-11-27 发布版', out)
        calls = box.host.calls
        self.assertEqual(calls.count(LOADED_SHOW), 1)
        self.assertLess(calls.index(['systemctl', 'daemon-reload']), calls.index(LOADED_SHOW))
        self.assertLess(calls.index(LOADED_SHOW), calls.index([str(U.CONTROLLER), 'status']))
        self.assertIn('已核对：systemd 加载的 xq-proxy.service 给代理核心所需的能力，并以 root 执行 prepare 和 attach', out)
        self.assertEqual(U.loaded_core_issues(box.system), [])

    def test_a_core_unit_the_new_controller_would_refuse_fails_the_upgrade(self):
        """C3: what the new controller's ON checks of the loaded core unit, checked before its status runs: a
        unit it would refuse puts the backup back, as any failed verification does."""
        loaded = loaded_show(SERVICE_NEW.decode()) + ['NeedDaemonReload=no']

        def shown(old, new=None):
            lines = [line if line != old else new for line in loaded if line != old or new is not None]
            self.assertNotEqual(lines, loaded, old)
            return done(0, ''.join(line + '\n' for line in lines))
        (prepare,) = [line for line in loaded if line.startswith('ExecStartPreEx=')]
        (attach,) = [line for line in loaded if line.startswith('ExecStartPostEx=')]
        (ambient,) = [line for line in loaded if line.startswith('AmbientCapabilities=')]
        (bounding,) = [line for line in loaded if line.startswith('CapabilityBoundingSet=')]
        cases = {
            'no prepare': (shown(prepare), '没有以特权（+）执行的 ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare'),
            'prepare as the core\'s user': (shown(prepare, prepare.replace('flags=privileged', 'flags=')),
                                            '没有以特权（+）执行的 ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare'),
            'attach allowed to fail': (shown(attach, attach.replace('flags=privileged', 'flags=ignore-failure privileged')),
                                       '没有以特权（+）执行的 ExecStartPost=+/usr/local/sbin/xq-proxyctl attach'),
            'attach of another controller': (shown(attach, attach.replace('/usr/local/sbin/', '/usr/sbin/')),
                                             '没有以特权（+）执行的 ExecStartPost=+/usr/local/sbin/xq-proxyctl attach'),
            'no capability for the entry': (shown(ambient, 'AmbientCapabilities=cap_net_admin cap_net_raw'),
                                            'AmbientCapabilities 缺少 CAP_NET_BIND_SERVICE'),
            'a bounding set without the core\'s': (shown(bounding, 'CapabilityBoundingSet=cap_net_bind_service'),
                                                   'CapabilityBoundingSet 缺少 CAP_NET_ADMIN CAP_NET_RAW'),
            'a unit file changed again': (shown('NeedDaemonReload=no', 'NeedDaemonReload=yes'),
                                          '单元文件已改动、尚未重新载入（NeedDaemonReload=yes）'),
            'systemd does not answer': (done(1, '', 'Failed to connect to bus: No such file or directory'),
                                        '无法读取 systemd 加载的 xq-proxy.service 的单元设置：Failed to connect to bus: '
                                        'No such file or directory'),
        }
        for label, (result, said) in cases.items():
            with self.subTest(label):
                box = self.box(layout='2026-11-15', sources=NEW_UNITS)
                box.host.fail[tuple(LOADED_SHOW)] = result
                code, out = box.main('--install')
                self.assertEqual(code, 1, out)
                self.assertIn(f'失败：systemd 加载的 xq-proxy.service 不能按新版控制器的要求启动代理核心：{said}\n', out)
                self.assertIn('按备份恢复升级前的文件', out)
                self.assertEqual(box.installed(U.UNIT_DIR / SERVICE)[0], SERVICE_OLD)
                self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD}, 'systemd has the old units')
                self.assertEqual(box.manifest(box.backups()[0])['result'], 'restored')
                calls = box.host.calls
                self.assertEqual(calls.count([str(U.CONTROLLER), 'status']), 1, 'only the restored controller ran')
                self.assertLess(calls.index(LOADED_SHOW), calls.index([str(U.CONTROLLER), 'status']))

    def test_a_backup_copy_that_reads_back_wrong_stops_before_any_replacement(self):
        """T5: back_up() re-reads every copy; the manual way back must exist before anything is replaced."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        real = U.write_file

        def write_file(system, logical, data, *rest, **options):
            if Path(logical).parent.parent == U.BACKUPS and Path(logical).name == 'xq-proxyctl':
                data = data[:-1]
            return real(system, logical, data, *rest, **options)

        before = box.snapshot()[0]
        with mock.patch.object(U, 'write_file', write_file):
            code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        (backup,) = box.backups()
        self.assertIn(f'备份副本 /var/backups/{backup.name}/xq-proxyctl 与原文件不一致', out)
        self.assertIn('还没有替换任何文件', out)
        after = box.snapshot()[0]
        self.assertEqual({path: value for path, value in after.items() if not path.startswith('/var/backups/')}, before)
        self.assertNotIn([str(U.CONTROLLER), 'status'], box.host.calls)

    def test_sigterm_or_sighup_puts_the_backup_back_as_ctrl_c_does(self):
        """DEPLOY-3: a closed terminal (SIGHUP, forwarded by sudo) or SIGTERM during the replacement."""
        for number in (signal.SIGTERM, signal.SIGHUP):
            name = signal.Signals(number).name
            with self.subTest(name):
                box = self.box(layout='2026-11-15', sources=NEW_ALL)

                def ended(signum, frame):
                    raise Died(f'{name}: the default action ends the process here')
                previous = signal.signal(number, ended)
                self.addCleanup(signal.signal, number, previous)
                box.host.hooks[('systemctl', 'daemon-reload')] = lambda: os.kill(os.getpid(), number)
                code, out = box.main('--install')
                self.assertEqual(code, 1, out)
                self.assertIn(f'失败：收到 {name}', out)
                self.assertIn('按备份恢复升级前的文件', out)
                for logical, file in ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE),
                                      (U.UNIT_DIR / BOOT, BOOT), (USER_FILE, 'proxy.bash')):
                    self.assertEqual(box.installed(logical)[0], LAYOUTS['2026-11-15'][file], logical)
                self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
                self.assertEqual(box.manifest(box.backups()[0])['result'], 'restored')
                self.assertIs(signal.getsignal(number), ended, 'the handler of the caller is back afterwards')

    def test_a_signal_during_the_restore_does_not_stop_it(self):
        box = self.box(layout='2026-11-15', sources=NEW_ALL)

        def ended(signum, frame):
            raise Died('the default action ends the process here')
        for number in (signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, number, signal.signal(number, ended))
        box.host.hooks[('systemctl', 'daemon-reload')] = lambda: os.kill(os.getpid(), signal.SIGTERM)
        real = U.write_file
        again, ignored = [], []

        def write_file(system, logical, data, *rest, **options):
            if data == CTL_1115 and Path(logical) == U.CONTROLLER:      # putting the old controller back
                again.append(logical)
                # Ignored, not merely caught: the commands the restore runs (daemon-reload) inherit it.
                ignored.extend(signal.getsignal(number) for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM))
                os.kill(os.getpid(), signal.SIGHUP)
                os.kill(os.getpid(), signal.SIGTERM)
            return real(system, logical, data, *rest, **options)

        with mock.patch.object(U, 'write_file', write_file):
            code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        self.assertEqual(again, [U.CONTROLLER])
        self.assertEqual(ignored, [signal.SIG_IGN] * 3)
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_1115, 0o755, 0, 0))
        self.assertEqual(box.installed(USER_FILE)[0], BASH_OLD)
        self.assertEqual(box.manifest(box.backups()[0])['result'], 'restored')

    def test_only_the_first_signal_stops_the_work(self):
        """Between the first signal and the restore's start a second one must not escape the handler."""
        with U.Interruptions() as guard:
            with self.assertRaises(U.Stopped):
                guard.handle(signal.SIGTERM, None)
            try:                                    # KeyboardInterrupt would end the whole test run
                later = guard.handle(signal.SIGHUP, None), guard.handle(signal.SIGINT, None)
            except KeyboardInterrupt as exc:
                self.fail(f'a second signal escaped the handler: {exc!r}')
            self.assertEqual(later, (None, None))
        with U.Interruptions() as guard, self.assertRaises(KeyboardInterrupt) as raised:
            guard.handle(signal.SIGINT, None)
        self.assertNotIsInstance(raised.exception, U.Stopped)

    def test_output_that_can_no_longer_be_shown_stops_nothing(self):
        """DEPLOY-3: | head, or a terminal gone: the upgrade completes, or its restore does; the log has it all."""
        for label, failing in (('upgrade completes', False), ('restore completes', True)):
            with self.subTest(label):
                box = self.box(layout='2026-11-14', sources=NEW_ALL)
                if failing:
                    box.host.status = lambda: ((1, '代理状态：OFF，但存在残留配置\n')
                                               if box.path(U.CONTROLLER).read_bytes() == CTL_NEW else (0, OFF_STATUS))
                screen, errors = Unshown('已替换'), io.StringIO()
                with contextlib.redirect_stdout(screen), contextlib.redirect_stderr(errors):
                    code = U.main(['--install', '--root', str(box.root), '--user', 'chris'], system=box.system)
                self.assertTrue(screen.broken)
                self.assertEqual(errors.getvalue(), '')
                (backup,) = box.backups()
                log = (backup / 'upgrade.log').read_text()
                if failing:
                    self.assertEqual(code, 1, log)
                    self.assertEqual(box.manifest(backup)['result'], 'restored')
                    self.assertEqual(box.installed(U.CONTROLLER), (CTL_1114, 0o755, 0, 0))
                    self.assertIn('已恢复本次替换前的文件', log)
                else:
                    self.assertEqual(code, 0, log)
                    self.assertEqual(box.manifest(backup)['result'], 'installed')
                    self.assertEqual(box.installed(U.CONTROLLER), (CTL_NEW, 0o755, 0, 0))
                    self.assertIn('升级完成：代理保持 OFF', log)
                    self.assertIn(f'--rollback /var/backups/{backup.name}', log)

    def interrupted(self, box, where):
        """An --install that ends outright at `where`: SIGKILL, or the machine stopped."""
        def end():
            raise Died(f'ended at {where}')
        box.host.hooks[where] = end
        with self.assertRaises(Died):
            box.main('--install')
        del box.host.hooks[where]
        (backup,) = box.backups()
        self.assertEqual(box.manifest(backup)['result'], 'backed-up')
        return backup

    def test_an_interrupted_upgrade_is_verified_by_the_next_and_named_for_rollback(self):
        """DEPLOY-3: every file was replaced, the end came before the result was recorded."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        backup = self.interrupted(box, (str(U.CONTROLLER), 'status'))
        for logical in (U.CONTROLLER, USER_FILE):
            self.assertEqual(box.installed(logical)[0], NEW_ALL[Path(logical).name])
        before = box.snapshot()
        box.host.calls.clear()
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn(f'未完成的升级：/var/backups/{backup.name}', out)
        self.assertIn('补做上次升级的验证', out)
        self.assertEqual(box.snapshot(), before)
        self.assertNotIn([str(U.CONTROLLER), 'status'], box.host.calls)
        code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        self.assertIn('补做上次中断的升级的验证', out)
        self.assertIn([str(U.CONTROLLER), 'status'], box.host.calls)
        self.assertIn(f'回到升级前的版本（同样须先 OFF）：sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}',
                      out)
        self.assertEqual(box.manifest(backup)['result'], 'installed')
        self.assertEqual(len(box.backups()), 1, 'no new backup: nothing was replaced')
        self.assertIn('完成', (backup / 'completion.log').read_text())
        code, out = box.main('--install')
        self.assertIn('已是本目录的版本，无需升级', out)
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        for logical, name in ((U.CONTROLLER, 'xq-proxyctl'), (USER_FILE, 'proxy.bash')):
            self.assertEqual(box.installed(logical)[0], LAYOUTS['2026-11-14'][name])

    def test_an_interrupted_upgrade_without_its_reload_gets_it_from_the_next(self):
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        backup = self.interrupted(box, ('systemctl', 'daemon-reload'))
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_NEW, BOOT: BOOT_NEW})
        self.assertIn('已核对：systemd 已加载新单元', out)
        self.assertIn(f'--rollback /var/backups/{backup.name}', out)
        self.assertEqual(box.manifest(backup)['result'], 'installed')

    def test_an_interrupted_upgrade_with_files_left_is_finished_and_both_backups_are_named(self):
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        real = U.write_file

        def write_file(system, logical, data, *rest, **options):
            if data == SERVICE_NEW:
                raise Died('ended while the core unit was written')
            return real(system, logical, data, *rest, **options)

        with mock.patch.object(U, 'write_file', write_file), self.assertRaises(Died):
            box.main('--install')
        (first,) = box.backups()
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_NEW)
        self.assertEqual(box.installed(U.UNIT_DIR / SERVICE)[0], SERVICE_OLD)
        code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        second = [backup for backup in box.backups() if backup != first][0]
        self.assertEqual([item['name'] for item in box.manifest(second)['files']], [SERVICE, BOOT, 'proxy.bash'])
        self.assertEqual((box.manifest(first)['result'], box.manifest(second)['result']), ('installed', 'installed'))
        self.assertIn('回到升级前的版本（同样须先 OFF），依次执行：\n'
                      f'  sudo python3 -I {U.SCRIPT} --rollback /var/backups/{second.name}\n'
                      f'  sudo python3 -I {U.SCRIPT} --rollback /var/backups/{first.name}', out)
        for backup in (second, first):
            code, out = box.main('--rollback', f'/var/backups/{backup.name}')
            self.assertEqual(code, 0, out)
        for logical, name in ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE), (U.UNIT_DIR / BOOT, BOOT),
                              (USER_FILE, 'proxy.bash')):
            self.assertEqual(box.installed(logical)[0], LAYOUTS['2026-11-14'][name], logical)

    def test_a_failed_verification_of_an_interrupted_upgrade_names_its_backup(self):
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        backup = self.interrupted(box, (str(U.CONTROLLER), 'status'))
        box.host.status = lambda: (1, '代理状态：OFF，但存在残留配置\n')
        before = box.snapshot()
        code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        self.assertIn('本次没有替换任何文件；上次中断的升级换上的文件保持现状', out)
        self.assertIn(f'回到升级前的版本（须先 OFF）：sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}', out)
        self.assertEqual(box.manifest(backup)['result'], 'backed-up', 'the next run verifies it again')
        after = box.snapshot()
        self.assertEqual({path: value for path, value in after[0].items() if not path.startswith('/var/backups/')},
                         {path: value for path, value in before[0].items() if not path.startswith('/var/backups/')})

    def test_an_interrupted_upgrade_to_another_revision_is_left_as_it_is(self):
        """X2: the next --install finishes an interrupted one only when that one installed this very
        revision; the backup of another stays backed-up and is not offered for this one's rollback."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        first = self.interrupted(box, (str(U.CONTROLLER), 'status'))
        later = CTL_NEW + b'# a later revision\n'
        releases = {**STAND_IN_RELEASES, 'xq-proxyctl': {**STAND_IN_RELEASES['xq-proxyctl'], sha(CTL_NEW): '2026-11-28'}}
        box.write_sources({**NEW_ALL, 'xq-proxyctl': later})
        with mock.patch.object(U, 'RELEASES', releases):
            code, out = box.main('--check')
            self.assertEqual(code, 0, out)
            self.assertNotIn('未完成的升级', out)
            code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        self.assertNotIn('补做上次中断的升级的验证', out)
        (second,) = [backup for backup in box.backups() if backup != first]
        self.assertEqual(box.manifest(first)['result'], 'backed-up', 'what it installed was never verified')
        self.assertEqual(box.manifest(second)['result'], 'installed')
        self.assertIn(f'--rollback /var/backups/{second.name}', out)
        self.assertNotIn(f'--rollback /var/backups/{first.name}', out)
        self.assertFalse((first / 'completion.log').exists())
        self.assertEqual(box.installed(U.CONTROLLER)[0], later)

    def test_a_signal_after_a_successful_verification_is_ignored(self):
        """X10: once the new files are verified there is nothing to put back, so a late SIGTERM
        neither stops the upgrade with a traceback nor leaves its backup marked backed-up."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)

        def ended(signum, frame):
            raise Died('the default action ends the process here')
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, ended))
        real = U.write_manifest
        seen = []

        def write_manifest(system, backup, manifest):
            if manifest.get('result') == 'installed' and not seen:
                seen.append(signal.getsignal(signal.SIGTERM))
                os.kill(os.getpid(), signal.SIGTERM)
            return real(system, backup, manifest)

        with mock.patch.object(U, 'write_manifest', write_manifest):
            try:
                code, out = box.main('--install')
            except KeyboardInterrupt as exc:            # U.Stopped: would end the whole test run
                self.fail(f'a signal after the verification stopped the upgrade: {exc!r}')
        self.assertEqual(code, 0, out)
        self.assertEqual(seen, [signal.SIG_IGN], 'ignored from the verification on')
        (backup,) = box.backups()
        self.assertEqual(box.manifest(backup)['result'], 'installed')
        self.assertIn('升级完成：代理保持 OFF', out)
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_NEW, 0o755, 0, 0))
        self.assertIs(signal.getsignal(signal.SIGTERM), ended, 'the handler of the caller is back afterwards')

    def test_rerun_after_upgrade_changes_nothing(self):
        box = self.box(sources=NEW_ALL)
        self.install(box)
        box.host.calls.clear()
        box.system.chowns.clear()
        before = box.snapshot()
        for action in ('--check', '--install'):
            code, out = box.main(action)
            self.assertEqual(code, 0, out)
            self.assertIn('已是本目录的版本，无需升级', out)
            self.assertEqual(box.snapshot(), before)
            self.assertTrue(all(read_only(args) for args in box.host.calls))
        self.assertEqual(len(box.backups()), 1)
        box.host.switch_on()
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('开关与残留：ON', out)
        self.assertIn('已是本目录的版本', out)

    def test_interrupted_upgrade_is_completed(self):
        box = self.box(sources=NEW_UNITS)
        box.put(U.CONTROLLER, CTL_NEW, 0o755)
        code, out = box.main('--install')
        self.assertEqual(code, 0, out)
        self.assertIn('不变  /usr/local/sbin/xq-proxyctl：已是本目录的版本', out)
        (backup,) = box.backups()
        self.assertEqual([item['name'] for item in box.manifest(backup)['files']], [SERVICE, BOOT])
        self.assertEqual(box.host.reloads, 1)

    def test_metadata_is_normalised_and_content_compared_separately(self):
        box = self.box(sources=LAYOUTS['2026-11-14'])
        box.path(U.CONTROLLER).chmod(0o700)
        box.system.owners[str(U.UNIT_DIR / BOOT)] = (0, 4)
        box.path(USER_FILE).chmod(0o664)               # group-writable by the user's own group is fine
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count('重装'), 3, out)
        self.assertIn('systemd：xq-proxy-boot.service 内容不变、只改权限或属主，写入后仍执行 systemctl daemon-reload', out)
        out = self.install(box)
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_1114, 0o755, 0, 0))
        self.assertEqual(box.installed(U.UNIT_DIR / BOOT), (BOOT_OLD, 0o644, 0, 0))
        self.assertEqual(box.installed(USER_FILE), (BASH_OLD, 0o644, 1000, 1000))
        self.assertEqual(box.host.reloads, 1, 'the boot unit was written again: systemd goes by the mtime, not bytes')
        self.assertEqual(box.host.verified, [], 'the same bytes: nothing new for systemd-analyze verify')
        self.assertFalse(any(box.host.stale(unit) for unit in U.UNITS))
        (backup,) = box.backups()
        self.assertEqual([(item['name'], item['mode'], item['uid'], item['gid'], item['release'])
                          for item in box.manifest(backup)['files']],
                         [('xq-proxyctl', '0700', 0, 0, '2026-11-14'), (BOOT, '0644', 0, 4, '2026-11-14、2026-11-15'),
                          ('proxy.bash', '0664', 1000, 1000, '2026-11-14、2026-11-15')])
        unreleased = self.box(sources={**LAYOUTS['2026-11-14'], 'xq-proxyctl': CTL_NEW})
        unreleased.put(U.CONTROLLER, CTL_NEW, 0o700)
        self.install(unreleased)
        (backup,) = unreleased.backups()
        self.assertEqual(unreleased.manifest(backup)['files'][0]['release'], '本目录版本')

    def test_a_core_unit_written_again_for_its_mode_or_owner_alone_is_reloaded(self):
        """systemd 255 sets NeedDaemonReload by a unit file's mtime, not its bytes. The core unit written again
        with the same content and another mode or owner is stale until systemd reads it again, and verify(),
        like the new controller's ON, refuses a stale core unit: it is reloaded, though not verified again."""
        for label, apply in (('mode', lambda box: box.path(U.UNIT_DIR / SERVICE).chmod(0o600)),
                             ('group', lambda box: box.system.owners.__setitem__(str(U.UNIT_DIR / SERVICE), (0, 4)))):
            with self.subTest(label):
                box = self.box(sources=LAYOUTS['2026-11-14'])          # every file's content is this directory's
                apply(box)
                found = box.installed(U.UNIT_DIR / SERVICE)
                out = self.install(box)
                self.assertIn('重装  /etc/systemd/system/xq-proxy.service：内容已是本目录版本', out)
                self.assertIn('systemd：xq-proxy.service 内容不变、只改权限或属主，写入后仍执行 systemctl daemon-reload', out)
                self.assertEqual(box.installed(U.UNIT_DIR / SERVICE), (SERVICE_OLD, 0o644, 0, 0))
                self.assertEqual((box.host.reloads, box.host.verified), (1, []))
                self.assertEqual([args for args in box.host.calls if not read_only(args)],
                                 [['systemctl', 'daemon-reload'], LOADED_SHOW, [str(U.CONTROLLER), 'status']])
                self.assertIn('已核对：systemd 已加载新单元', out)
                self.assertIn('已核对：systemd 加载的 xq-proxy.service 给代理核心所需的能力，并以 root 执行 prepare 和 attach', out)
                self.assertIn('; daemon-reload', box.system.events[-1])
                (backup,) = box.backups()
                self.assertEqual(box.manifest(backup)['units_changed'], [])
                code, out = box.main('--rollback', f'/var/backups/{backup.name}')      # its way back is reloaded too
                self.assertEqual(code, 0, out)
                self.assertEqual(box.installed(U.UNIT_DIR / SERVICE), found)
                self.assertEqual(box.host.reloads, 2)
                self.assertFalse(box.host.stale(SERVICE))

    def test_proxy_bash_belongs_to_the_account(self):
        box = self.box(sources={**NEW, 'proxy.bash': BASH_NEW}, state=None)
        self.install(box)
        self.assertEqual(box.installed(USER_FILE), (BASH_NEW, 0o644, 1000, 1000))
        self.assertIn((USER_FILE, 1000, 1000), box.system.chowns)
        self.assertTrue(all(uid == 0 for path, uid, _ in box.system.chowns if path != USER_FILE))
        (backup,) = box.backups()
        manifest = box.manifest(backup)
        self.assertIsNone(manifest['state'])
        proxy = [item for item in manifest['files'] if item['name'] == 'proxy.bash'][0]
        self.assertEqual((proxy['path'], proxy['uid'], proxy['gid'], proxy['mode']), (USER_FILE, 1000, 1000, '0644'))
        self.assertEqual(box.owner(U.BACKUPS / backup.name / 'proxy.bash'), (0, 0))
        self.assertEqual(stat.S_IMODE((backup / 'proxy.bash').stat().st_mode), 0o600)

    def test_the_next_steps_start_in_a_new_shell_when_proxy_bash_has_new_content(self):
        """A shell keeps the xq_proxy* functions of the proxy.bash it read when it started: when the upgrade (or the
        interrupted one it completes) gives proxy.bash new content, a new shell or source ~/.bashrc comes before the
        steps that use them. While ON, only public destinations go through the TUN."""
        lead = '下一步请在自己的终端执行（开启后 WSL 发往公网的流量经过 TUN，私网地址直连；依赖本机网络的会话会受影响）：\n'
        renewed = (lead + '  1. 新开一个 Bash 终端，或在本终端执行 source ~/.bashrc\n'
                   '     proxy.bash 已更新，之前打开的终端里仍是旧版 xq_proxy* 函数；下面几步要用新版\n  2. xq_proxyon\n')
        box = self.box(sources=NEW_ALL)
        out = self.install(box)
        self.assertIn(renewed, out)
        self.assertEqual(self.steps(out)[0], 'source ~/.bashrc')
        self.assertEqual(self.steps(out)[1:], self.ACCEPTANCE)
        box = self.box(sources=NEW_ALL)
        self.interrupted(box, (str(U.CONTROLLER), 'status'))
        out = self.install(box)
        self.assertIn('补做上次中断的升级的验证', out)
        self.assertIn(renewed, out)
        for label, apply in (('the controller alone', lambda box: None),
                             ('proxy.bash for its mode alone', lambda box: box.path(USER_FILE).chmod(0o664))):
            with self.subTest(label):
                box = self.box(sources=NEW)
                apply(box)
                out = self.install(box)
                self.assertIn(lead + '  1. xq_proxyon\n', out)
                self.assertEqual(self.steps(out), self.ACCEPTANCE)
                self.assertNotIn('source ~/.bashrc', out)

    # The acceptance steps after an upgrade, in their order, each by what it runs: the restart comes
    # while ON, so that boot-off has an ON to reset; ON again from what it left, and OFF last.
    ACCEPTANCE = ['xq_proxyon', 'xq_proxystatus', 'MainPID', 'wsl --terminate', 'xq_proxyon, xq_proxystatus',
                  'xq_proxyoff, xq_proxystatus']

    def steps(self, out):
        """The numbered steps that --install printed, numbered from 1 without a gap, each by what it runs."""
        found = re.findall(r'^  (\d+)\. (.*)$', out.split('下一步请在自己的终端执行', 1)[1], re.M)
        self.assertEqual([int(number) for number, _ in found], list(range(1, len(found) + 1)), out)
        named = []
        for _, text in found:
            if 'source ~/.bashrc' in text:
                named.append('source ~/.bashrc')
            elif 'MainPID' in text:
                named.append('MainPID')
            elif 'wsl --terminate' in text:
                named.append('wsl --terminate')
            else:
                named.append(', '.join(re.findall(r'xq_proxy(?:on|off|status)', text)))
        return named

    def test_the_restart_comes_while_on_and_its_boot_off_is_checked_before_any_on(self):
        """Restarted from OFF, boot-off has nothing to reset and still records the same 'boot-off completed': the
        restart is asked for while ON, before any OFF, and what it is to show (OFF, the new controller's boot-off in
        this boot's journal) is checked before the next ON. wsl --shutdown, which cold-boots the VM, is named too."""
        box = self.box(sources=NEW)
        out = self.install(box)
        tail = out.split('下一步请在自己的终端执行', 1)[1]
        restart = tail.index('  4. 保持 ON（不要先 xq_proxyoff），在 Windows PowerShell 执行 wsl --terminate <发行版名>')
        self.assertNotIn('xq_proxyoff，然后', tail[:restart], 'no OFF before the restart')
        self.assertIn('wsl --shutdown 关闭所有发行版并冷启动 WSL 虚拟机', tail[restart:].splitlines()[0])
        journal = tail.index(f'sudo journalctl -b -t xq-proxyctl --no-pager 中应有一条'
                             f'“boot-off completed: … controller {sha(CTL_NEW)[:12]}”')
        self.assertLess(restart, journal)
        self.assertLess(journal, tail.index('  5. xq_proxyon，然后 xq_proxystatus'))
        self.assertLess(tail.index('  5. xq_proxyon'), tail.index('  6. xq_proxyoff，然后 xq_proxystatus'))
        self.assertIn('重新进入后先不要 ON', tail[restart:journal])
        self.assertIn('xq_proxystatus 应为 OFF', tail[restart:journal])
        (backup,) = box.backups()
        self.assertLess(tail.index('  6. xq_proxyoff'),
                        tail.index(f'回到升级前的版本（同样须先 OFF）：sudo python3 -I {U.SCRIPT} --rollback '
                                   f'/var/backups/{backup.name}'))


class RollbackTests(Rehearsal):
    def upgraded(self, **options):
        box = self.box(**options)
        self.install(box)
        (backup,) = box.backups()
        return box, f'/var/backups/{backup.name}', backup

    def test_rollback_puts_the_backup_back(self):
        box, logical, backup = self.upgraded(layout='2026-11-14', sources=NEW_ALL)
        state = box.path(U.STATEFILE).read_bytes()
        box.put(U.STATEFILE, json.dumps({**STATE, 'activated_at': 1.0}).encode(), 0o600)
        calls = len(box.host.calls)
        code, out = box.main('--rollback', logical)
        self.assertEqual(code, 0, out)
        for logical_path, name in ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE),
                                   (U.UNIT_DIR / BOOT, BOOT), (USER_FILE, 'proxy.bash')):
            owner = (1000, 1000) if name == 'proxy.bash' else (0, 0)
            mode = 0o755 if name == 'xq-proxyctl' else 0o644
            self.assertEqual(box.installed(logical_path), (LAYOUTS['2026-11-14'][name], mode, *owner))
        self.assertNotEqual(box.path(U.STATEFILE).read_bytes(), state, 'state.json is left as it is')
        self.assertEqual(box.host.reloads, 2)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        self.assertIn([str(U.CONTROLLER), 'status'], box.host.calls[calls:])
        manifest = box.manifest(backup)
        self.assertEqual(manifest['result'], 'rolled-back')
        self.assertIn('rolled_back', manifest)
        self.assertIn('回滚完成', out)
        self.assertIn('rollback from', box.system.events[-1])
        code, out = box.main('--rollback', logical)
        self.assertEqual(code, 0, out)
        self.assertIn('已是备份中的版本，无需回滚', out)
        with contextlib.chdir('/var/backups' if os.path.isdir('/var/backups') else '/'):
            code, out = box.main('--rollback', backup.name)
        self.assertEqual(code, 0 if os.path.isdir('/var/backups') else 1, out)

    def test_rollback_puts_back_the_owner_and_mode_that_install_accepted(self):
        """DEPLOY-1: root:adm on a unit, chris:users on proxy.bash: accepted by --install, so put back by --rollback."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        box.system.owners[str(U.UNIT_DIR / BOOT)] = (0, 4)
        box.system.owners[USER_FILE] = (1000, 100)
        box.path(U.CONTROLLER).chmod(0o700)
        box.path(USER_FILE).chmod(0o640)
        self.install(box)
        (backup,) = box.backups()
        self.assertEqual([(item['name'], item['mode'], item['uid'], item['gid']) for item in box.manifest(backup)['files']],
                         [('xq-proxyctl', '0700', 0, 0), (SERVICE, '0644', 0, 0), (BOOT, '0644', 0, 4),
                          ('proxy.bash', '0640', 1000, 100)])
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_1114, 0o700, 0, 0))
        self.assertEqual(box.installed(U.UNIT_DIR / BOOT), (BOOT_OLD, 0o644, 0, 4))
        self.assertEqual(box.installed(USER_FILE), (BASH_OLD, 0o640, 1000, 100))
        self.assertEqual(box.manifest(backup)['result'], 'rolled-back')

    def test_what_install_accepts_is_exactly_what_rollback_puts_back(self):
        """DEPLOY-1: one rule for both ends, over modes and owners of a root file and of proxy.bash."""
        modes = (0o644, 0o640, 0o600, 0o664, 0o646, 0o4644, 0o2644, 0o1644)
        for logical, owners in ((U.UNIT_DIR / BOOT, ((0, 0), (0, 4), (1000, 1000))),
                                (USER_FILE, ((1000, 1000), (1000, 100), (0, 0)))):
            for mode in modes:
                for ids in owners:
                    with self.subTest(f'{logical} {mode:04o} {ids}'):
                        box = self.box(layout='2026-11-14', sources=NEW_ALL)
                        box.system.owners[str(logical)] = ids
                        box.path(logical).chmod(mode)
                        code, out = box.main('--install')
                        if code:
                            self.assertEqual(box.backups(), [], out)       # refused by --check: nothing to put back
                            continue
                        (backup,) = box.backups()
                        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
                        self.assertEqual(code, 0, out)
                        self.assertEqual(box.installed(logical)[1:], (mode, *ids))

    def test_rollback_says_which_controller_removes_the_zones_leftovers(self):
        """DEPLOY-2: after an upgrade, the installed controller's OFF removes them."""
        box, logical, backup = self.upgraded()
        box.host.zone = [LATE_ANSWER]
        before = box.snapshot()
        code, out = box.main('--rollback', logical)
        self.assertEqual(code, 1, out)
        self.assertEqual(box.snapshot(), before)
        self.assertIn('conntrack zone 20262 仍有 1 条本功能留下、但没有 DNS 标记的连接', out)
        self.assertIn('OFF 状态仍有本功能的残留：先执行 sudo /usr/local/sbin/xq-proxyctl off 清理', out)
        self.assertNotIn('删不掉', out)
        box.host.zone = [FOREIGN]
        code, out = box.main('--rollback', logical)
        self.assertEqual(code, 1, out)
        self.assertNotIn('xq-proxyctl off 清理', out)
        self.assertIn('不属于本功能的连接，任何版本的 xq-proxyctl off 都不会删', out)
        # A backup of the units alone: the controller in place is still this directory's.
        box.host.zone = []
        box.write_sources(NEW_UNITS)
        self.install(box)
        (units,) = [path for path in box.backups() if path != backup]
        self.assertEqual([item['name'] for item in box.manifest(units)['files']], [SERVICE, BOOT])
        box.host.zone = [LATE_ANSWER]
        code, out = box.main('--rollback', f'/var/backups/{units.name}')
        self.assertEqual(code, 1, out)
        self.assertIn('OFF 状态仍有本功能的残留：先执行 sudo /usr/local/sbin/xq-proxyctl off 清理', out)
        self.assertNotIn('删不掉', out)

    def test_rollback_is_kept_back_by_the_new_revisions_own_rules_alone(self):
        """A rule only the 2026-11-28 revision adds, in its shape, is residue of its ON: its OFF removes it, the
        revision rolled back to would not. Someone else's rule at that priority is in the way of nothing a
        rollback puts back."""
        box, logical, backup = self.upgraded(sources=NEW_UNITS)
        own = ADDED_RULES['-4'][2]
        box.host.rules['-4'].append(own)
        before = box.snapshot()
        code, out = box.main('--rollback', logical)
        self.assertEqual(code, 1, out)
        self.assertEqual(box.snapshot(), before)
        self.assertIn('仍有 IPv4 策略路由规则 18390', out)
        self.assertIn('OFF 状态仍有本功能的残留：先执行 sudo /usr/local/sbin/xq-proxyctl off 清理', out)
        box.host.rules['-4'].remove(own)
        box.host.rules['-4'].append({k: v for k, v in own.items() if k != 'iif'})
        box.host.rules['-6'].append({'priority': 18391, 'src': 'all', 'fwmark': '0x1', 'table': '100'})
        code, out = box.main('--rollback', logical)
        self.assertEqual(code, 0, out)
        self.assertIn('回滚完成', out)
        self.assertEqual(box.installed(U.UNIT_DIR / SERVICE)[0], SERVICE_OLD)

    def test_rollback_refusals_change_nothing(self):
        def tamper_copy(box, backup):
            (backup / 'xq-proxyctl').write_bytes(b'#!/bin/sh\necho owned\n')

        def redirect(box, backup):
            manifest = box.manifest(backup)
            manifest['files'][0]['path'] = '/etc/passwd'
            (backup / U.MANIFEST).write_text(json.dumps(manifest))

        def foreign_format(box, backup):
            manifest = box.manifest(backup)
            manifest['format'] = 'something-else/1'
            (backup / U.MANIFEST).write_text(json.dumps(manifest))

        def loose_mode(box, backup):
            manifest = box.manifest(backup)
            manifest['files'][0]['mode'] = '4755'
            (backup / U.MANIFEST).write_text(json.dumps(manifest))

        def edited_since(box, backup):
            path = box.path(U.CONTROLLER)
            path.write_bytes(path.read_bytes() + b'# edited after the upgrade\n')

        def account_changed(box, backup):
            box.system.accounts['chris'] = SimpleNamespace(**{**vars(USER), 'pw_uid': 1001})

        def owner_value(key, value):
            """X4: an owner fchown() cannot take, or would read as "leave it" (-1): refused, not a traceback."""
            def apply(box, backup):
                manifest = box.manifest(backup)
                manifest['files'][0][key] = value
                (backup / U.MANIFEST).write_text(json.dumps(manifest))
            return apply

        cases = {
            'uid a float': (owner_value('uid', 0.0), '备份清单中 xq-proxyctl 的权限或属主不合理；拒绝'),
            'gid a float': (owner_value('gid', 0.0), '备份清单中 xq-proxyctl 的权限或属主不合理；拒绝'),
            'gid a bool': (owner_value('gid', False), '备份清单中 xq-proxyctl 的权限或属主不合理；拒绝'),
            'gid negative': (owner_value('gid', -1), '备份清单中 xq-proxyctl 的权限或属主不合理；拒绝'),
            'gid a string': (owner_value('gid', '0'), '备份清单中 xq-proxyctl 的权限或属主不合理；拒绝'),
            'gid null': (owner_value('gid', None), '备份清单中 xq-proxyctl 的权限或属主不合理；拒绝'),
            'switched on': (lambda box, backup: box.host.switch_on(), '代理当前为 ON'),
            'residue': (lambda box, backup: setattr(box.host, 'guard', True), 'OFF 状态仍有本功能的残留'),
            'copy tampered': (tamper_copy, '与清单的 sha256 不一致'),
            'path redirected': (redirect, '不是 /usr/local/sbin/xq-proxyctl'),
            'not this tool': (foreign_format, '不是本工具的备份清单'),
            'setuid mode': (loose_mode, '权限或属主不合理'),
            'edited after the upgrade': (edited_since, '在升级之后又被改动'),
            'account changed': (account_changed, '与备份时不同'),
        }
        for label, (apply, expected) in cases.items():
            with self.subTest(label):
                box, logical, backup = self.upgraded(sources=NEW_UNITS)
                apply(box, backup)
                box.host.calls.clear()
                before = box.snapshot()
                code, out = box.main('--rollback', logical)
                self.assertEqual(code, 1, out)
                self.assertIn(expected, out)
                self.assertEqual(box.snapshot(), before)
                self.assertTrue(all(read_only(args) for args in box.host.calls), box.host.calls)
        box, logical, backup = self.upgraded()
        for elsewhere in ('/tmp/xq-proxy-before-upgrade-20261127T000000Z-00000000',
                          '/var/backups/apt.extended_states.0', '/var/backups/../backups/x'):
            code, out = box.main('--rollback', elsewhere)
            self.assertEqual(code, 1, out)
            self.assertIn('不是本工具在 /var/backups 下建立的备份目录', out)

    # What a rollback of an upgrade from the 2026-11-14 layout to NEW_ALL puts back, in the order of the backup's
    # manifest: the order --rollback writes the files in.
    RESTORED = ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE), (U.UNIT_DIR / BOOT, BOOT),
                (Path(USER_FILE), 'proxy.bash'))
    SIGNALS = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)

    def assert_rolled_back(self, box, backup):
        for logical, name in self.RESTORED:
            self.assertEqual(box.installed(logical)[0], LAYOUTS['2026-11-14'][name], logical)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        self.assertFalse(any(box.host.stale(unit) for unit in U.UNITS))
        self.assertEqual(box.manifest(backup)['result'], 'rolled-back')

    def ended_by_default(self):
        """Each of the signals as its default action would take it, here as Died (never KeyboardInterrupt,
        which would end the whole test run); the handlers are put back after the test."""
        def ended(signum, frame):
            raise Died(f'{signal.Signals(signum).name}: the default action ends the process here')
        for number in self.SIGNALS:
            self.addCleanup(signal.signal, number, signal.signal(number, ended))
        return ended

    def test_a_signal_while_the_rollback_puts_files_back_does_not_stop_it(self):
        """Ctrl-C, a closed terminal (SIGHUP) or SIGTERM before each file in turn is put back, and again during the
        daemon-reload: ignored, not merely caught (the commands the restore runs inherit that), as by --install's
        restore. The rollback completes and its log has all of it; the caller's handlers are back afterwards."""
        ended = self.ended_by_default()
        for number in self.SIGNALS:
            for target, _ in self.RESTORED:
                with self.subTest(signal=signal.Signals(number).name, before=str(target)):
                    box, logical, backup = self.upgraded(layout='2026-11-14', sources=NEW_ALL)
                    real, seen = U.write_file, []

                    def write_file(system, path, data, *rest, target=target, number=number, **options):
                        if Path(path) == target and not seen:
                            seen.extend(signal.getsignal(each) for each in self.SIGNALS)
                            os.kill(os.getpid(), number)
                        return real(system, path, data, *rest, **options)

                    box.host.hooks[('systemctl', 'daemon-reload')] = lambda number=number: os.kill(os.getpid(), number)
                    with mock.patch.object(U, 'write_file', write_file):
                        try:
                            code, out = box.main('--rollback', logical)
                        except (Died, KeyboardInterrupt) as exc:
                            self.fail(f'a signal stopped the rollback: {exc!r}')
                    self.assertEqual(code, 0, out)
                    self.assertEqual(seen, [signal.SIG_IGN] * 3)
                    self.assert_rolled_back(box, backup)
                    self.assertEqual(box.host.reloads, 2)
                    self.assertIn('回滚完成：代理保持 OFF', out)
                    self.assertIn('回滚完成：代理保持 OFF', (backup / 'upgrade.log').read_text())
                    self.assertTrue(all(signal.getsignal(each) is ended for each in self.SIGNALS),
                                    'the handlers of the caller are back afterwards')

    def test_a_signal_while_the_rollback_checks_changes_nothing(self):
        """Until the first change a signal stops the rollback as a refusal does: nothing put back, the manifest as
        it was, and the command that runs it again."""
        ended = self.ended_by_default()
        for number in self.SIGNALS:
            name = signal.Signals(number).name
            for where in (('nft', '-j', 'list', 'tables'), (U.CONNTRACK, '-L', '-f', 'ipv4', '--zone', str(U.DNS_ZONE))):
                with self.subTest(signal=name, during=' '.join(where)):
                    box, logical, backup = self.upgraded(layout='2026-11-14', sources=NEW_ALL)
                    box.host.calls.clear()
                    before = box.snapshot()
                    box.host.hooks[where] = lambda number=number: os.kill(os.getpid(), number)
                    try:
                        code, out = box.main('--rollback', logical)
                    except (Died, KeyboardInterrupt) as exc:
                        self.fail(f'the signal was not handled: {exc!r}')
                    self.assertEqual(code, 1, out)
                    said = 'KeyboardInterrupt' if number == signal.SIGINT else f'收到 {name}'
                    self.assertIn(f'回滚中断：{said}。还没有放回任何文件（未改动任何东西）；需要时重新执行：'
                                  f'sudo python3 -I {U.SCRIPT} --rollback {logical}', out)
                    self.assertEqual(box.snapshot(), before)
                    self.assertTrue(all(read_only(args) for args in box.host.calls), box.host.calls)
                    self.assertEqual(box.manifest(backup)['result'], 'installed')
                    self.assertTrue(all(signal.getsignal(each) is ended for each in self.SIGNALS))

    def test_a_rollback_ended_outright_is_named_and_finished_by_the_next(self):
        """SIGKILL or the machine stopping, which no handler sees: before each file in turn, during the
        daemon-reload, during the check of the controller put back. The manifest says rolling-back from before the
        first write, and each file is either the backup's or still the upgrade's. --check and --install name the
        backup and replace nothing over the mixture; the next --rollback of it says that it finishes the interrupted
        one, puts back the rest (reloading a stale systemd) and records the result."""
        places = ([('write', logical) for logical, _ in self.RESTORED]
                  + [('command', ('systemctl', 'daemon-reload')), ('command', (str(U.CONTROLLER), 'status'))])
        for position, (kind, where) in enumerate(places):
            with self.subTest(f'{kind} {where}'):
                box, logical, backup = self.upgraded(layout='2026-11-14', sources=NEW_ALL)
                real = U.write_file

                def write_file(system, path, data, *rest, kind=kind, where=where, **options):
                    if kind == 'write' and Path(path) == where:
                        raise Died(f'ended before {path} was put back')
                    return real(system, path, data, *rest, **options)

                def end(where=where):
                    raise Died(f'ended during {where}')

                if kind == 'command':
                    box.host.hooks[where] = end
                with mock.patch.object(U, 'write_file', write_file), self.assertRaises(Died):
                    box.main('--rollback', logical)
                box.host.hooks.clear()
                manifest = box.manifest(backup)
                self.assertEqual(manifest['result'], 'rolling-back')
                started = manifest['rollback_started']
                restored = min(position, len(self.RESTORED))         # the files put back before the end
                for index, (path, name) in enumerate(self.RESTORED):
                    self.assertEqual(box.installed(path)[0],
                                     (LAYOUTS['2026-11-14'] if index < restored else NEW_ALL)[name], path)
                self.assertIn('已恢复' if restored else '恢复', (backup / 'upgrade.log').read_text())
                before = box.snapshot()
                for action in ('--check', '--install'):
                    code, out = box.main(action)
                    self.assertIn(f'未完成的回滚：/var/backups/{backup.name}（{started} 开始，清单结果仍是 rolling-back', out)
                    # Even when nothing was put back and every file is this directory's still: the record is
                    # finished first, whether or not any file is to be replaced.
                    self.assertEqual(code, 1, out)
                    self.assertIn('不能升级（未改动任何东西）：', out)
                    self.assertIn(f'/var/backups/{backup.name} 的回滚（{started} 开始）没有完成', out)
                    self.assertIn(f'先补完回滚：sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}', out)
                    self.assertNotIn('已是本目录的版本，无需升级', out)
                    self.assertEqual(box.snapshot(), before, action)
                code, out = box.main('--rollback', logical)
                self.assertEqual(code, 0, out)
                self.assertIn(f'上次回滚（{started} 开始）没有记下结果，可能只放回了一部分文件', out)
                self.assertIn('回滚完成：代理保持 OFF', out)
                self.assert_rolled_back(box, backup)
                self.assertIn('finished an interrupted rollback', box.system.events[-1])
                code, out = box.main('--check')
                self.assertNotIn('未完成的回滚', out)

    def test_output_that_can_no_longer_be_shown_stops_no_rollback(self):
        """| head, or a terminal gone, from the plan of the rollback on: it completes; the log has it all."""
        box, logical, backup = self.upgraded(layout='2026-11-14', sources=NEW_ALL)
        screen, errors = Unshown('  恢复  '), io.StringIO()
        with contextlib.redirect_stdout(screen), contextlib.redirect_stderr(errors):
            code = U.main(['--rollback', logical, '--root', str(box.root), '--user', 'chris'], system=box.system)
        self.assertTrue(screen.broken)
        self.assertEqual(errors.getvalue(), '')
        self.assertEqual(code, 0)
        self.assert_rolled_back(box, backup)
        log = (backup / 'upgrade.log').read_text()
        self.assertNotIn('回滚完成', screen.getvalue())
        for line in ('  恢复  /usr/local/sbin/xq-proxyctl', '已恢复 /usr/local/sbin/xq-proxyctl', '已执行 systemctl daemon-reload',
                     '回滚完成：代理保持 OFF'):
            self.assertIn(line, log)


class HostTests(unittest.TestCase):
    """host_issues() of the real System, with /proc and the kernel release given: T3."""

    def proc(self, *, comm='systemd\n', same=True, readable=True):
        root = Path(tempfile.mkdtemp(prefix='xq-upgrade-proc-'))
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
        return root

    def issues(self, proc, release='6.18.58.1-microsoft-standard-WSL2'):
        system = U.System(proc=proc)
        system.kernel_release = lambda: release
        return system.host_issues()

    def test_the_host_namespace_is_told_by_device_and_inode(self):
        self.assertEqual(self.issues(self.proc()), [])
        self.assertEqual(self.issues(self.proc(same=False)),
                         ['当前不在宿主（PID 1）的网络命名空间中：这里看到的开关、规则和路由不代表宿主；拒绝'])
        (issue,) = self.issues(self.proc(readable=False))
        self.assertRegex(issue, r'^无法核对 PID 1 和网络命名空间：\[Errno 2\]')

    def test_wsl2_and_systemd_are_required(self):
        self.assertEqual(self.issues(self.proc(comm='init\n')), ['PID 1 不是 systemd；本方案的单元需要 WSL 的 systemd'])
        self.assertEqual(self.issues(self.proc(), release='6.8.0-49-generic'),
                         ['本工具只用于 WSL2 上的本方案（当前内核 6.8.0-49-generic）'])

    def test_the_root_option_compares_nothing(self):
        system = U.System(root=tempfile.gettempdir(), proc=self.proc(same=False))
        self.assertEqual(system.host_issues(), [])

    def test_real_kernel_tests_require_explicit_opt_in_and_a_separate_namespace(self):
        module = sys.modules[__name__]
        suite = unittest.TestLoader().loadTestsFromModule(module)
        self.assertFalse(any(isinstance(test, FreshNamespaceTests) for group in suite for test in group))
        with mock.patch.object(module, 'sh') as command:
            with self.assertRaises(unittest.SkipTest):
                FreshNamespaceTests.setUpClass()
            with (mock.patch.object(FreshNamespaceTests, 'requested', True),
                  mock.patch.object(os, 'geteuid', return_value=0),
                  mock.patch.object(os.path, 'samefile', return_value=True)):
                with self.assertRaisesRegex(SystemExit, '宿主'):
                    FreshNamespaceTests.setUpClass()
            command.assert_not_called()


class CommandLineTests(Rehearsal):
    @unittest.skipIf(os.geteuid() == 0, 'needs an ordinary account')
    def test_ordinary_account_without_root_option_gets_a_clear_message(self):
        for action in (['--check'], ['--list'], ['--install'], ['--rollback', '/var/backups/x']):
            result = subprocess.run([sys.executable, '-I', '-B', str(UPGRADE), *action], capture_output=True,
                                    text=True, timeout=60, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('需要 root', result.stderr)
            self.assertIn('sudo python3 -I', result.stderr)
            self.assertNotIn('Traceback', result.stderr)
            self.assertEqual(result.stdout, '')

    def test_root_option_without_an_injected_runner_executes_nothing(self):
        box = self.box()
        system = U.System(box.root, source=box.source)
        with mock.patch.object(U.subprocess, 'run', side_effect=AssertionError('a command was executed')):
            with self.assertRaisesRegex(RuntimeError, '--root 只用于离线测试'):
                system.run(['nft', '-j', 'list', 'tables'])
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = U.main(['--install', '--root', str(box.root), '--user', 'chris'], system=system)
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn('--root 只用于离线测试', out.getvalue())
        self.assertEqual(box.backups(), [])

    def test_a_reader_gone_from_stdout_changes_neither_the_exit_status_nor_stderr(self):
        """DEPLOY-3, in a real process: | head that has exited. Every write to stdout then fails with EPIPE,
        and so would the interpreter's flush at exit (status 120, "Exception ignored" on stderr) unless
        shown() has put /dev/null on the descriptor. A StringIO has no descriptor; a pipe has one."""
        root = Path(tempfile.mkdtemp(prefix='xq-upgrade-pipe-root-'))      # empty: nothing is installed there
        self.addCleanup(shutil.rmtree, root, True)
        command = [sys.executable, '-I', '-B', '-c', PIPE_CHILD, str(UPGRADE), str(root),
                   pwd.getpwuid(os.getuid()).pw_name]
        env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        shown = subprocess.run(command, capture_output=True, text=True, timeout=120, env=env)
        self.assertIn('不能升级（未改动任何东西）', shown.stdout)
        self.assertEqual(shown.stderr, '')
        read, write = os.pipe()
        os.close(read)
        try:
            lost = subprocess.run(command, stdout=write, stderr=subprocess.PIPE, text=True, timeout=120, env=env)
        finally:
            os.close(write)
        self.assertEqual(lost.returncode, shown.returncode, lost.stderr)
        self.assertEqual(lost.stderr, '')
        self.assertEqual(os.listdir(root), [], '--check wrote nothing')

    def test_exactly_one_action_is_required(self):
        for argv in ([], ['--check', '--install'], ['--list', '--check']):
            with self.subTest(argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    U.main(argv, system=self.box().system)

    def test_list_classifies_upgrade_and_first_install_backups_read_only(self):
        box = self.box(sources=NEW_ALL)
        # 1. Create a first-install backup directory as install.py writes it.
        inst_dir = U.BACKUPS / 'xq-proxy-before-install-79bcbd0c'
        box.path(inst_dir).mkdir(mode=0o700)
        box.path(inst_dir).chmod(0o700)
        box.put(inst_dir / 'bashrc', b'# original bashrc\n', 0o600)
        inst_record = {
            'user': 'chris', 'home': USER.pw_dir, 'bashrc_existed': True, 'bashrc_mode': 0o644,
            'created_files': [str(U.CONTROLLER)], 'created_directories': [], 'created_user': True,
            'boot_unit_enabled': True, 'bashrc_updated': True,
            'source_sha256': {name: sha(data) for name, data in LAYOUTS['2026-11-14'].items()},
        }
        box.put(inst_dir / 'installation.json', (json.dumps(inst_record) + '\n').encode(), 0o600)
        # 2. Perform an upgrade, roll it back, then perform another upgrade so we have rolled-back + installed.
        self.install(box)
        (first_b,) = [p for p in box.backups() if p.name.startswith(U.BACKUP_PREFIX)]
        self.assertEqual(box.main('--rollback', f'/var/backups/{first_b.name}')[0], 0)
        self.install(box)
        _, second_b = [p for p in box.backups() if p.name.startswith(U.BACKUP_PREFIX)]
        # --list works even while proxy is ON, without --user, and with no runner on a bare System(root)
        box.host.switch_on()
        box.system.events.clear()
        before = box.snapshot()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = U.main(['--list', '--root', str(box.root)], system=box.system)
        out = buf.getvalue()
        self.assertEqual(code, 0, out)
        self.assertEqual(box.snapshot(), before)
        self.assertEqual(box.system.events, [])
        # Also verify bare System(root, source) with no command runner at all (mocking pwd.getpwnam, root_ids & owner).
        bare_system = U.System(box.root, source=box.source)
        bare_buf = io.StringIO()
        with mock.patch.object(U.pwd, 'getpwnam', side_effect=lambda n: box.system.account(n)), \
                mock.patch.object(bare_system, 'root_ids', return_value=(0, 0)), \
                mock.patch.object(bare_system, 'owner', side_effect=box.system.owner), \
                mock.patch.object(U.subprocess, 'run', side_effect=AssertionError('command executed')), \
                contextlib.redirect_stdout(bare_buf), contextlib.redirect_stderr(bare_buf):
            bare_code = U.main(['--list', '--root', str(box.root)], system=bare_system)
        self.assertEqual(bare_code, 0, bare_buf.getvalue())
        self.assertIn(first_b.name, out)
        self.assertIn('rolled-back', out)
        self.assertIn(second_b.name, out)
        self.assertIn('installed', out)
        self.assertIn('2026-11-14', out)
        self.assertIn('文件：', out)
        self.assertIn('xq-proxy-before-install-79bcbd0c', out)
        self.assertIn('不可作为', out)
        # Symlink in system.source is never followed by backup_revision_label.
        secret_target = box.tmp / 'outside-secret'
        secret_target.write_bytes(b'secret\n')
        orig_ctl = box.source / 'xq-proxyctl'
        saved_ctl_bytes = orig_ctl.read_bytes()
        orig_ctl.unlink()
        orig_ctl.symlink_to(secret_target)
        self.assertNotIn('本目录版本', U.backup_revision_label('xq-proxyctl', sha(b'secret\n'), box.system))
        orig_ctl.unlink()
        orig_ctl.write_bytes(saved_ctl_bytes)
        # Corrupted manifest/copy, malformed JSON field types, untrusted permissions, or unknown xq-proxy-* entry
        # all report 无法核验 on that exact entry and exit 1 without throwing TypeError.
        type_b = U.BACKUPS / 'xq-proxy-before-upgrade-20261205T000001Z-bad0cafe'
        box.path(type_b).mkdir(mode=0o700)
        box.path(type_b).chmod(0o700)
        bad_manifest = json.loads(box.path(U.BACKUPS / second_b.name / 'manifest.json').read_text())
        for item in bad_manifest['files']:
            box.put(type_b / item['name'], box.path(U.BACKUPS / second_b.name / item['name']).read_bytes(), 0o600)
        # World-writable manifest.json (0666) is rejected as untrusted before any other bad backup exists.
        box.put(type_b / 'manifest.json', (json.dumps(bad_manifest) + '\n').encode(), 0o666)
        box.path(type_b / 'manifest.json').chmod(0o666)
        c_perm, o_perm = box.main('--list')
        self.assertEqual(c_perm, 1, o_perm)
        self.assertIn('可被 root 以外的用户写入', o_perm)
        # Malformed field types (list/None in result & installed.sha256)
        for bad_patch in ({'result': ['installed']},
                          {'files': [dict(bad_manifest['files'][0], installed={'sha256': []})]},
                          {'files': [dict(bad_manifest['files'][0], installed={'sha256': None})]}):
            patched = copy.deepcopy(bad_manifest)
            patched.update(bad_patch)
            box.put(type_b / 'manifest.json', (json.dumps(patched) + '\n').encode(), 0o600)
            c_type, o_type = box.main('--list')
            self.assertEqual(c_type, 1, o_type)
            self.assertIn(f'{type_b}\n    结果：无法核验', o_type)
        shutil.rmtree(box.path(type_b))
        bad_b = U.BACKUPS / 'xq-proxy-before-upgrade-20261205T000000Z-deadbeef'
        box.path(bad_b).mkdir(mode=0o700)
        box.path(bad_b).chmod(0o700)
        box.put(bad_b / 'manifest.json', b'{bad', 0o600)
        box.put(U.BACKUPS / 'xq-proxy-stray', b'x', 0o600)
        code_bad, out_bad = box.main('--list')
        self.assertEqual(code_bad, 1, out_bad)
        self.assertIn(f'{bad_b}\n    结果：无法核验', out_bad)
        self.assertIn('xq-proxy-stray', out_bad)
        # Missing /var/backups reports a clean Chinese error without raw traceback.
        shutil.rmtree(box.path(U.BACKUPS))
        c_nobk, o_nobk = box.main('--list')
        self.assertEqual(c_nobk, 1, o_nobk)
        self.assertIn('缺少 /var/backups', o_nobk)



def first_install_backup(box, name, bashrc=b'# original bashrc\n', mode=0o600, drop=(), **fields):
    """A first-install backup as install.py leaves it (by default the record of an install.py from before
    2026-12-09, without "completed"); `fields` replaces fields of the record, `drop` removes some."""
    logical = U.BACKUPS / name
    box.path(logical).mkdir(mode=0o700)
    box.path(logical).chmod(0o700)
    if bashrc is not None:
        box.put(logical / 'bashrc', bashrc, mode)
    record = {'user': 'chris', 'home': USER.pw_dir, 'bashrc_existed': True, 'bashrc_mode': 0o644,
              'created_files': [str(U.CONTROLLER)], 'created_directories': [], 'created_user': True,
              'boot_unit_enabled': True, 'bashrc_updated': True,
              'source_sha256': {name: sha(data) for name, data in LAYOUTS['2026-11-14'].items()}, **fields}
    for key in drop:
        del record[key]
    box.put(logical / 'installation.json', (json.dumps(record) + '\n').encode(), 0o600)
    return logical


class ListTests(Rehearsal):
    """2026-12-09 (item 16): what --list says of each kind of backup, line by line, and its exit code."""

    LEGACY = '（旧版 install.py 的记录没有完成标记，按开机复位单元和 .bashrc 推断）'
    TAIL = '（仅首次安装记录，不可作为 --rollback 目标）'

    def listed(self, box, code=0):
        found, out = box.main('--list')
        self.assertEqual(found, code, out)
        return out

    def test_a_first_install_backup_named_by_mkdtemp_is_listed(self):
        """install.py before 2026-11-28 named it with tempfile.mkdtemp: letters, digits and '_'."""
        for name in ('xq-proxy-before-install-f6uins8t', 'xq-proxy-before-install-k_2x9a0b',
                     'xq-proxy-before-install-79bcbd0c'):
            with self.subTest(name):
                box = self.box()
                logical = first_install_backup(box, name)
                out = self.listed(box)
                self.assertIn('（升级备份 0 个，首次安装备份 1 个）', out)
                self.assertIn(f'  {logical}\n    账号 chris，安装版本 2026-11-14，含原 .bashrc 备份，'
                              f'状态：首次安装完成{self.LEGACY}{self.TAIL}\n', out)
        for name in ('xq-proxy-before-install-F6UINS8T', 'xq-proxy-before-install-f6uins8',
                     'xq-proxy-before-install-f6uins8t9', 'xq-proxy-before-install-f6uin-8t'):
            with self.subTest(name):
                box = self.box()
                logical = first_install_backup(box, name)
                out = self.listed(box, 1)
                self.assertIn(f'  {logical}\n    结果：无法核验 — {logical} 名称不符合首次安装备份格式\n', out)

    def test_an_installation_stopped_at_its_last_check_is_listed_as_unfinished(self):
        """install.py writes completed only after its last check, the core's autostart, which comes after
        the boot unit is enabled; a record without the field is read as before, and says so."""
        unfinished, complete = '首次安装中断（未全部完成）', '首次安装完成'
        for label, fields, drop, status in (
                ('stopped at the autostart check', {'completed': False}, (), unfinished),
                ('complete', {'completed': True}, (), complete),
                ('stopped before the boot unit', {'completed': False, 'boot_unit_enabled': False}, (), unfinished),
                ('legacy, complete', {}, ('completed',), complete + self.LEGACY),
                ('legacy, boot unit not enabled', {'boot_unit_enabled': False}, ('completed',), unfinished + self.LEGACY),
                ('legacy, .bashrc not updated', {'bashrc_updated': False}, ('completed',), unfinished + self.LEGACY)):
            with self.subTest(label):
                box = self.box()
                logical = first_install_backup(box, 'xq-proxy-before-install-0123abcd', drop=drop,
                                               **{'completed': None, **fields})
                out = self.listed(box)
                self.assertIn(f'  {logical}\n    账号 chris，安装版本 2026-11-14，含原 .bashrc 备份，'
                              f'状态：{status}{self.TAIL}\n', out)
        for label, fields in (('complete without the boot unit', {'completed': True, 'boot_unit_enabled': False}),
                              ('complete without .bashrc', {'completed': True, 'bashrc_updated': False}),
                              ('not a boolean', {'completed': 'yes'}),
                              ('null', {'completed': None})):
            with self.subTest(label):
                box = self.box()
                logical = first_install_backup(box, 'xq-proxy-before-install-0123abcd', **fields)
                out = self.listed(box, 1)
                self.assertIn(f'  {logical}\n    结果：无法核验 — installation.json 字段不完整或类型异常\n', out)

    def test_each_anomaly_of_the_bashrc_copy_is_reported_on_its_entry(self):
        for label, options, said in (
                ('missing', {'bashrc': None}, '缺少 bashrc 备份副本'),
                ('not empty although there was none', {'bashrc_existed': False}, 'bashrc_existed 为 false，但 bashrc 副本非空'),
                ('writable by others', {'mode': 0o666}, '/var/backups/xq-proxy-before-install-0123abcd/bashrc '
                                                        '可被 root 以外的用户写入（权限 0666）'),
                ('setuid', {'mode': 0o4600}, '/var/backups/xq-proxy-before-install-0123abcd/bashrc '
                                             '有 setuid、setgid 或 sticky 位（权限 4600）')):
            with self.subTest(label):
                box = self.box()
                logical = first_install_backup(box, 'xq-proxy-before-install-0123abcd', **options)
                first_install_backup(box, 'xq-proxy-before-install-f6uins8t')
                out = self.listed(box, 1)
                self.assertIn(f'  {logical}\n    结果：无法核验 — {said}\n', out)
                self.assertIn('  /var/backups/xq-proxy-before-install-f6uins8t\n    账号 chris', out)
        with self.subTest('a link in place of the copy'):
            box = self.box()
            logical = first_install_backup(box, 'xq-proxy-before-install-0123abcd', bashrc=None)
            box.path(logical / 'bashrc').symlink_to(box.path('/home/chris/.config/xq/proxy.bash'))
            out = self.listed(box, 1)
            self.assertIn(f'  {logical}\n    结果：无法核验 — ', out)
        with self.subTest('empty, as there was none'):
            box = self.box()
            logical = first_install_backup(box, 'xq-proxy-before-install-0123abcd', bashrc=b'', bashrc_existed=False)
            out = self.listed(box)
            self.assertIn(f'  {logical}\n    账号 chris，安装版本 2026-11-14，安装前无 .bashrc（空副本），', out)

    def test_only_the_newest_of_two_installed_upgrades_is_the_rollback_candidate(self):
        box = self.box(sources=NEW)
        with mock.patch.object(U.time, 'gmtime', return_value=time.gmtime(1796000000)):     # 2026-11-30
            self.install(box)
        box.write_sources(NEW_ALL)
        with mock.patch.object(U.time, 'gmtime', return_value=time.gmtime(1796086400)):     # a day later
            self.install(box)
        older, newer = [path.name for path in box.backups() if path.name.startswith(U.BACKUP_PREFIX)]
        self.assertTrue(older.startswith('xq-proxy-before-upgrade-20261130T') and
                        newer.startswith('xq-proxy-before-upgrade-20261201T'), (older, newer))
        out = self.listed(box)
        self.assertIn('（升级备份 2 个，首次安装备份 0 个）', out)
        lines = out.splitlines()
        said = {name: lines[lines.index(f'  /var/backups/{name}') + 1] for name in (older, newer)}
        self.assertTrue(said[older].endswith('结果：installed — 升级完成（多步升级的较早备份；'
                                             '如需回退请按从新到旧顺序先回滚后续备份）'), said[older])
        self.assertIn('| 文件：xq-proxyctl |', said[older])
        self.assertTrue(said[newer].endswith('结果：installed — 升级完成（可作为 --rollback 候选）'), said[newer])
        self.assertIn(f'| 文件：{SERVICE}, {BOOT}, proxy.bash |', said[newer])

# ---- real tools in a fresh network namespace

def sh(args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, text=True, timeout=30,
                            env={'PATH': U.SAFE_PATH, 'LANG': 'C.UTF-8'})
    if result.returncode:
        raise AssertionError(f'{args}: exit {result.returncode}: {result.stderr.strip()}')
    return result.stdout


class FreshNamespaceTests(Rehearsal):
    """upgrade.py's kernel probe against the real ip, nft and conntrack of this namespace."""

    requested = False

    @classmethod
    def setUpClass(cls):
        # Runners that ignore load_tests or select this class by name must also be safe.
        if not cls.requested:
            raise unittest.SkipTest('真实内核测试需在独立网络命名空间内显式指定 --netns')
        fresh_namespace()

    def setUp(self):
        super().setUp()
        self.system = U.System()
        sh(['ip', 'link', 'set', 'lo', 'up'])

    def residue(self):
        return U.kernel_residue(self.system)

    def test_fresh_namespace_is_clean(self):
        self.assertEqual(self.residue(), [])

    def test_fresh_namespace_is_not_taken_for_the_host(self):
        """Root only (sudo unshare --net): in a user namespace /proc/1/ns/net cannot be read, and
        host_issues() refuses on that instead; HostTests compares namespaces without root."""
        try:
            os.stat('/proc/1/ns/net')
        except OSError as exc:
            self.skipTest(f'/proc/1/ns/net 不可读（{exc.strerror}）：命名空间比较需在 sudo unshare --net 下核对')
        self.assertIn('当前不在宿主（PID 1）的网络命名空间中：这里看到的开关、规则和路由不代表宿主；拒绝',
                      self.system.host_issues())

    def test_each_owned_object_is_found_and_its_removal_seen(self):
        cases = [
            ('guard', ['nft', 'add', 'table', 'inet', 'xq_proxy'], ['nft', 'delete', 'table', 'inet', 'xq_proxy'],
             '内核中仍有防直连规则表 inet xq_proxy'),
            # uid 0, not the core's 999: an unprivileged user namespace maps only root.
            ('IPv4 rule', ['ip', '-4', 'rule', 'add', 'pref', '18401', 'uidrange', '0-0', 'lookup', 'main'],
             ['ip', '-4', 'rule', 'del', 'pref', '18401'], '仍有 IPv4 策略路由规则 18401'),
            ('IPv6 rule', ['ip', '-6', 'rule', 'add', 'pref', '18402', 'lookup', '20260'],
             ['ip', '-6', 'rule', 'del', 'pref', '18402'], '仍有 IPv6 策略路由规则 18402'),
            ('IPv4 route', ['ip', '-4', 'route', 'add', 'unreachable', 'default', 'table', '20260'],
             ['ip', '-4', 'route', 'del', 'unreachable', 'default', 'table', '20260'], '路由表 20260 仍有 IPv4 路由'),
            ('IPv6 route', ['ip', '-6', 'route', 'add', 'unreachable', 'default', 'table', '20260'],
             ['ip', '-6', 'route', 'del', 'unreachable', 'default', 'table', '20260'], '路由表 20260 仍有 IPv6 路由'),
            ('TUN', ['ip', 'tuntap', 'add', 'dev', 'xq-tun', 'mode', 'tun'],
             ['ip', 'tuntap', 'del', 'dev', 'xq-tun', 'mode', 'tun'], 'TUN 接口 xq-tun 仍存在'),
        ]
        for label, add, remove, expected in cases:
            with self.subTest(label):
                sh(add)
                try:
                    found = self.residue()
                finally:
                    sh(remove)
                self.assertEqual(len(found), 1, found)
                self.assertIn(expected, found[0])
                self.assertEqual(self.residue(), [], 'after removal, including a table 20260 that now exists empty')

    def test_the_new_revisions_rules_are_found_by_their_shape(self):
        """The rules only the 2026-11-28 revision adds, as this directory's controller adds them and the real ip
        lists them (a /32 without its length, the IPv6 DNS rules unreachable): each one is residue. Someone
        else's rule at one of those priorities is not, nor an IPv6 rule at 18400 or 18401, where no revision
        has one. No device is created."""
        installer = U.installer_scope(U.SOURCE, INSTALLER)
        controller = installer['controller_scope']((U.SOURCE / 'xq-proxyctl').read_bytes())
        added = [(family, priority, words) for family, priority, words in controller['wanted_rules']({'uid': 0})
                 if priority not in U.PRIORITIES]
        self.assertEqual(len(added), 13)
        for family, priority, words in added:
            with self.subTest(family=family, priority=priority):
                sh(['ip', family, 'rule', 'add', 'pref', str(priority), *words])
                try:
                    found = self.residue()
                finally:
                    sh(['ip', family, 'rule', 'del', 'pref', str(priority), *words])
                self.assertEqual(found, [f'仍有 {"IPv4" if family == "-4" else "IPv6"} 策略路由规则 {priority}'])
        for family, priority, words in (('-4', 18390, ('to', '10.0.0.0/8', 'lookup', 'main')),
                                        ('-4', 18388, ('iif', 'lo', 'ipproto', 'udp', 'dport', '5353', 'lookup', '20260')),
                                        ('-6', 18392, ('iif', 'lo', 'to', 'ff02::/16', 'lookup', 'main')),
                                        ('-6', 18400, ('lookup', 'main')),
                                        ('-6', 18401, ('uidrange', '0-0', 'lookup', 'main'))):
            with self.subTest(family=family, priority=priority, foreign=True):
                sh(['ip', family, 'rule', 'add', 'pref', str(priority), *words])
                try:
                    found = self.residue()
                finally:
                    sh(['ip', family, 'rule', 'del', 'pref', str(priority), *words])
                self.assertEqual(found, [])

    def test_each_kind_of_connection_in_the_zone_is_found(self):
        """DEPLOY-2, X11, with the real conntrack: a DNS-marked mapping (to :5353 here); this feature's
        connections without the mark, a query to the DNS entry :40 and one to :53 (what the guard's
        block-only form leaves); and another program's flow, to :123, in the same zone."""
        sh(['nft', '-f', '-'], data='table inet xq_upgrade_probe {\n'
                                    '  chain zoned {\n    type filter hook output priority raw; policy accept;\n'
                                    '    udp dport { 53, 40, 123, 5353 } ct zone set 20262\n  }\n'
                                    '  chain marked {\n    type filter hook output priority mangle; policy accept;\n'
                                    '    udp dport 5353 ct mark set ct mark | 0x02000000\n  }\n}\n')
        try:
            for port in (5353, 40, 53, 123):
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                    probe.sendto(b'\x12\x34' + bytes(10), ('127.0.0.1', port))
            found = self.residue()
        finally:
            sh(['nft', 'delete', 'table', 'inet', 'xq_upgrade_probe'])
            subprocess.run([U.CONNTRACK, '-D', '-f', 'ipv4', '--zone', '20262'], capture_output=True, timeout=30)
        self.assertEqual(found, ['conntrack zone 20262 仍有 1 条本功能的 DNS 映射',
                                 'conntrack zone 20262 仍有 2 条本功能留下、但没有 DNS 标记的连接（涉及 DNS 入口 '
                                 '127.0.0.1:40 或 127.0.0.1:1053、带核心连接标记 0x04000000，或是发往 53 端口的 TCP/UDP）',
                                 'conntrack zone 20262 有 1 条不属于本功能的连接（没有本功能的标记，不涉及它的 DNS 入口，'
                                 '也不是发往 53 端口的 TCP/UDP）'])
        self.assertEqual([getattr(issue, 'kind', None) for issue in found], [None, 'leftover', 'foreign'])
        self.assertEqual(self.residue(), [])

    def test_install_and_rollback_read_the_real_kernel(self):
        box = self.box(sources=NEW_UNITS)
        real = U.System()
        kernel = []

        def answer(args, *, data=None, timeout=60):
            args = [str(item) for item in args]
            # This namespace has no physical upstream: the default gateway is the simulated host's.
            if args[0] in ('nft', 'ip', U.CONNTRACK) and args != ['ip', '-j', '-4', 'route', 'show', 'table', 'main']:
                self.assertTrue(read_only(args), args)
                kernel.append(args)
                return real.run(args, data=data, timeout=timeout)
            return box.host.answer(args, data)

        box.system.run = answer
        out = self.install(box)
        self.assertIn('干净的 OFF', out)
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_NEW, 0o755, 0, 0))
        self.assertIn(['nft', '-j', 'list', 'tables'], kernel)
        self.assertEqual(kernel.count(['nft', '--check', '-f', '-']), 2, 'the real nft took both forms of the guard')
        (backup,) = box.backups()
        sh(['nft', 'add', 'table', 'inet', 'xq_proxy'])
        try:
            code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        finally:
            sh(['nft', 'delete', 'table', 'inet', 'xq_proxy'])
        self.assertEqual(code, 1, out)
        self.assertIn('内核中仍有防直连规则表 inet xq_proxy', out)
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_NEW)
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_1114)

    def test_a_failure_record_is_closed_only_from_a_clean_off_of_the_real_kernel(self):
        """2026-12-09 (revision C, item 14): the close-out reads the real kernel as any rollback does."""
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        real = U.System()

        def answer(args, *, data=None, timeout=60):
            args = [str(item) for item in args]
            if args[0] in ('nft', 'ip', U.CONNTRACK) and args != ['ip', '-j', '-4', 'route', 'show', 'table', 'main']:
                self.assertTrue(read_only(args), args)
                return real.run(args, data=data, timeout=timeout)
            return box.host.answer(args, data)

        box.system.run = answer
        self.install(box)
        (backup,) = box.backups()
        box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')]
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 1, out)
        box.host.read_units()
        sh(['nft', 'add', 'table', 'inet', 'xq_proxy'])
        try:
            code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        finally:
            sh(['nft', 'delete', 'table', 'inet', 'xq_proxy'])
        self.assertEqual(code, 1, out)
        self.assertIn('内核中仍有防直连规则表 inet xq_proxy', out)
        self.assertEqual(box.manifest(backup)['result'], 'rollback-failed')
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.manifest(backup)['result'], 'rolled-back')


FILES = ((U.CONTROLLER, 'xq-proxyctl'), (U.UNIT_DIR / SERVICE, SERVICE), (U.UNIT_DIR / BOOT, BOOT),
         (Path(USER_FILE), 'proxy.bash'))


def failing_write(target, data, error):
    """write_file() that raises `error` for `target` written with `data`, while `armed` holds True."""
    real, armed = U.write_file, [True]

    def write_file(system, logical, payload, *rest, **options):
        if armed[0] and Path(logical) == Path(target) and payload == data:
            raise error
        return real(system, logical, payload, *rest, **options)
    return write_file, armed


class RecordLifecycleTests(Rehearsal):
    """2026-12-09 (revision C, item 14). A failure record stands in the way of --check and --install until a
    --rollback of its backup has put back the rest, checked every file and systemd, and recorded rolled-back;
    then the upgrade goes on."""

    def outside_backups(self, box):
        return {path: value for path, value in box.snapshot()[0].items() if not path.startswith('/var/backups/')}

    def assert_layout(self, box, layout):
        for logical, name in FILES:
            self.assertEqual(box.installed(logical)[0], LAYOUTS[layout][name], logical)

    def assert_blocked(self, box, backup, said):
        """--check and --install refuse, name the backup and its --rollback, and change nothing."""
        before = box.snapshot()
        count = len(box.backups())
        box.host.calls.clear()
        for action in ('--check', '--install'):
            code, out = box.main(action)
            self.assertEqual(code, 1, out)
            self.assertIn('不能升级（未改动任何东西）：', out)
            self.assertIn(said, out)
            self.assertIn(f'sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}', out)
            self.assertEqual(box.snapshot(), before, action)
            self.assertEqual(len(box.backups()), count, 'no new backup')
        self.assertTrue(all(read_only(args) for args in box.host.calls), box.host.calls)

    def assert_upgrade_goes_on(self, box, backup, closed_from):
        """After the close-out: the record says rolled-back and keeps what it was; --check passes, --install
        completes, records installed, and its backup holds the files as the earlier backup had them."""
        manifest = box.manifest(backup)
        self.assertEqual(manifest['result'], 'rolled-back')
        self.assertIn(closed_from, [item.get('result') for item in manifest.get('history', [])], manifest)
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('检查通过，未改动任何东西', out)
        self.assertNotIn(backup.name, out)
        out = self.install(box)
        self.assertIn('升级完成：代理保持 OFF', out)
        (later,) = [b for b in box.backups() if b != backup]
        self.assertEqual(box.manifest(later)['result'], 'installed')
        return later

    # -- end to end: a failure injected into a rollback, then removed

    def test_a_failed_rollback_blocks_the_upgrade_until_its_rollback_is_finished_and_checked(self):
        """Revision B: --check and --install pass over the mixture."""
        box = self.box(layout='2026-11-14', sources=NEW_ALL)
        self.install(box)
        (backup,) = box.backups()
        write_file, armed = failing_write(USER_FILE, BASH_OLD, OSError(28, 'No space left on device'))
        with mock.patch.object(U, 'write_file', write_file):
            code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 1, out)
        self.assertEqual(box.manifest(backup)['result'], 'rollback-failed')
        self.assertEqual(box.installed(USER_FILE)[0], BASH_NEW, 'the mixture: proxy.bash is still the upgrade\'s')
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_1114)
        self.assert_blocked(box, backup, f'/var/backups/{backup.name} 的回滚')
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')          # the fault is gone
        self.assertEqual(code, 0, out)
        self.assertIn('rolled-back（原为 rollback-failed）', out)
        self.assert_layout(box, '2026-11-14')
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        later = self.assert_upgrade_goes_on(box, backup, 'rollback-failed')
        self.assertEqual([item['name'] for item in box.manifest(later)['files']],
                         ['xq-proxyctl', SERVICE, BOOT, 'proxy.bash'], 'the new backup is the whole 2026-11-14 layout')

    # -- end to end: a failure injected into the restore of a failed --install, then removed

    def test_a_failed_restore_blocks_the_upgrade_until_its_rollback_is_finished_and_checked(self):
        """Revision B: --check and --install pass over the mixture."""
        box = self.box(layout='2026-11-15', sources=NEW_ALL)
        broken = [True]
        box.host.status = lambda: ((1, '代理状态：OFF，但存在残留配置\n')
                                   if broken[0] and box.path(U.CONTROLLER).read_bytes() == CTL_NEW else (0, OFF_STATUS))
        write_file, armed = failing_write(U.CONTROLLER, CTL_1115, OSError(5, 'Input/output error'))
        with mock.patch.object(U, 'write_file', write_file):
            code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        (backup,) = box.backups()
        self.assertEqual(box.manifest(backup)['result'], 'restore-failed')
        self.assertIn(f'排除原因后执行：sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}', out)
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_NEW, 'never verified, never put back')
        self.assert_blocked(box, backup, f'/var/backups/{backup.name} 的升级')
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertIn('rolled-back（原为 restore-failed）', out)
        self.assert_layout(box, '2026-11-15')
        broken[0] = False                                       # the new controller's fault is fixed too
        self.assert_upgrade_goes_on(box, backup, 'restore-failed')

    # -- the half-fix trap: everything is already back

    def test_a_record_whose_files_and_units_are_already_back_is_checked_and_closed(self):
        """Revision B: --rollback says 已是备份中的版本，无需回滚 and the record stays for ever."""
        def rollback_failed(box):
            self.install(box)
            (backup,) = box.backups()
            box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')]
            code, out = box.main('--rollback', f'/var/backups/{backup.name}')
            self.assertEqual(code, 1, out)
            return backup

        def restore_failed(box):
            box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')] * 2
            code, out = box.main('--install')
            self.assertEqual(code, 1, out)
            (backup,) = box.backups()
            return backup

        for label, make, result in (('rollback-failed', rollback_failed, 'rollback-failed'),
                                    ('restore-failed', restore_failed, 'restore-failed')):
            for by_hand in (True, False):
                with self.subTest(label, reloaded_by_hand=by_hand):
                    box = self.box(layout='2026-11-15', sources=NEW_UNITS)
                    backup = make(box)
                    self.assertEqual(box.manifest(backup)['result'], result)
                    self.assert_layout(box, '2026-11-15')
                    self.assertTrue(box.host.stale(SERVICE))
                    if by_hand:
                        box.host.read_units()                   # sudo systemctl daemon-reload, or a restart
                    self.assert_blocked(box, backup, f'/var/backups/{backup.name}')
                    reloads, before = box.host.reloads, self.outside_backups(box)
                    box.host.calls.clear()
                    code, out = box.main('--rollback', f'/var/backups/{backup.name}')
                    self.assertEqual(code, 0, out)
                    self.assertNotIn('无需回滚', out)
                    self.assertIn(f'rolled-back（原为 {result}）', out)
                    self.assertEqual(self.outside_backups(box), before, 'no installed file is written again')
                    self.assertEqual(box.host.reloads, reloads + (0 if by_hand else 1))
                    self.assertIn([str(U.CONTROLLER), 'status'], box.host.calls, 'the post-restore check ran')
                    self.assertFalse(any(box.host.stale(unit) for unit in U.UNITS))
                    if by_hand:
                        self.assertIn('本次只核对并记下结果', out)
                    self.assert_upgrade_goes_on(box, backup, result)

    def test_closing_a_record_that_cannot_be_written_keeps_it_open_until_it_can(self):
        """Revision B: the verify-only close-out does not exist; a lost final write reports 回滚完成 and 0."""
        real = U.write_manifest

        def unwritable(system, backup, manifest):
            if manifest.get('result') in ('rolled-back', 'rollback-failed'):
                raise OSError(28, 'No space left on device')
            return real(system, backup, manifest)

        for label in ('nothing left to put back', 'a file left to put back'):
            with self.subTest(label):
                box = self.box(layout='2026-11-15', sources=NEW_ALL)
                self.install(box)
                (backup,) = box.backups()
                if label == 'nothing left to put back':
                    box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')]
                    box.main('--rollback', f'/var/backups/{backup.name}')
                    box.host.read_units()
                    left = 'rollback-failed'
                else:
                    write_file, armed = failing_write(USER_FILE, BASH_OLD, OSError(28, 'No space left on device'))
                    with mock.patch.object(U, 'write_file', write_file):
                        box.main('--rollback', f'/var/backups/{backup.name}')
                    left = 'rolling-back'                       # marked before the first write of the retry
                self.assertEqual(box.manifest(backup)['result'], 'rollback-failed')
                with mock.patch.object(U, 'write_manifest', unwritable):
                    code, out = box.main('--rollback', f'/var/backups/{backup.name}')
                self.assertEqual(code, 1, out)
                self.assertIn(f'无法在 /var/backups/{backup.name}/manifest.json 中记下结果', out)
                self.assertIn(f'清单结果仍是 {left}，--check 和 --install 仍会拒绝', out)
                self.assertEqual(box.manifest(backup)['result'], left)
                self.assert_layout(box, '2026-11-15')
                self.assert_blocked(box, backup, f'/var/backups/{backup.name}')
                code, out = box.main('--rollback', f'/var/backups/{backup.name}')
                self.assertEqual(code, 0, out)
                self.assertEqual(box.manifest(backup)['result'], 'rolled-back')
                code, out = box.main('--check')
                self.assertEqual(code, 0, out)

    def test_a_restore_failed_upgrade_of_this_revision_is_not_taken_as_up_to_date(self):
        """Revision B: every file is this directory's, so --check says 已是本目录的版本，无需升级, although the
        upgrade that put them there failed its verification."""
        box = self.box(layout='2026-11-14', sources=NEW)
        broken = [True]
        box.host.status = lambda: (1, '代理状态：OFF，但存在残留配置\n') if broken[0] else (0, OFF_STATUS)
        write_file, armed = failing_write(U.CONTROLLER, CTL_1114, OSError(5, 'Input/output error'))
        with mock.patch.object(U, 'write_file', write_file):
            code, out = box.main('--install')
        self.assertEqual(code, 1, out)
        (backup,) = box.backups()
        self.assertEqual(box.manifest(backup)['result'], 'restore-failed')
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_NEW)
        self.assert_blocked(box, backup, f'/var/backups/{backup.name} 的升级')
        broken[0] = False
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_1114)
        self.assert_upgrade_goes_on(box, backup, 'restore-failed')

    def test_a_reload_that_loads_nothing_does_not_close_a_rollback(self):
        """Revision B: daemon-reload exits 0, systemd still holds the upgrade's units, the record says rolled-back."""
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        self.install(box)
        (backup,) = box.backups()
        box.host.fail[('systemctl', 'daemon-reload')] = done(0)
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 1, out)
        self.assertIn('xq-proxy.service 仍需 daemon-reload', out)
        self.assertEqual(box.manifest(backup)['result'], 'rollback-failed')
        self.assert_blocked(box, backup, f'/var/backups/{backup.name} 的回滚')
        del box.host.fail[('systemctl', 'daemon-reload')]
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.host.loaded, {SERVICE: SERVICE_OLD, BOOT: BOOT_OLD})
        self.assert_upgrade_goes_on(box, backup, 'rollback-failed')

    # -- records that can no longer be rolled back, and several records

    def test_a_record_whose_files_moved_on_stands_in_no_ones_way(self):
        """Revision B (for rolling-back): blocked, and its --rollback refused (在升级之后又被改动): no way on."""
        for result in ('rolling-back', 'rollback-failed', 'restore-failed'):
            with self.subTest(result):
                box = self.box(layout='2026-11-14', sources=NEW)
                self.install(box)
                (backup,) = box.backups()
                manifest = box.manifest(backup)
                manifest['result'] = result                    # as an earlier tool left it
                (backup / U.MANIFEST).write_text(json.dumps(manifest))
                box.put(U.CONTROLLER, CTL_1115, 0o755)       # then a later change, by that tool, of a known release
                code, out = box.main('--rollback', f'/var/backups/{backup.name}')
                self.assertEqual(code, 1, out)
                self.assertIn('在升级之后又被改动', out)
                code, out = box.main('--check')
                self.assertEqual(code, 0, out)
                out = self.install(box)
                self.assertEqual(box.manifest(backup)['result'], result, 'left as it was')

    def test_a_verified_upgrade_over_a_record_that_moved_on_replaces_it(self):
        """superseded_by. Without it, the record above stands in the way again as soon as a
        later upgrade puts back what its own upgrade installed, and only its rollback (a downgrade) and a third
        --install get past it. Revision B passes it (failure records never blocked there)."""
        box = self.box(layout='2026-11-14', sources=NEW)
        self.install(box)
        (backup,) = box.backups()
        manifest = box.manifest(backup)
        manifest['result'] = 'restore-failed'
        (backup / U.MANIFEST).write_text(json.dumps(manifest))
        box.put(U.CONTROLLER, CTL_1115, 0o755)
        self.install(box)                                       # CTL_NEW again: what the record's upgrade installed
        (later,) = [b for b in box.backups() if b != backup]
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('已是本目录的版本，无需升级', out)
        code, out = box.main('--rollback', f'/var/backups/{later.name}')
        self.assertEqual(code, 0, out)                          # back to 1115: the record has moved on again
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)

    def test_an_older_backup_is_not_rolled_back_under_an_unfinished_newer_one(self):
        """Revision B: rolling back the older one leaves the newer record neither its copy nor what it installed:
        --check refuses for ever and that record's --rollback is refused."""
        ctl_a, ctl_b = CTL_NEW, CTL_NEW + b'# revision B\n'
        box = self.box(layout='2026-11-14', sources=NEW)
        self.install(box)
        (older,) = box.backups()
        releases = {**STAND_IN_RELEASES, 'xq-proxyctl': {**STAND_IN_RELEASES['xq-proxyctl'], sha(ctl_a): '2026-11-28'}}
        self.enterContext(mock.patch.object(U, 'RELEASES', releases))
        box.write_sources({**NEW, 'xq-proxyctl': ctl_b})
        self.install(box)
        (newer,) = [b for b in box.backups() if b != older]

        def end():
            raise Died('ended during the status of the controller put back')
        box.host.hooks[(str(U.CONTROLLER), 'status')] = end
        with self.assertRaises(Died):
            box.main('--rollback', f'/var/backups/{newer.name}')
        box.host.hooks.clear()
        self.assertEqual(box.manifest(newer)['result'], 'rolling-back')
        before = box.snapshot()
        code, out = box.main('--rollback', f'/var/backups/{older.name}')
        self.assertEqual(code, 1, out)
        self.assertIn(f'先补完它：sudo python3 -I {U.SCRIPT} --rollback /var/backups/{newer.name}', out)
        self.assertEqual(box.snapshot(), before)
        for backup in (newer, older):
            code, out = box.main('--rollback', f'/var/backups/{backup.name}')
            self.assertEqual(code, 0, out)
        self.assertEqual(box.installed(U.CONTROLLER)[0], CTL_1114)
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)

    def test_several_open_records_are_named_and_each_can_be_closed(self):
        """Revision B: neither record is named."""
        ctl_a, ctl_b = CTL_NEW, CTL_NEW + b'# revision B\n'
        box = self.box(layout='2026-11-14', sources=NEW)
        self.install(box)
        (older,) = box.backups()
        releases = {**STAND_IN_RELEASES, 'xq-proxyctl': {**STAND_IN_RELEASES['xq-proxyctl'], sha(ctl_a): '2026-11-28'}}
        self.enterContext(mock.patch.object(U, 'RELEASES', releases))
        box.write_sources({**NEW, 'xq-proxyctl': ctl_b})
        self.install(box)
        (newer,) = [b for b in box.backups() if b != older]
        box.put(U.CONTROLLER, ctl_a, 0o755)                     # A: the newer one's copy, the older one's upgrade
        for backup, result in ((older, 'rollback-failed'), (newer, 'restore-failed')):
            manifest = box.manifest(backup)
            manifest['result'] = result
            (backup / U.MANIFEST).write_text(json.dumps(manifest))
        code, out = box.main('--check')
        self.assertEqual(code, 1, out)
        for backup in (older, newer):
            self.assertIn(f'--rollback /var/backups/{backup.name}', out)
        code, out = box.main('--rollback', f'/var/backups/{newer.name}')
        self.assertEqual(code, 0, out)                          # its file is already its copy: checked and closed
        code, out = box.main('--check')
        self.assertEqual(code, 1, out)
        self.assertNotIn(f'--rollback /var/backups/{newer.name}', out)
        code, out = box.main('--rollback', f'/var/backups/{older.name}')
        self.assertEqual(code, 0, out)
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)

    def test_closing_needs_a_clean_off_and_changes_nothing_without_one(self):
        """Revision B: the record is never examined, so ON does not matter to it."""
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        self.install(box)
        (backup,) = box.backups()
        box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')]
        box.main('--rollback', f'/var/backups/{backup.name}')
        box.host.read_units()
        box.host.switch_on()
        before = box.snapshot()
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 1, out)
        self.assertIn('代理当前为 ON', out)
        self.assertEqual(box.snapshot(), before)
        self.assertEqual(box.manifest(backup)['result'], 'rollback-failed')
        box.host.switch_off()
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.manifest(backup)['result'], 'rolled-back')

    def test_list_says_how_a_record_was_closed(self):
        """Revision B: no such remark."""
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        self.install(box)
        (backup,) = box.backups()
        box.host.fail[('systemctl', 'daemon-reload')] = [done(1, '', 'Access denied')]
        box.main('--rollback', f'/var/backups/{backup.name}')
        code, out = box.main('--list')
        self.assertEqual(code, 0, out)
        self.assertIn('结果：rollback-failed — 回滚未全部完成（需先用 --rollback 补完并核对）', out)
        box.main('--rollback', f'/var/backups/{backup.name}')
        code, out = box.main('--list')
        self.assertEqual(code, 0, out)
        self.assertIn('结果：rolled-back — 已回滚（此前为 rollback-failed，经 --rollback 核对后收尾）', out)
    def test_a_file_changed_while_the_rollback_reloads_keeps_the_record_open(self):
        """Every file is checked again once systemd has reloaded, not only as put_back() wrote it: a file
        changed in between (by hand, by another tool) leaves the record open, naming that file."""
        box = self.box(layout='2026-11-15', sources=NEW_UNITS)
        self.install(box)
        (backup,) = box.backups()
        box.host.hooks[('systemctl', 'daemon-reload')] = lambda: box.put(U.CONTROLLER, CTL_1115, 0o775)
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        box.host.hooks.clear()
        self.assertEqual(code, 1, out)
        self.assertIn(f'  - {U.CONTROLLER} 与备份中的内容、权限或属主不一致', out)
        self.assertEqual(box.manifest(backup)['result'], 'rollback-failed')
        self.assert_blocked(box, backup, f'/var/backups/{backup.name}')
        code, out = box.main('--rollback', f'/var/backups/{backup.name}')
        self.assertEqual(code, 0, out)
        self.assertEqual(box.installed(U.CONTROLLER), (CTL_1115, 0o755, 0, 0))
        self.assert_upgrade_goes_on(box, backup, 'rollback-failed')

    def test_a_record_with_a_file_that_cannot_be_read_still_stands_in_the_way(self):
        """A file of the record that cannot be read now is not taken as moved on: the record keeps blocking,
        and its --rollback is what is named, not 不能再回滚的失败记录."""
        box = self.box(layout='2026-11-14', sources=NEW)
        self.install(box)
        (backup,) = box.backups()
        manifest = box.manifest(backup)
        manifest['result'] = 'rollback-failed'
        (backup / U.MANIFEST).write_text(json.dumps(manifest))
        self.assertEqual([item['name'] for item in manifest['files']], ['xq-proxyctl'])
        target = box.path(U.CONTROLLER)
        target.unlink()
        target.symlink_to(target.with_name('elsewhere'))
        code, out = box.main('--check')
        self.assertEqual(code, 1, out)
        self.assertIn(f'{U.CONTROLLER} 是符号链接；拒绝', out)
        self.assertNotIn('不能再回滚的失败记录', out)
        self.assertIn(f'  - /var/backups/{backup.name} 的回滚', out)

    def test_an_open_record_while_on_says_off_first_then_rollback_then_upgrade(self):
        """While ON: the steps in the order they work (OFF, the --rollback of every open record newest first,
        --check, --install), with or without a newer revision to install; nothing is changed."""
        for label, sources in (('a newer revision in this directory', NEW_ALL), ('this directory already installed', NEW)):
            with self.subTest(label):
                box = self.box(layout='2026-11-14', sources=NEW)
                self.install(box)
                (backup,) = box.backups()
                manifest = box.manifest(backup)
                manifest['result'] = 'rollback-failed'
                (backup / U.MANIFEST).write_text(json.dumps(manifest))
                box.write_sources(sources)
                box.host.switch_on()
                before = box.snapshot()
                for action in ('--check', '--install'):
                    code, out = box.main(action)
                    self.assertEqual(code, 1, out)
                    self.assertEqual(box.snapshot(), before, action)
                    self.assertIn('代理当前为 ON', out)
                    steps = [line.split(maxsplit=1)[1] for line in out.split('请在自己的终端', 1)[1].splitlines()[1:]]
                    self.assertEqual([step.split()[0] for step in steps[:2]], ['xq_proxyoff', 'xq_proxystatus'], out)
                    self.assertEqual(steps[2:], [f'sudo python3 -I {U.SCRIPT} --rollback /var/backups/{backup.name}',
                                                 f'sudo python3 -I {U.SCRIPT} --check',
                                                 f'sudo python3 -I {U.SCRIPT} --install'], out)
                self.assertEqual(len(box.backups()), 1)

    def test_a_converged_off_from_a_set_aside_state_record_lets_the_upgrade_go_on(self):
        """Item 13 (2026-12-09, revision C), 修好后能继续升级: after the OFF over a state.json that could not be read
        has converged, the record names no core UID and the unreadable original is kept beside it; --check and
        --install take that as the clean OFF it is. While that OFF has not finished (its recovery record), they
        refuse and change nothing."""
        converged = {'phase': 'off', 'dns_zone': 20262, 'dns_mark': 0x02000000, 'dns_port': 40, 'dns_active': False,
                     'host': '172.21.32.1', 'interface': 'eth0'}
        kept = U.STATEFILE.with_name('state.json.unreadable-20261209T060000Z-0123abcd')
        box = self.box(state={**converged, 'phase': 'disabling', 'unreadable_recovery': True})
        box.put(kept, b'{"uid": 999,', 0o600)
        before = box.snapshot()
        code, out = box.main('--check')
        self.assert_unchanged(box, before, code, out)
        self.assertIn("记录的阶段是 'disabling'", out)
        box = self.box(state=converged)
        box.put(kept, b'{"uid": 999,', 0o600)
        code, out = box.main('--check')
        self.assertEqual(code, 0, out)
        self.assertIn('开关与残留：干净的 OFF', out)
        out = self.install(box)
        self.assertIn('升级完成：代理保持 OFF', out)
        self.assertEqual(box.path(kept).read_bytes(), b'{"uid": 999,', 'the original record is kept as it is')


def fresh_namespace():
    """Refuse to touch a network namespace that has anything but lo, such as the host's."""
    if os.geteuid() != 0:
        raise SystemExit('--netns 需要在新的网络命名空间中以 root（或映射的 root）运行：\n'
                         '  unshare --user --map-root-user --net python3 -I -B tests/test_upgrade.py --netns')
    try:
        if os.path.samefile('/proc/self/ns/net', '/proc/1/ns/net'):
            raise SystemExit('拒绝在宿主网络命名空间运行测试')
    except PermissionError:
        # A single mapped UID cannot read PID 1's namespace or administer its network.
        mapping = Path('/proc/self/uid_map').read_text().split()
        if len(mapping) != 3 or mapping[0] != '0' or mapping[1] == '0' or mapping[2] != '1':
            raise SystemExit('无法核实宿主网络命名空间，拒绝运行测试')
    links = json.loads(sh(['ip', '-j', 'link', 'show']))
    if [item.get('ifname') for item in links] != ['lo']:
        raise SystemExit('拒绝：这不是新建的网络命名空间（除 lo 外还有接口）')


def load_tests(loader, standard_tests, pattern):
    """Discovery and the default command line run the same offline tests."""
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in (
        ReleaseAndSourceTests, CheckTests, InstallTests, RollbackTests, RecordLifecycleTests, ListTests, HostTests,
        CommandLineTests))


if __name__ == '__main__':
    loader = unittest.TestLoader()
    if sys.argv[1:] == ['--netns']:
        FreshNamespaceTests.requested = True
        suite = loader.loadTestsFromTestCase(FreshNamespaceTests)
    elif sys.argv[1:]:
        sys.exit('Usage: test_upgrade.py [--netns]')
    else:
        suite = loader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
